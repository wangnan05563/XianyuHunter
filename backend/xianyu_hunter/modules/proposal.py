"""FR-30 AI 提案生成与确认机制（T06798）

核心契约（任务验收）：
- 提案—确认执行：AI 可生成 配置修改 / 任务暂停 / 演练 三类提案；
- 必须用户确认：执行只发生在 confirm(token) 之后，生成阶段不写任何配置；
- 提案有 diff、影响范围、撤销方式：生成时即计算并落库；
- 确认令牌一次性：secrets 随机令牌，hmac.compare_digest 校验，
  校验通过立即置 NULL（消费），重放必然失败；
- 写入后进审计：执行链路写 action_audits 行，提案行本身保留终态。

设计说明：
- config diff 在生成时基于当时的 config.yaml 计算并冻结（stale diff 会
  在执行时检测：当前文件与生成快照不一致 → 拒绝执行，要求重新提案）；
- 撤销方式是"计划"而非自动回滚承诺：config_change 记录原值与备份文件
  名（可走 /api/config/restore-backup），task_pause 撤销=恢复 running，
  dry_run 撤销=删除该提案登记的演练行。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import yaml
from sqlalchemy import select

from xianyu_hunter.infra.db_models import ActionAuditRow, ProposalRow, _utcnow
from xianyu_hunter.infra.repository import Repository

logger = logging.getLogger(__name__)

PROPOSAL_TTL_MINUTES = 30
KINDS = ("config_change", "task_pause", "dry_run")

_SENSITIVE_HINTS = ("cookie", "token", "password", "secret", "api_key")


def _is_sensitive_path(path: str) -> bool:
    low = path.casefold()
    return any(h in low for h in _SENSITIVE_HINTS)


def _diff_entry(path: str, av: Any, bv: Any) -> dict:
    """构造单条 diff 项（敏感路径值脱敏为空串）。"""
    if av and bv:
        op = "modify"
    elif bv:
        op = "add"
    else:
        op = "remove"
    sensitive = _is_sensitive_path(path)
    return {
        "path": path, "op": op,
        "old": "" if av is None or sensitive else json.dumps(av, ensure_ascii=False),
        "new": "" if bv is None or sensitive else json.dumps(bv, ensure_ascii=False),
    }


def _diff(a: dict, b: dict, prefix: str = "") -> list[dict]:
    """递归 {path, op, old, new} diff（与配置预览同构，值 JSON 序列化保留类型）"""
    out: list[dict] = []
    for k in sorted(set(a.keys()) | set(b.keys())):
        path = f"{prefix}.{k}" if prefix else str(k)
        av, bv = a.get(k), b.get(k)
        if isinstance(av, dict) and isinstance(bv, dict):
            out.extend(_diff(av, bv, path))
        elif av != bv:
            out.append(_diff_entry(path, av, bv))
    return out


def _deep_merge(target: dict, patch: dict) -> None:
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(target.get(k), dict):
            _deep_merge(target[k], v)
        else:
            target[k] = v


def _dig(data: dict, dotted: str):
    node = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False, None
        node = node[part]
    return True, node


def _apply_path(data: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    node = data
    for p in parts[:-1]:
        node = node.setdefault(p, {})
    node[parts[-1]] = value


def _drop_path(data: dict, dotted: str) -> None:
    parts = dotted.split(".")
    node = data
    for p in parts[:-1]:
        if not isinstance(node, dict) or p not in node:
            return
        node = node[p]
    if isinstance(node, dict):
        node.pop(parts[-1], None)


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _is_expired(expires_at) -> bool:
    """到期判定：本库 DateTime 列存 naive UTC，Core 读回亦 naive，统一比较"""
    if expires_at is None:
        return False
    exp = expires_at.replace(tzinfo=None) if expires_at.tzinfo else expires_at
    now = _utcnow()
    now = now.replace(tzinfo=None) if now.tzinfo else now
    return now > exp


def _loads(row: ProposalRow, attr: str):
    try:
        return json.loads(getattr(row, attr))
    except (json.JSONDecodeError, TypeError):
        return None


def proposal_to_dict(row: ProposalRow | SimpleNamespace, *, with_token: bool = False) -> dict:
    data = {
        "id": row.id,
        "kind": row.kind,
        "source": row.source,
        "title": row.title,
        "status": row.status,
        "payload": _loads(row, "payload_json") or {},
        "diff": _loads(row, "diff_json") or [],
        "impact": _loads(row, "impact_json") or [],
        "undo": _loads(row, "undo_json") or {},
        "result": _loads(row, "result_json") or {},
        "error_message": row.error_message,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "decided_at": row.decided_at.isoformat() if row.decided_at else None,
    }
    if with_token:
        data["confirm_token"] = row.confirm_token
    return data


class ProposalError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


class ProposalEngine:
    """提案生命周期：generate（只读计算+登记）→ confirm（令牌消费+执行+审计）/ reject"""

    def __init__(self, repo: Repository, config_path: str | Path):
        self.repo = repo
        self.config_path = Path(config_path)

    # ============== 生成 ==============

    def generate(self, user_id: str, kind: str, payload: dict, *, source: str = "ai") -> dict:
        if kind not in KINDS:
            raise ProposalError(f"不支持的提案类型：{kind}（可选：{'/'.join(KINDS)}）")
        if kind == "config_change":
            built = self._build_config_change(user_id, payload, source)
        elif kind == "task_pause":
            built = self._build_task_pause(user_id, payload, source)
        else:
            built = self._build_dry_run(user_id, payload, source)
        return built

    def _insert(self, user_id: str, kind: str, source: str, title: str,
                payload: dict, diff: list, impact: list, undo: dict,
                config_fingerprint: str | None = None) -> dict:
        merged = dict(payload)
        if config_fingerprint:
            merged["_config_fingerprint"] = config_fingerprint
        pid = uuid4().hex
        token = secrets.token_urlsafe(24)
        now = _utcnow().replace(tzinfo=None)
        with self.repo.engine.begin() as conn:
            conn.execute(ProposalRow.__table__.insert().values(
                id=pid, user_id=user_id, kind=kind, source=source, title=title,
                payload_json=json.dumps(merged, ensure_ascii=False),
                diff_json=json.dumps(diff, ensure_ascii=False),
                impact_json=json.dumps(impact, ensure_ascii=False),
                undo_json=json.dumps(undo, ensure_ascii=False),
                status="pending", confirm_token=token,
                expires_at=now + timedelta(minutes=PROPOSAL_TTL_MINUTES),
                created_at=now,
            ))
        return {
            "proposal_id": pid, "kind": kind, "title": title, "status": "pending",
            "diff": diff, "impact": impact, "undo": undo,
            "confirm_token": token,  # 仅生成响应返回一次，GET 详情不含
            "expires_in_minutes": PROPOSAL_TTL_MINUTES,
            "note": "未确认前不会写入任何配置；确认后执行并进入审计。",
        }

    def _load_config_dict(self) -> tuple[dict, str]:
        if not self.config_path.exists():
            raise ProposalError(f"配置文件不存在：{self.config_path}", 500)
        text = self.config_path.read_text(encoding="utf-8")
        data = yaml.safe_load(text.lstrip("﻿")) or {}
        return data, _fingerprint(text)

    def _build_config_change(self, user_id: str, payload: dict, source: str) -> dict:
        patch = payload.get("patch")
        if not isinstance(patch, dict) or not patch:
            raise ProposalError("config_change 提案需要非空 patch 对象")
        current, fp = self._load_config_dict()
        candidate = json.loads(json.dumps(current))  # 深拷贝
        _deep_merge(candidate, patch)
        diff = _diff(current, candidate)
        if not diff:
            raise ProposalError("提案与当前配置无差异，无需执行")
        impact = [f"配置项将热更新（reload_config）：{d['path']}" for d in diff]
        impact.append("写入前自动备份 config.yaml，可从备份恢复")
        undo = {
            "method": "restore_original_values",
            "originals": {d["path"]: d["old"] for d in diff},
            "backup_hint": "确认执行后备份文件名会写入 result.backup_file，可走配置备份恢复通道",
        }
        return self._insert(user_id, "config_change", source,
                            f"修改配置 {len(diff)} 项", payload, diff, impact, undo,
                            config_fingerprint=fp)

    def _get_task_row(self, user_id: str, task_id: str) -> dict:
        from xianyu_hunter.infra.db_models import TaskRow
        with self.repo.engine.connect() as conn:
            r = conn.execute(select(TaskRow).where(
                TaskRow.id == task_id, TaskRow.user_id == user_id)).mappings().first()
        if r is None:
            raise ProposalError(f"任务不存在：{task_id}", 404)
        return dict(r)

    def _build_task_pause(self, user_id: str, payload: dict, source: str) -> dict:
        task_id = payload.get("task_id")
        if not task_id:
            raise ProposalError("task_pause 提案需要 task_id")
        task = self._get_task_row(user_id, str(task_id))
        current_status = str(task.get("status") or "")
        if current_status != "running":
            raise ProposalError(f"任务当前状态为 {current_status}，无需暂停提案")
        diff = [{
            "path": f"task.{task_id}.status", "op": "modify",
            "old": current_status, "new": "paused",
        }]
        impact = [
            f"任务「{task.get('name') or task_id}」将暂停调度派发",
            "进行中批次不受影响，仅不再触发新一轮采集",
        ]
        undo = {"method": "resume_task", "task_id": str(task_id),
                "restore_status": "running"}
        return self._insert(user_id, "task_pause", source,
                            f"暂停任务「{task.get('name') or task_id}」",
                            payload, diff, impact, undo)

    def _build_dry_run(self, user_id: str, payload: dict, source: str) -> dict:
        item_ids = payload.get("item_ids")
        if not isinstance(item_ids, list) or not item_ids:
            raise ProposalError("dry_run 提案需要非空 item_ids 列表")
        if len(item_ids) > 50:
            raise ProposalError("单提案演练上限 50 件")
        from xianyu_hunter.infra.db_models import ItemRow
        with self.repo.engine.connect() as conn:
            rows = conn.execute(select(ItemRow).where(
                ItemRow.id.in_(item_ids), ItemRow.user_id == user_id)).mappings().all()
        found = {str(r["id"]): r for r in rows}
        missing = [i for i in item_ids if i not in found]
        if missing:
            raise ProposalError(f"商品不存在或不属于当前用户：{missing[:5]}")
        diff = [{
            "path": f"dry_run_orders.{i}", "op": "add", "old": "",
            "new": f"dry_run order for item {i}",
        } for i in item_ids]
        impact = [
            f"将登记 {len(item_ids)} 条演练订单（type=dry_run）",
            "不启动真实浏览器链路，不产生真实订单、不触碰生产账号",
        ]
        undo = {"method": "delete_dry_run_orders", "proposal_id_bound": True,
                "item_ids": list(item_ids)}
        return self._insert(user_id, "dry_run", source,
                            f"对 {len(item_ids)} 件商品发起演练",
                            payload, diff, impact, undo)

    # ============== 读取 ==============

    def get(self, user_id: str, proposal_id: str) -> dict:
        row = self._require(user_id, proposal_id)
        return proposal_to_dict(row)

    def list(self, user_id: str, status: str | None = None, limit: int = 50) -> list[dict]:
        t = ProposalRow.__table__
        stmt = select(t).where(t.c.user_id == user_id)
        if status:
            stmt = stmt.where(t.c.status == status)
        stmt = stmt.order_by(t.c.created_at.desc()).limit(min(limit, 200))
        with self.repo.engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return [proposal_to_dict(SimpleNamespace(**dict(r))) for r in rows]

    def _require(self, user_id: str, proposal_id: str):
        with self.repo.engine.connect() as conn:
            m = conn.execute(select(ProposalRow.__table__).where(
                ProposalRow.__table__.c.id == proposal_id,
                ProposalRow.__table__.c.user_id == user_id)).mappings().first()
        if m is None:
            raise ProposalError("提案不存在", 404)
        return SimpleNamespace(**dict(m))

    # ============== 确认执行（一次性令牌） ==============

    def confirm(self, user_id: str, proposal_id: str, token: str) -> dict:
        row = self._require(user_id, proposal_id)
        if row.status == "executed":
            raise ProposalError("提案已执行，令牌已消费，不可重放", 409)
        if row.status != "pending":
            raise ProposalError(f"提案状态为 {row.status}，不可确认", 409)
        if _is_expired(row.expires_at):
            with self.repo.engine.begin() as conn:
                conn.execute(ProposalRow.__table__.update().where(
                    ProposalRow.id == proposal_id).values(
                    status="expired", confirm_token=None, decided_at=_utcnow()))
            raise ProposalError("提案已过期，请重新生成", 410)
        if not row.confirm_token or not hmac.compare_digest(row.confirm_token, token or ""):
            raise ProposalError("确认令牌无效", 403)

        # 先原子消费令牌（防并发双执行）：只有把 pending+token 更新掉的调用才继续
        now = _utcnow().replace(tzinfo=None)
        with self.repo.engine.begin() as conn:
            consumed = conn.execute(
                ProposalRow.__table__.update().where(
                    ProposalRow.id == proposal_id,
                    ProposalRow.status == "pending",
                    ProposalRow.confirm_token == row.confirm_token,
                ).values(status="confirmed", confirm_token=None, decided_at=now)
            )
            if consumed.rowcount != 1:
                raise ProposalError("提案已被处理（令牌已消费）", 409)

        try:
            result = self._execute(row, user_id, now)
            final_status = "executed"
            error = None
        except Exception as e:
            logger.exception("提案执行失败 %s", proposal_id)
            result = {}
            final_status = "failed"
            error = str(e)
        with self.repo.engine.begin() as conn:
            conn.execute(ProposalRow.__table__.update().where(
                ProposalRow.id == proposal_id).values(
                status=final_status,
                result_json=json.dumps(result, ensure_ascii=False),
                error_message=error))
            self._audit(conn, row, user_id, final_status, result, error, now)
        return {"proposal_id": proposal_id, "status": final_status,
                "result": result, "error": error,
                "audited": True}

    def reject(self, user_id: str, proposal_id: str) -> dict:
        row = self._require(user_id, proposal_id)
        if row.status != "pending":
            raise ProposalError(f"提案状态为 {row.status}，不可拒绝", 409)
        with self.repo.engine.begin() as conn:
            conn.execute(ProposalRow.__table__.update().where(
                ProposalRow.id == proposal_id).values(
                status="rejected", confirm_token=None, decided_at=_utcnow()))
        return {"proposal_id": proposal_id, "status": "rejected"}

    # ============== 执行器 ==============

    def _execute(self, row: ProposalRow, user_id: str, now: datetime) -> dict:
        payload = _loads(row, "payload_json") or {}
        if row.kind == "config_change":
            return self._exec_config(row, payload)
        if row.kind == "task_pause":
            self.repo.update_task_status(str(payload["task_id"]), "paused", user_id)
            return {"task_id": str(payload["task_id"]), "status_set": "paused"}
        return self._exec_dry_run(row, user_id, payload, now)

    def _exec_config(self, row: ProposalRow, payload: dict) -> dict:
        text = self.config_path.read_text(encoding="utf-8")
        if _fingerprint(text) != payload.get("_config_fingerprint"):
            raise ProposalError("配置文件在提案生成后已被改动，diff 可能失真；"
                                "已拒绝执行，请基于最新配置重新提案")
        data = yaml.safe_load(text.lstrip("﻿")) or {}
        backup = self.config_path.parent / f"proposal-{row.id}-config.yaml.bak"
        backup.write_text(text, encoding="utf-8")
        merged = json.loads(json.dumps(data))
        _deep_merge(merged, payload["patch"])
        try:
            from xianyu_hunter.web.routes.api_config import _validate
            check = _validate(merged)
        except ImportError:
            check = {"ok": True, "errors": []}
        if not check.get("ok", True):
            raise ProposalError(f"配置校验失败，已中止写入：{check.get('errors')}")
        self.config_path.write_text(
            yaml.safe_dump(merged, allow_unicode=True, sort_keys=False),
            encoding="utf-8")
        from xianyu_hunter.infra.yaml_config import reload_config
        reload_config()
        return {"written": True, "backup_file": backup.name}

    def _exec_dry_run(self, row: ProposalRow, user_id: str,
                      payload: dict, now: datetime) -> dict:
        from xianyu_hunter.domain.order import OrderStatus
        from xianyu_hunter.infra.db_models import ItemRow, OrderRow
        item_ids = payload["item_ids"]
        with self.repo.engine.connect() as conn:
            rows = conn.execute(select(ItemRow).where(
                ItemRow.id.in_(item_ids))).mappings().all()
        found = {str(r["id"]): r for r in rows}
        created = 0
        with self.repo.engine.begin() as conn:
            for iid in item_ids:
                r = found.get(iid)
                if r is None:
                    continue
                conn.execute(OrderRow.__table__.insert().values(
                    id=uuid4().hex,
                    task_id=r.get("task_id"),
                    item_id=iid,
                    seller_id=r.get("seller_id"),
                    order_no=None,
                    price=float(r.get("price") or 0.0),
                    status=OrderStatus.DRY_RUN.value,
                    type="dry_run",
                    screenshot=None,
                    error=f"FR-30 提案演练登记（proposal={row.id}）：未启动真实浏览器链路",
                    confirmed_at=None,
                    paid_at=None,
                    created_at=now,
                    user_id=user_id,
                ))
                created += 1
        return {"dry_run_orders_created": created, "proposal_id": row.id}

    def _audit(self, conn, row: ProposalRow, user_id: str,
               final_status: str, result: dict, error: str | None,
               now: datetime) -> None:
        conn.execute(ActionAuditRow.__table__.insert().values(
            id=uuid4().hex,
            trace_id=f"proposal-{row.id}",
            user_id=user_id,
            item_id=row.id,
            item_key=row.kind,
            item_type="proposal",
            action=f"proposal.{row.kind}",
            action_label=row.title,
            status="success" if final_status == "executed" else "failed",
            confirmation_level="confirm_token",
            request_id=f"proposal-{row.id}",
            confirm_token=None,  # 令牌已消费，审计不落明文
            expires_at=row.expires_at,
            payload_json=json.dumps(_loads(row, "payload_json") or {}, ensure_ascii=False),
            result_json=json.dumps({"proposal_status": final_status,
                                    "result": result, "error": error}, ensure_ascii=False),
            error_code=None if final_status == "executed" else "PROPOSAL_EXEC_FAILED",
            error_message=error,
            started_at=now,
            finished_at=now,
            created_at=now,
        ))
