"""FR-11 演练 2.0（T06789）：五步报告 / 硬中止 / 脱敏截图 / 诊断包

覆盖：
1. 商品级演练编排五步齐全（采集→去重→评估→决策→执行），执行步复用 Buyer 硬中止链路，
   含分段耗时与脱敏截图，演练不写真实订单；
2. 触发端点：404 / 预检未通过 409（服务端网关不可绕过）/ 正常受理返回 report_id；
3. 任务级：执行快照 → 五步报告转换、事件持久化、按 report_id 读取；
4. 诊断包 zip：report.json + report.md + manifest + 截图；
5. 硬中止源码守卫（中止点先于提交订单点击）与 Buyer 确认页脱敏截图；
6. 演练不占单日额度（dry_run 短路真实订单上限护栏）。
"""
from __future__ import annotations

import asyncio
import io
import json
import tempfile
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import UserCookieRow, _utcnow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules import rehearsal
from xianyu_hunter.modules.task_execution import TaskExecutionTracker
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

_TEST_TOKEN = "test-token-rehearsal"
STEP_ORDER = ["collect", "dedup", "evaluate", "decide", "execute"]


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "test.db"))
        yield repo
        repo.engine.dispose()


@pytest.fixture
def rehearsal_home(tmp_path, monkeypatch) -> Path:
    """把演练产物目录重定向到 tmp，避免测试污染真实 data 目录。"""
    home = tmp_path / "data"
    monkeypatch.setattr(rehearsal, "get_data_dir", lambda: home)
    return home


class _FakeBuyer:
    def __init__(self, *, stopped=True, error=""):
        self._dry_run_artifact_dir = None
        self.calls: list[dict] = []
        self._stopped = stopped
        self._error = error
        self.timings = {
            "total_sec": 8.5,
            "navigate_sec": 3.2,
            "click_buy_now_sec": 1.1,
            "wait_order_page_sec": 4.0,
            "submit_order_sec": None,
            "screenshot": "confirm_page_masked.png",
        }

    async def buy(self, *, task_id, item_id, expected_price, page=None, dry_run=False):
        from xianyu_hunter.domain.order import BuyOutcome, BuyResult
        self.calls.append({
            "task_id": task_id, "item_id": item_id,
            "expected_price": expected_price, "dry_run": dry_run,
            "artifact_dir": self._dry_run_artifact_dir,
        })
        if self._stopped:
            return BuyResult(
                outcome=BuyOutcome.DRY_RUN_STOPPED,
                error="dry_run: 已到订单确认页，提交订单前硬中止",
                dry_run_timings=self.timings,
            )
        return BuyResult(outcome=BuyOutcome.FAILED, error=self._error,
                         dry_run_timings=self.timings)


def _fake_container(tmp_repo, buyer):
    class _C:
        pass
    c = _C()
    c.repo = tmp_repo
    c.buyer = buyer
    return c


def _seed_item(repo, *, item_id="i1", with_cookie=True):
    repo.upsert_task({
        "id": "t1", "name": "机会任务", "keyword": "k", "max_price": 200.0,
        "cron": "*/1 * * * *", "use_cron": 0, "interval_seconds": 60.0,
        "mode": "confirm", "status": "running", "user_id": "default",
    })
    repo.upsert_item({
        "id": item_id, "task_id": "t1", "title": f"商品-{item_id}", "price": 100.0,
        "first_seen": _utcnow(), "last_seen": _utcnow(), "is_sold": 0,
        "user_id": "default", "seller_id": "s1", "want_cnt": 5, "view_cnt": 100,
    })
    repo.save_evaluation({
        "item_id": item_id, "score": 90, "risk_level": "low",
        "created_at": _utcnow(), "user_id": "default",
    })
    if with_cookie:
        with repo.engine.begin() as conn:
            conn.execute(UserCookieRow.__table__.insert().values(
                user_id="default", host_key=".goofish.com", name="unb",
                value="12345678", path="/", expires=-1, is_secure=1, is_httponly=1,
            ))


@pytest.fixture
def client(tmp_repo, rehearsal_home, monkeypatch) -> TestClient:
    test_settings = Settings(web_token=_TEST_TOKEN)
    monkeypatch.setattr("xianyu_hunter.config.get_settings", lambda: test_settings)
    monkeypatch.setattr("xianyu_hunter.web.app.get_settings", lambda: test_settings, raising=False)

    class _FakeContainer:
        def __init__(self, repo):
            self.repo = repo

            class _EmptyNotifierHub:
                notifiers = []

            self.notifier_hub = _EmptyNotifierHub()

            class _EmptyCollector:
                browser = None

            self.collector = _EmptyCollector()
            self.buyer = None

    app.dependency_overrides[get_container] = lambda: _FakeContainer(tmp_repo)
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TEST_TOKEN}"}


