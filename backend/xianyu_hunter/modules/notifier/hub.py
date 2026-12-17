"""NotifierHub：多渠道聚合 + 订阅 EventBus + 免打扰时段

Hub 独立于 EventBus 内部：构造时不绑定，调用 attach() 时才订阅。
这样测试时可单独使用 hub.send()，无需 EventBus。

P3-F-10 集成：
- 构造时接受 QuietHoursConfig
- send() 时检查当前是否在免打扰时段：
  - 不在 → 正常 fan-out 推送
  - 在 + critical_only=True + severity != critical → 静默（计入 suppressed_count）
  - 在 + critical_only=False → 仍正常推送（兼容老配置）
- 暴露 suppressed_count() / last_suppressed_at() 给前端展示

为什么静默也返回 NotifyResult(success=True)：
- 调用方基于 success 判定"是否触达用户"；静默的语义是"用户主动选择不被打扰"
- 不算推送失败，避免触发推送失败的告警链
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from xianyu_hunter.domain.events import Event, EventType, severity_of
from xianyu_hunter.infra.logger import get_logger
from xianyu_hunter.modules.notifier.models import NotifyResult
from xianyu_hunter.modules.notifier.quiet_hours import is_quiet_now, should_bypass
from xianyu_hunter.modules.notifier.registry import NotifierRegistry

if TYPE_CHECKING:
    from xianyu_hunter.infra.event_bus import EventBus
    from xianyu_hunter.infra.yaml_config import QuietHoursConfig

logger = get_logger()


# Hub 默认只关心需要触达用户的事件类型
DEFAULT_NOTIFY_EVENTS: set[EventType] = {
    EventType.EVAL_PASSED,
    EventType.BUY_SUCCEEDED,
    EventType.PRICE_DROPPED,  # 降价提醒（PRD FR-F1-3，8 渠道复用 + 免打扰降级）
}

# NFR-04（T06804）默认重投间隔；60s 兼顾“崩溃后 1 分钟内收敛”与 DB 轮询开销
DEFAULT_OUTBOX_INTERVAL_S = 60.0


def _outbox_interval_from_env() -> float:
    try:
        return max(1.0, float(os.environ.get("XH_OUTBOX_INTERVAL_SEC", DEFAULT_OUTBOX_INTERVAL_S)))
    except (TypeError, ValueError):
        return DEFAULT_OUTBOX_INTERVAL_S


def _outbox_payload(event: Event) -> dict:
    """把事件完整快照进 outbox，供崩溃后重建重发（缺内容则无法补发通知正文）"""
    return {
        "event_type": event.type.value,
        "task_id": event.task_id or "",
        "item_id": event.item_id or "",
        "payload": event.payload or {},
        "severity": event.severity or "",
        "user_id": getattr(event, "user_id", "") or "",
        "request_id": getattr(event, "request_id", "") or "",
        "timestamp": event.timestamp.isoformat() if isinstance(event.timestamp, datetime) else None,
    }


def _event_from_outbox_payload(payload: dict) -> Event | None:
    """outbox 行 → Event；未知事件类型返回 None（该行按发送失败处理）"""
    try:
        etype = EventType(str(payload.get("event_type") or ""))
    except ValueError:
        return None
    stamp = datetime.now(timezone.utc)
    raw_ts = payload.get("timestamp")
    if isinstance(raw_ts, str) and raw_ts:
        try:
            stamp = datetime.fromisoformat(raw_ts)
        except ValueError:
            pass
    # 无时区的时间戳统一按 UTC 解释：Notifier 模板/免打扰都按时区感知处理，
    # naive datetime 会与其它 aware 时间比较时报 TypeError。
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    body = payload.get("payload")
    if body is None:
        body = {}  # 旧格式行（只存 event_type/task/item）没有正文，不能造出 {"value": None}
    elif not isinstance(body, dict):
        body = {"value": body}
    return Event(
        type=etype,
        task_id=payload.get("task_id") or "",
        item_id=payload.get("item_id") or "",
        payload=body,
        timestamp=stamp,
        severity=payload.get("severity") or "",
        user_id=payload.get("user_id") or "",
        request_id=payload.get("request_id") or "",
    )


class NotifierHub:
    """多渠道 Notifier 聚合器

    职责：
    1. 维护一组 Notifier 实例（每渠道一个）
    2. fan-out 推送：把同一事件并发送到所有渠道
    3. 可选 attach 到 EventBus，自动消费事件
    4. P3-F-10：quiet hours 静默（critical 仍可达）
    5. 写入推送结果到 events 表（stage='notify'），供仪表盘 KPI 统计
    """

    def __init__(
        self,
        channels: list[str] | None = None,
        registry: NotifierRegistry | None = None,
        quiet_hours: "QuietHoursConfig | None" = None,
        repo=None,
        warn_unconfigured: bool = True,
        yaml_credentials: dict[str, dict[str, str | None]] | None = None,
    ):
        # channels 为 None 时不创建任何 Notifier（hub 仅作容器使用）
        self._registry = registry or NotifierRegistry.default()
        # yaml 明文凭据：作为 keyring 的 fallback
        # 为什么需要：用户在前端保存凭据时只写入 yaml，但 notifier __init__ 优先从
        # keyring 读取；keyring 中没有时用 yaml 兜底，避免数据流断裂
        self._yaml_credentials = yaml_credentials or {}
        self._notifiers: list = []
        for name in channels or []:
            try:
                # 优先用 yaml_credentials 中的凭据调用 create，
                # notifier __init__ 内部仍有 keyring fallback；显式参数优先级最高
                # 过滤 None 值：避免将 None 传给 notifier __init__ 触发 TypeError
                creds_raw = self._yaml_credentials.get(name, {})
                creds = {k: v for k, v in creds_raw.items() if v is not None}
                notifier = self._registry.create(name, **creds)
            except KeyError as e:
                # WARNING 而非 ERROR：渠道名来自代码硬编码，正常不触发；
                # 配置错误时 WARNING 足够，避免误报警
                logger.warning(f"NotifierHub 初始化失败: {e}")
                continue
            # 启动期过滤未配置凭证的渠道：避免每次事件都触发"未配置"ERROR
            # 仅在启动时记录一次 WARNING，运行时不再调用其 send
            if not getattr(notifier, "is_configured", True):
                message = f"[{name}] 渠道凭证未配置，已跳过（请在配置页面填写或 keyring 中配置后重启生效）"
                if warn_unconfigured:
                    logger.warning(message)
                else:
                    logger.info(message)
                continue
            self._notifiers.append(notifier)
        # P3-F-10：免打扰配置 + 状态
        self._quiet_hours = quiet_hours
        self._suppressed_lock = threading.Lock()
        self._suppressed_count: int = 0  # 进程内累计被静默的事件数
        self._suppressed_last_at = None    # 最近一次静默的时间
        # 可选：写入推送结果到 events 表，供 business_kpi 推送失败率 KPI 统计
        # 不传 repo 时（如单元测试）跳过落库，保持向后兼容
        self._repo = repo
        # FR-24：免打扰摘要服务由组合根注入，hub 只负责把被抑制事件交给它
        self._digest = None
        # NFR-04（T06804）：Outbox 重投服务由组合根注入；未注入时保持改动前行为
        self._outbox = None
        self._outbox_thread: threading.Thread | None = None
        self._outbox_interval_s = _outbox_interval_from_env()
        # 首次重投延迟必须覆盖一次直发的最坏耗时，否则行刚入队就可能被重投线程抢走，与仍在进行的首次外发并发，制造重复触达。
        self._outbox_enqueue_delay_s = max(60.0, self._outbox_interval_s * 1.5)
        self._outbox_stats: dict[str, int] = {"sent": 0, "retried": 0, "dead": 0}
        # stats 由重投线程写、UI/健康检查线程读：dict 拷贝在 GIL 下看似安全，
        # 但「读-改-写」累加会丢更新，统一用锁保护。
        self._outbox_stats_lock = threading.Lock()

    # ---- NFR-04 Outbox 重投 ----
    def set_outbox(self, outbox, interval_s: float | None = None) -> None:
        """注入 OutboxService 并启动后台重投线程（幂等，可重复调用）"""
        self._outbox = outbox
        if interval_s is not None:
            self._outbox_interval_s = max(1.0, float(interval_s))
            self._outbox_enqueue_delay_s = max(60.0, self._outbox_interval_s * 1.5)
        if self._outbox_thread is not None and self._outbox_thread.is_alive():
            return
        # 没有配置任何渠道时不可能恢复投递，不启动空转线程
        if not self._notifiers:
            logger.warning("[outbox] 无可用渠道，跳过重投线程")
            return
        thread = threading.Thread(
            target=self._outbox_worker_loop, name="outbox-redeliver", daemon=True,
        )
        self._outbox_thread = thread
        thread.start()
        logger.info(f"[outbox] 重投线程已启动，间隔 {self._outbox_interval_s}s")

    @property
    def outbox_enabled(self) -> bool:
        return self._outbox is not None

    def outbox_stats(self) -> dict[str, int]:
        with self._outbox_stats_lock:
            return dict(self._outbox_stats)

    def _add_outbox_stats(self, stats: dict[str, int] | None) -> None:
        if not stats:
            return
        with self._outbox_stats_lock:
            for k, v in stats.items():
                self._outbox_stats[k] = self._outbox_stats.get(k, 0) + int(v)

    def _outbox_worker_loop(self) -> None:
        # 首轮延后一个间隔：启动期容器尚未完全就绪，避免与初始化写库争用
        time.sleep(self._outbox_interval_s)
        rounds = 0
        while True:
            try:
                stats = self._outbox.dispatch_pending(self._redeliver)
                self._add_outbox_stats(stats)
                if any((stats or {}).values()):
                    logger.info(f"[outbox] 重投轮次结果 {stats}")
                # 每 10 轮清理一次已收尾行：接入生产后每事件一行，必须设保留期
                rounds += 1
                if rounds % 10 == 0:
                    self._add_outbox_stats({"pruned": sum(self._outbox.prune().values())})
            except Exception as exc:  # noqa: BLE001 —— 辅助层不得反噬主链路
                logger.warning(f"[outbox] 重投轮次失败: {exc}")
            time.sleep(self._outbox_interval_s)

    def _redeliver(self, payload: dict) -> bool:
        """把 outbox 行还原成 Event 并重发；返回是否全渠道成功

        重发路径不再写 outbox（track_outbox=False），否则会无限自我入队。
        """
        event = _event_from_outbox_payload(payload)
        if event is None:
            logger.warning(f"[outbox] 无法还原事件，标记失败: {payload!r}"[:300])
            return False
        try:
            results = asyncio.run(self._dispatch(event, track_outbox=False))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[outbox] 重投 {event.type.value} 失败: {exc}")
            return False
        return bool(results) and all(r.success for r in results)

    @property
    def notifiers(self) -> list:
        """对外暴露 Notifier 列表（便于测试和监控）"""
        return list(self._notifiers)

    @property
    def quiet_hours_config(self) -> "QuietHoursConfig | None":
        return self._quiet_hours

    def set_quiet_hours(self, cfg: "QuietHoursConfig | None") -> None:
        """热更新 quiet hours 配置（API 端可调）"""
        self._quiet_hours = cfg

    def set_digest_service(self, service) -> None:
        """注入摘要服务（组合根在 wire_notifier 中调用）"""
        self._digest = service

    def is_suppressed_now(self) -> bool:
        """当前是否处于静默状态（UI 用来显示"勿扰中"徽章）"""
        if self._quiet_hours is None:
            return False
        return is_quiet_now(self._quiet_hours)

    def suppressed_count(self) -> int:
        """累计被静默的事件数（UI 显示"勿扰期间累计 N 条"）"""
        with self._suppressed_lock:
            return self._suppressed_count

    def suppressed_last_at(self):
        with self._suppressed_lock:
            return self._suppressed_last_at

    def reset_suppressed(self) -> None:
        """重置累计计数（UI 端"清空勿扰计数"按钮）"""
        with self._suppressed_lock:
            self._suppressed_count = 0
            self._suppressed_last_at = None

    async def send(self, event: Event) -> list[NotifyResult]:
        """fan-out 推送：同一事件并发到所有已配置渠道

        FR-24：
        - 先收口已到期的免打扰摘要（若服务已注入），避免旧摘要一直压着；
        - 静默窗口内，命中穿透规则的事件照常推送；
        - 其余事件写入摘要队列并返回 success=True 占位结果，不算推送失败。
        """
        # 推导 severity：调用方显式传优先，否则按 type 查表
        sev = event.severity or severity_of(event.type)
        user_id = str(getattr(event, "user_id", "") or "default")
        digest = getattr(self, "_digest", None)

        # 先收口旧摘要；摘要自身走 _dispatch，不再进入 quiet 判定
        if digest is not None:
            try:
                for summary in digest.flush_due(user_id):
                    await self._dispatch(summary)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[digest] 收口摘要失败: {exc}")

        if self._quiet_hours and is_quiet_now(self._quiet_hours):
            bypass = should_bypass(
                self._quiet_hours, severity=sev, event_type=event.type.value,
            )
            if not bypass:
                with self._suppressed_lock:
                    self._suppressed_count += 1
                    self._suppressed_last_at = event.timestamp
                if digest is not None:
                    digest.record_suppressed(event)
                logger.info(
                    f"[quiet-hours] 静默事件 {event.type.value} "
                    f"(severity={sev}) 累计 {self._suppressed_count}"
                )
                # 返回 success=True 的占位结果，调用方不会误报警
                return [NotifyResult(
                    success=True,
                    channel="quiet_suppressed",
                    attempts=0,
                    response=f"quiet hours ({self._quiet_hours.start}-{self._quiet_hours.end})",
                )]

        return await self._dispatch(event)

    async def send_immediately(self, event: Event) -> list[NotifyResult]:
        """绕过免打扰直发（摘要收口后由服务调用；也供测试显式外发）"""
        return await self._dispatch(event)

    async def _dispatch(self, event: Event, *, track_outbox: bool = True) -> list[NotifyResult]:  # NOSONAR - Outbox 入队/外发/结果落库单流程，保持原子顺序可读性更高
        """纯 fan-out + 推送结果落库；quiet/digest 判定都在 send() 中"""
        if not self._notifiers:
            logger.warning("NotifierHub 未配置任何渠道，事件被丢弃")
            return []

        # NFR-04 Outbox（T06804）：先落投递意图，再外发。
        # 为什么必须先入队：外发中途进程崩溃时意图已持久化，重启后由重投线程补发；
        # 全部渠道成功才 mark_sent，部分失败留 pending。
        # 重投路径（track_outbox=False）不再入队，避免自我放大。
        outbox = getattr(self, "_outbox", None) if track_outbox else None
        row_id = None
        if outbox is not None:
            try:
                from xianyu_hunter.modules.notifier.outbox import make_event_dedup_key
                payload = event.payload if isinstance(event.payload, dict) else {}
                # 额外身份：摘要用 digest_key（否则所有摘要共用 "notify_sent:::"，
                # 首条之后再也不会有 Outbox 行）；普通事件退回 request_id。
                extra = str(
                    payload.get("digest_key") or payload.get("dedup_key")
                    or getattr(event, "request_id", "") or ""
                )
                stamp = event.timestamp.isoformat() if isinstance(event.timestamp, datetime) else ""
                key = make_event_dedup_key(
                    event.type.value, event.task_id, event.item_id,
                    str(getattr(event, "user_id", "") or "default"), extra, stamp,
                )
                row_id = outbox.enqueue(
                    event.type.value, key,
                    _outbox_payload(event),
                    user_id=str(getattr(event, "user_id", "") or "default"),
                    # 直发还在进行时不要把同一行判为 due；失败/崩溃由重投线程
                    # 在延迟后排空，成功则由本次 mark_sent 收口。
                    retry_after_s=self._outbox_enqueue_delay_s,
                )
            except Exception as ob_err:  # noqa: BLE001
                logger.warning(f"[outbox] hub 入队失败（不影响本次推送）: {ob_err}")

        results = await asyncio.gather(
            *(n.send(event) for n in self._notifiers),
            return_exceptions=False,  # Notifier 内部已捕获异常，不会抛
        )
        if outbox is not None and row_id is not None and results and all(r.success for r in results):
            outbox.mark_sent(row_id)
        # 日志：成功/失败汇总
        ok = sum(1 for r in results if r.success)
        logger.info(
            f"推送 {event.type.value} → {ok}/{len(results)} 渠道成功"
        )
        # 写入推送结果到 events 表，供 business_kpi 推送失败率 KPI 统计
        # 为什么落库：原 KPI 查询 stage like '%notify%' 永远命中 0 行，因为推送
        # 流程从未写入 EventRow。此处补齐数据采集，让仪表盘能反映真实推送成功率。
        # 静默（quiet hours）和未配置渠道的场景不写入，避免污染统计。
        # 用 getattr 兼容测试中 __new__ 跳过 __init__ 的场景
        repo = getattr(self, "_repo", None)
        if repo is not None:
            try:
                failed_channels = [r.channel for r in results if not r.success]
                is_any_failed = bool(failed_channels)
                level = "error" if is_any_failed else "info"
                message = f"{event.type.value} → {ok}/{len(results)} 渠道成功"
                if is_any_failed:
                    message += f"，失败渠道: {','.join(failed_channels)}"
                repo.save_event({
                    "type": event.type.value,
                    "task_id": event.task_id,
                    "item_id": event.item_id,
                    "stage": "notify",
                    "level": level,
                    "message": message,
                    "payload": None,
                })
            except Exception as log_err:
                # 落库失败不影响推送主流程，仅记录告警
                logger.warning(f"[NotifierHub] 写入 notify 事件失败: {log_err}")
        return list(results)

    def attach(self, bus: "EventBus", events: set[EventType] | None = None) -> None:
        """订阅 EventBus 中指定类型的事件

        推送会被异步执行（bus 自身负责调度）。
        """
        target_events = events or DEFAULT_NOTIFY_EVENTS

        async def _on_event(event: Event) -> None:
            await self.send(event)

        for evt_type in target_events:
            bus.subscribe(evt_type, _on_event)
        logger.info(
            f"NotifierHub 订阅 {len(target_events)} 种事件: "
            f"{[e.value for e in target_events]}"
        )
