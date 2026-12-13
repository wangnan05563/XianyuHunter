"""T08761 / T08768 回归单测：手动关联可见性与聊天时间戳时区。"""
from datetime import datetime, timedelta, timezone

from xianyu_hunter.infra.repo_chatbot import _serialize_dt
from xianyu_hunter.infra.repo_links import TaskLinksMixin


class _LinksRepo(TaskLinksMixin):
    """仅借用混入方法，不建立数据库连接。"""


def test_manual_link_visible_even_when_title_does_not_match_keyword():
    repo = _LinksRepo()
    task = {"keyword": "联调关键词E", "min_price": 10, "max_price": 20}
    row = {"source": "manual", "display": {"note": "手动添加"}}
    assert repo._task_link_matches_task(row, task) is True


def test_auto_link_still_filtered_by_keyword():
    repo = _LinksRepo()
    task = {"keyword": "联调关键词E"}
    row = {"source": "auto", "display": {"title": "完全无关的商品"}}
    assert repo._task_link_matches_task(row, task) is False


def test_filter_task_links_keeps_manual_row_without_price():
    repo = _LinksRepo()
    task = {"keyword": "联调关键词E", "min_price": 10, "max_price": 20}
    rows = [
        {"source": "manual", "display": {"note": "手动添加"}},
        {"source": "auto", "display": {"title": "无关商品"}},
    ]
    assert repo._filter_task_links(rows, task) == [rows[0]]


def test_serialize_dt_marks_naive_database_time_as_utc():
    naive = datetime(2026, 12, 12, 12, 51, 50, 199149)
    assert _serialize_dt(naive) == "2026-12-12T12:51:50.199149+00:00"


def test_serialize_dt_normalizes_aware_time_to_utc():
    aware = datetime(2026, 12, 12, 20, 51, 50, tzinfo=timezone(timedelta(hours=8)))
    assert _serialize_dt(aware) == "2026-12-12T12:51:50+00:00"