# ============== 1. 商品级演练编排（直接驱动，后台任务在 TestClient 下不可靠） ==============

def test_item_rehearsal_orchestration_five_steps(tmp_repo, rehearsal_home):
    from xianyu_hunter.web.routes.api_opportunities import _execute_item_rehearsal

    _seed_item(tmp_repo)
    buyer = _FakeBuyer()
    container = _fake_container(tmp_repo, buyer)
    row = {"item_id": "i1", "task_id": "t1", "title": "商品-i1", "price": 100.0,
           "score": 90, "risk_level": "low"}
    precheck = {"passed": True, "checks": [{"key": "login"}], "warnings": []}

    report = asyncio.run(_execute_item_rehearsal(
        container, "default", "i1", row, "rpt-item-1", precheck,
    ))

    keys = [s["key"] for s in report["steps"]]
    assert keys == STEP_ORDER
    assert [s["label"] for s in report["steps"]][:4] == ["采集", "去重", "评估", "决策"]
    execute = report["steps"][4]
    assert execute["status"] == "passed"
    assert "硬中止" in execute["detail"]
    assert execute["duration_ms"] == 8500
    assert execute["screenshot"] == "confirm_page_masked.png"

    # 演练以 dry_run=True 调 Buyer，且中止点截图目录被注入并清理
    assert buyer.calls and buyer.calls[0]["dry_run"] is True
    assert buyer.calls[0]["artifact_dir"] and Path(buyer.calls[0]["artifact_dir"]).is_dir()
    assert buyer._dry_run_artifact_dir is None

    # 不产生真实订单：orders 表为空（Buyer 假件未写，编排层也不写）
    with tmp_repo.engine.connect() as conn:
        from sqlalchemy import text
        n = conn.execute(text("SELECT COUNT(*) FROM orders")).scalar()
    assert n == 0

    rehearsal.save_report(tmp_repo, report)
    assert rehearsal.load_report(tmp_repo, "rpt-item-1")["scope"] == "item"


def test_item_rehearsal_execute_step_fail_reason(tmp_repo, rehearsal_home):
    from xianyu_hunter.web.routes.api_opportunities import _execute_item_rehearsal

    _seed_item(tmp_repo)
    buyer = _FakeBuyer(stopped=False, error="dry_run 异常: 未找到「立即购买」按钮")
    container = _fake_container(tmp_repo, buyer)
    row = {"item_id": "i1", "task_id": "t1", "price": 100.0, "score": 90, "risk_level": "low"}

    report = asyncio.run(_execute_item_rehearsal(
        container, "default", "i1", row, "rpt-item-2",
        {"passed": True, "checks": [], "warnings": []},
    ))
    execute = report["steps"][4]
    assert execute["status"] == "failed"
    assert "立即购买" in execute["fail_reason"]
    assert rehearsal.report_is_ok(report) is False


# ============== 2. 触发端点 ==============

def test_rehearsal_endpoint_404(client):
    # 不存在的机会 → 404
    resp = client.post("/api/opportunities/nope/rehearsal", headers=_headers())
    assert resp.status_code == 404


def test_rehearsal_endpoint_blocked_by_precheck_gate(tmp_repo, client):
    # 无登录 Cookie → FR-10 预检 login fail → 演练未发起（服务端网关不可绕过）
    _seed_item(tmp_repo, item_id="i2", with_cookie=False)
    resp = client.post("/api/opportunities/i2/rehearsal", headers=_headers())
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["message"] == "执行前检查未通过，演练未发起"
    assert any(c["key"] == "login" and c["status"] == "fail" for c in detail["checklist"])
    assert rehearsal.load_report(tmp_repo, "anything") is None


# ============== 3. 任务级：执行快照 → 五步报告 + 持久化/读取端点 ==============

def test_task_snapshot_to_report_and_endpoints(tmp_repo, client, rehearsal_home):
    tracker = TaskExecutionTracker(tmp_repo, "t1")
    tracker.start_run()
    tracker.complete_stage("collect")
    tracker.start_stage("dedup")
    tracker.complete_stage("dedup")
    tracker.start_stage("evaluate")
    tracker.fail_stage("evaluate", "评估异常: LLM 超时")

    steps = rehearsal.steps_from_snapshot(tracker.snapshot())
    assert [s["key"] for s in steps] == STEP_ORDER
    assert steps[0]["status"] == "passed"
    assert steps[2]["status"] == "failed"
    assert steps[2]["fail_reason"] == "评估异常: LLM 超时"
    assert steps[4]["status"] == "skipped"  # 未到达

    rehearsal.enrich_execute_step(
        steps, dry_run_timings={"total_sec": 2.5, "screenshot": "confirm_page_masked.png"},
        stopped=True,
    )
    assert steps[4]["status"] == "passed"
    assert steps[4]["duration_ms"] == 2500

    report = rehearsal.build_report(
        report_id="rpt-task-1", scope="task", task_id="t1", item_id=None, steps=steps,
    )
    rehearsal.save_report(tmp_repo, report)

    got = client.get("/api/rehearsal/rpt-task-1", headers=_headers())
    assert got.status_code == 200
    body = got.json()
    assert body["scope"] == "task"
    assert body["hard_stop_point"] == "订单确认页（提交订单动作之前）"
    assert body["guarantees"] == ["不产生真实订单", "不占单日额度", "不触发交易"]

    lst = client.get("/api/rehearsal", params={"task_id": "t1"}, headers=_headers()).json()
    assert [r["report_id"] for r in lst["reports"]] == ["rpt-task-1"]

    assert client.get("/api/rehearsal/rpt-missing", headers=_headers()).status_code == 404


