"""FR-30 AI 提案生成与确认机制（T06798）测试

覆盖验收：
- 提案含 diff / 影响范围 / 撤销方式
- 未确认不写任何配置
- 确认令牌一次性（消费、重放、错误令牌、过期）
- 写入后进审计（action_audits）
REST 走 bare FastAPI + 手挂 container 隔离。
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xianyu_hunter.infra.db_models import (
    ActionAuditRow,
    ItemRow,
    ProposalRow,
    TaskRow,
    _utcnow,
)
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.proposal import ProposalEngine, ProposalError

CONFIG_TEXT = """\
server:
  port: 8001
eval:
  pass_score: 60
notify:
  enabled: true
"""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = Repository(db_path=str(tmp_path / "fr30.db"))
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG_TEXT, encoding="utf-8")
    engine = ProposalEngine(repo, cfg)
    # 隔离真实全局配置热更新与 AppConfig 全量校验（校验本身另有专项用例）
    import xianyu_hunter.web.routes.api_config as api_config
    import xianyu_hunter.infra.yaml_config as yaml_config
    monkeypatch.setattr(api_config, "_validate", lambda data: {"ok": True, "errors": []})
    monkeypatch.setattr(yaml_config, "reload_config", lambda: None)
    return repo, cfg, engine


def _confirm(env, pid, token):
    return env[2].confirm("default", pid, token)


# ============== 生成：diff/impact/undo，未确认零写入 ==============

def test_config_proposal_has_diff_impact_undo_and_no_write(env):
    repo, cfg, engine = env
    out = engine.generate("default", "config_change",
                          {"patch": {"eval": {"pass_score": 70}}})
    assert out["status"] == "pending"
    assert out["diff"] == [{
        "path": "eval.pass_score", "op": "modify",
        "old": json.dumps(60), "new": json.dumps(70),
    }]
    assert any("eval.pass_score" in i for i in out["impact"])
    assert out["undo"]["originals"]["eval.pass_score"] == json.dumps(60)
    assert out["confirm_token"]
    # 未确认：config.yaml 一字未动
    assert cfg.read_text(encoding="utf-8") == CONFIG_TEXT


def test_config_proposal_rejects_noop_and_unknown_kind(env):
    repo, cfg, engine = env
    with pytest.raises(ProposalError):
        engine.generate("default", "config_change", {"patch": {"eval": {"pass_score": 60}}})
    with pytest.raises(ProposalError):
        engine.generate("default", "delete_everything", {})


def test_sensitive_paths_are_redacted_in_diff(env):
    repo, cfg, engine = env
    cfg.write_text(CONFIG_TEXT + "auth:\n  cookie: 'SECRET-VALUE'\n", encoding="utf-8")
    out = engine.generate("default", "config_change",
                          {"patch": {"auth": {"cookie": "NEW-VALUE"}}})
    entry = out["diff"][0]
    assert entry["old"] == "" and entry["new"] == ""
    assert "SECRET-VALUE" not in json.dumps(out, ensure_ascii=False)


def test_get_detail_never_returns_token(env):
    repo, cfg, engine = env
    pid = engine.generate("default", "config_change",
                          {"patch": {"server": {"port": 9000}}})["proposal_id"]
    detail = engine.get("default", pid)
    assert "confirm_token" not in detail
    assert detail["diff"]


# ============== 确认：一次性令牌语义 ==============

def test_confirm_executes_consumes_token_and_audits(env):
    repo, cfg, engine = env
    out = engine.generate("default", "config_change",
                          {"patch": {"eval": {"pass_score": 70}}})
    res = _confirm(env, out["proposal_id"], out["confirm_token"])
    assert res["status"] == "executed" and res["audited"]
    data = yaml.safe_load(cfg.read_text(encoding="utf-8"))
    assert data["eval"]["pass_score"] == 70
    # 备份存在
    backups = list(cfg.parent.glob(f"proposal-{out['proposal_id']}-*.bak"))
    assert backups and "pass_score: 60" in backups[0].read_text(encoding="utf-8")
    # 令牌已消费
    with repo.engine.connect() as conn:
        row = conn.execute(ProposalRow.__table__.select().where(
            ProposalRow.id == out["proposal_id"])).mappings().first()
    assert row["confirm_token"] is None and row["status"] == "executed"
    with repo.engine.connect() as conn:
        audit = conn.execute(ActionAuditRow.__table__.select().where(
            ActionAuditRow.request_id == f"proposal-{out['proposal_id']}")).mappings().first()
    assert audit and audit["action"] == "proposal.config_change"
    assert audit["confirmation_level"] == "confirm_token"
    assert audit["confirm_token"] is None  # 审计不落令牌明文
    assert audit["status"] == "success"


def test_replay_confirm_rejected(env):
    repo, cfg, engine = env
    out = engine.generate("default", "config_change",
                          {"patch": {"eval": {"pass_score": 70}}})
    _confirm(env, out["proposal_id"], out["confirm_token"])
    with pytest.raises(ProposalError) as e:
        _confirm(env, out["proposal_id"], out["confirm_token"])
    assert e.value.status_code == 409
    # 配置只被写过一次（值不变）
    assert yaml.safe_load(cfg.read_text(encoding="utf-8"))["eval"]["pass_score"] == 70


def test_wrong_token_403_keeps_pending(env):
    repo, cfg, engine = env
    out = engine.generate("default", "config_change",
                          {"patch": {"eval": {"pass_score": 70}}})
    with pytest.raises(ProposalError) as e:
        _confirm(env, out["proposal_id"], "bad-token")
    assert e.value.status_code == 403
    assert cfg.read_text(encoding="utf-8") == CONFIG_TEXT


def test_expired_proposal_410(env):
    repo, cfg, engine = env
    out = engine.generate("default", "config_change",
                          {"patch": {"eval": {"pass_score": 70}}})
    with repo.engine.begin() as conn:
        conn.execute(ProposalRow.__table__.update().where(
            ProposalRow.id == out["proposal_id"]).values(
            expires_at=(_utcnow() - timedelta(minutes=1)).replace(tzinfo=None)))
    with pytest.raises(ProposalError) as e:
        _confirm(env, out["proposal_id"], out["confirm_token"])
    assert e.value.status_code == 410
    with repo.engine.connect() as conn:
        st = conn.execute(ProposalRow.__table__.select().where(
            ProposalRow.id == out["proposal_id"])).mappings().first()["status"]
    assert st == "expired" and cfg.read_text(encoding="utf-8") == CONFIG_TEXT


def test_stale_config_fingerprint_refuses_write(env):
    repo, cfg, engine = env
    out = engine.generate("default", "config_change",
                          {"patch": {"eval": {"pass_score": 70}}})
    # 提案生成后配置被外部改动 → 执行时拒绝
    cfg.write_text(CONFIG_TEXT.replace("pass_score: 60", "pass_score: 55"),
                   encoding="utf-8")
    res = _confirm(env, out["proposal_id"], out["confirm_token"])
    assert res["status"] == "failed" and "重新提案" in res["error"]
    # 外部改动未被覆盖
    assert yaml.safe_load(cfg.read_text(encoding="utf-8"))["eval"]["pass_score"] == 55


def test_validation_failure_aborts_write(env, monkeypatch):
    repo, cfg, engine = env
    import xianyu_hunter.web.routes.api_config as api_config
    monkeypatch.setattr(api_config, "_validate",
                        lambda data: {"ok": False, "errors": ["bad value"]})
    out = engine.generate("default", "config_change",
                          {"patch": {"eval": {"pass_score": 70}}})
    res = _confirm(env, out["proposal_id"], out["confirm_token"])
    assert res["status"] == "failed" and "校验失败" in res["error"]
    assert cfg.read_text(encoding="utf-8") == CONFIG_TEXT


# ============== task_pause / dry_run ==============

def _seed_task(repo, status="running"):
    with repo.engine.begin() as conn:
        conn.execute(TaskRow.__table__.insert().values(
            id="t1", user_id="default", name="相机监控", keyword="相机",
            status=status))


def _seed_items(repo, n=2):
    with repo.engine.begin() as conn:
        for i in range(n):
            conn.execute(ItemRow.__table__.insert().values(
                id=f"i{i}", user_id="default", task_id="t1", seller_id="s1",
                title=f"商品{i}", price=100.0 + i))


def test_task_pause_confirm_sets_paused(env):
    repo, cfg, engine = env
    _seed_task(repo)
    out = engine.generate("default", "task_pause", {"task_id": "t1"})
    assert out["diff"][0]["new"] == "paused"
    assert any("暂停" in i for i in out["impact"])
    assert out["undo"] == {"method": "resume_task", "task_id": "t1",
                           "restore_status": "running"}
    res = _confirm(env, out["proposal_id"], out["confirm_token"])
    assert res["status"] == "executed"
    with repo.engine.connect() as conn:
        st = conn.execute(TaskRow.__table__.select().where(
            TaskRow.id == "t1")).mappings().first()["status"]
    assert st == "paused"


def test_task_pause_rejects_non_running_and_missing(env):
    repo, cfg, engine = env
    _seed_task(repo, status="paused")
    with pytest.raises(ProposalError):
        engine.generate("default", "task_pause", {"task_id": "t1"})
    with pytest.raises(ProposalError) as e:
        engine.generate("default", "task_pause", {"task_id": "ghost"})
    assert e.value.status_code == 404


def test_dry_run_confirm_registers_orders(env):
    repo, cfg, engine = env
    _seed_task(repo)
    _seed_items(repo, 2)
    out = engine.generate("default", "dry_run", {"item_ids": ["i0", "i1"]})
    assert len(out["diff"]) == 2
    assert any("不产生真实订单" in i for i in out["impact"])
    res = _confirm(env, out["proposal_id"], out["confirm_token"])
    assert res["status"] == "executed"
    assert res["result"]["dry_run_orders_created"] == 2
    from xianyu_hunter.infra.db_models import OrderRow
    with repo.engine.connect() as conn:
        rows = conn.execute(OrderRow.__table__.select().where(
            OrderRow.type == "dry_run")).mappings().all()
    assert len(rows) == 2
    assert all("proposal=" in (r["error"] or "") for r in rows)


def test_dry_run_validation(env):
    repo, cfg, engine = env
    _seed_items(repo, 1)
    with pytest.raises(ProposalError):
        engine.generate("default", "dry_run", {"item_ids": []})
    with pytest.raises(ProposalError):
        engine.generate("default", "dry_run", {"item_ids": ["ghost"]})
    with pytest.raises(ProposalError):
        engine.generate("default", "dry_run", {"item_ids": [f"x{i}" for i in range(51)]})


def test_reject_consumes_token(env):
    repo, cfg, engine = env
    out = engine.generate("default", "config_change",
                          {"patch": {"eval": {"pass_score": 70}}})
    res = engine.reject("default", out["proposal_id"])
    assert res["status"] == "rejected"
    with pytest.raises(ProposalError):
        _confirm(env, out["proposal_id"], out["confirm_token"])
    assert cfg.read_text(encoding="utf-8") == CONFIG_TEXT


# ============== REST 集成 ==============

class _FakeContainer:
    def __init__(self, repo, cfg, engine):
        self.repo = repo
        self.proposal_engine = engine


@pytest.fixture()
def client(env):
    repo, cfg, engine = env
    from xianyu_hunter.web.routes import api_proposals
    app = FastAPI()
    app.include_router(api_proposals.router)

    from xianyu_hunter.web.deps import get_container
    fc = _FakeContainer(repo, cfg, engine)
    app.dependency_overrides[get_container] = lambda: fc
    with TestClient(app) as c:
        yield c


def test_rest_generate_confirm_flow(client, env):
    repo, cfg, _ = env
    resp = client.post("/api/v3/proposals/generate", json={
        "kind": "config_change", "payload": {"patch": {"server": {"port": 9999}}}})
    assert resp.status_code == 200
    body = resp.json()
    pid, token = body["proposal_id"], body["confirm_token"]
    assert "confirm_token" not in client.get(f"/api/v3/proposals/{pid}").json()
    ok = client.post(f"/api/v3/proposals/{pid}/confirm", json={"token": token})
    assert ok.status_code == 200 and ok.json()["status"] == "executed"
    replay = client.post(f"/api/v3/proposals/{pid}/confirm", json={"token": token})
    assert replay.status_code == 409
    lst = client.get("/api/v3/proposals", params={"status": "executed"}).json()
    assert lst["total"] == 1


def test_rest_rejects_unknown_kind_and_bad_token(client):
    assert client.post("/api/v3/proposals/generate",
                       json={"kind": "hack"}).status_code == 400
    resp = client.post("/api/v3/proposals/generate", json={
        "kind": "config_change", "payload": {"patch": {"server": {"port": 8002}}}})
    pid = resp.json()["proposal_id"]
    assert client.post(f"/api/v3/proposals/{pid}/confirm",
                       json={"token": "nope"}).status_code == 403
    assert client.post(f"/api/v3/proposals/{pid}/reject").status_code == 200