# ============== 4. 诊断包 ==============

def test_bundle_zip_contains_report_and_screenshot(tmp_repo, client, rehearsal_home):
    from xianyu_hunter.web.routes.api_opportunities import _execute_item_rehearsal

    _seed_item(tmp_repo)
    buyer = _FakeBuyer()
    report = asyncio.run(_execute_item_rehearsal(
        _fake_container(tmp_repo, buyer), "default", "i1",
        {"item_id": "i1", "task_id": "t1", "price": 100.0, "score": 90},
        "rpt-zip-1", {"passed": True, "checks": [], "warnings": []},
    ))
    rehearsal.save_report(tmp_repo, report)

    # 模拟一张脱敏截图落盘
    art = rehearsal_home / "rehearsal" / "rpt-zip-1"
    art.mkdir(parents=True, exist_ok=True)
    (art / "confirm_page_masked.png").write_bytes(b"\x89PNG fake")

    resp = client.get("/api/rehearsal/rpt-zip-1/bundle", headers=_headers())
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        names = set(zf.namelist())
        assert {"report.json", "report.md", "manifest.json",
                "screenshots/confirm_page_masked.png"} <= names
        payload = json.loads(zf.read("report.json"))
        assert payload["report_id"] == "rpt-zip-1"
        md = zf.read("report.md").decode("utf-8")
        assert "演练 2.0 报告" in md and "| 执行（硬中止） | passed |" in md


# ============== 5. Buyer 硬中止源码守卫 + 确认页脱敏截图 ==============

def test_hard_stop_guard_in_source():
    src = Path("backend/xianyu_hunter/modules/buyer.py").read_text(encoding="utf-8")
    flow = src[src.index("async def _execute_buy_flow"):]
    stop = flow.index("# FR-C3-2 硬中止点")
    submit = flow.index("await self._click_submit_order(page)")
    assert stop < submit, "演练中止点必须先于提交订单点击"
    assert "await self._capture_dry_run_screenshot(page, timings)" in flow[stop:submit]


def test_capture_dry_run_screenshot_masks_and_saves(tmp_repo, tmp_path):
    from xianyu_hunter.modules.buyer import Buyer

    captured: dict = {}

    class _FakePage:
        async def evaluate(self, script):
            captured["script"] = script
            return 2

        async def screenshot(self, path=None, full_page=False):
            captured["path"] = path
            Path(path).write_bytes(b"\x89PNG fake")
            return b"\x89PNG fake"

    buyer = Buyer(browser=None, repository=tmp_repo)
    buyer._dry_run_artifact_dir = str(tmp_path / "art")
    timings: dict = {}
    asyncio.run(buyer._capture_dry_run_screenshot(_FakePage(), timings))

    assert timings["screenshot"] == "confirm_page_masked.png"
    assert Path(captured["path"]).is_file()
    # 脱敏脚本先于截图执行，且覆盖手机号/地址/订单编号模式
    script = captured["script"]
    for pattern in (r"1[3-9]\d{9}", "收货", "订单编号"):
        assert pattern in script
    # 未配置目录时静默跳过
    buyer._dry_run_artifact_dir = None
    asyncio.run(buyer._capture_dry_run_screenshot(_FakePage(), timings))


def test_dry_run_does_not_consume_daily_quota(tmp_repo, monkeypatch):
    from xianyu_hunter.modules.buyer import Buyer

    buyer = Buyer(browser=None, repository=tmp_repo)
    monkeypatch.setattr(buyer, "_daily_order_limit", lambda: 1)
    # 今日已有一笔真实落单 → 真实链路被护栏拦截
    repo_buyer = tmp_repo
    repo_buyer.upsert_order({
        "id": "o-real-1", "item_id": "other", "task_id": "t1", "order_no": "N1",
        "price": 9.9, "status": "pending_pay", "type": "real",
        "created_at": _utcnow(),
    })
    assert buyer._check_daily_limit("i1", dry_run=False) is not None
    # 演练不占额度也不受额度限制（PRD FR-11 验收）
    assert buyer._check_daily_limit("i1", dry_run=True) is None
