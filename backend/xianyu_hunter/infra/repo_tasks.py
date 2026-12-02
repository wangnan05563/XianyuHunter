"""Tasks 领域数据访问 - 任务 CRUD

提供：
- upsert_task / get_task / list_tasks / list_tasks_with_last_seen / list_task_options / count_tasks / update_task_status
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import desc, func, or_, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from xianyu_hunter.infra.db_models import _utcnow, ItemRow, TaskRow

# 下拉候选的硬上限：id+name 三列极轻，放宽到千级仍远小于列表接口的 200 上限
TASK_OPTIONS_LIMIT = 1000


class TasksMixin:
    """Tasks 领域的 Repository 方法"""

    def upsert_task(self, task: dict) -> None:
        """插入或更新任务"""
        with self.engine.begin() as conn:
            stmt = sqlite_insert(TaskRow).values(**task)
            update_cols = {c: stmt.excluded[c] for c in task.keys() if c != "id"}
            stmt = stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols)
            conn.execute(stmt)

    def update_task_configs(
        self,
        changes: list[tuple[str, dict, Any]],
        user_id: str,
    ) -> dict[str, str]:
        """按版本和归属原子更新任务配置，任一冲突则整批回滚。"""
        failures: dict[str, str] = {}
        with self.engine.begin() as conn:
            for task_id, updates, expected_updated_at in changes:
                if isinstance(expected_updated_at, str):
                    expected_updated_at = datetime.fromisoformat(expected_updated_at)
                if expected_updated_at.tzinfo is not None:
                    expected_updated_at = expected_updated_at.astimezone(timezone.utc).replace(tzinfo=None)
                current = conn.execute(
                    select(TaskRow.user_id, TaskRow.updated_at).where(TaskRow.id == task_id)
                ).first()
                if current is None:
                    failures[task_id] = "not_found"
                    continue
                if current.user_id != user_id:
                    failures[task_id] = "forbidden"
                    continue
                if current.updated_at != expected_updated_at:
                    failures[task_id] = "conflict"
                    continue
                result = conn.execute(
                    TaskRow.__table__.update()
                    .where(
                        TaskRow.id == task_id,
                        TaskRow.user_id == user_id,
                        TaskRow.updated_at == expected_updated_at,
                    )
                    .values(**updates, updated_at=_utcnow())
                )
                if result.rowcount != 1:
                    failures[task_id] = "conflict"
            if failures:
                conn.rollback()
        return failures

    def get_task(self, task_id: str, user_id: str | None = None) -> dict | None:
        # user_id 多用户隔离：与 list_tasks 保持一致
        # 路由层（api_task_links/api_task_deps）已普遍传入 user_id，
        # 缺失此参数会抛 TypeError 被全局异常处理器兜底为 500 "内部服务器错误"
        with self.engine.connect() as conn:
            stmt = select(TaskRow).where(TaskRow.id == task_id)
            if user_id is not None:
                stmt = stmt.where(TaskRow.user_id == user_id)
            row = conn.execute(stmt).first()
            return self._row_to_dict(row) if row else None

    @staticmethod
    def _apply_keyword_filter(stmt, q: str | None):
        """关键词模糊匹配任务名 / 关键词 / 任务 ID（列表搜索框用）

        走 SQL 层而不是前端过滤：列表是 limit/offset 分页，前端只拿得到当前页，
        在几百个任务里「搜不到下一页的命中项」会被当成功能坏了（2026-11-20 UI 走查）。
        """
        if not q:
            return stmt
        like = f"%{q}%"
        return stmt.where(or_(
            TaskRow.name.ilike(like),
            TaskRow.keyword.ilike(like),
            TaskRow.id.ilike(like),
        ))

    def list_tasks(self, status: str | None = None, limit: int | None = None, offset: int = 0,
                   user_id: str | None = None, q: str | None = None) -> list[dict]:
        with self.engine.connect() as conn:
            stmt = select(TaskRow)
            if status:
                stmt = stmt.where(TaskRow.status == status)
            else:
                # 未指定状态时默认排除软删除任务
                stmt = stmt.where(TaskRow.status != "deleted")
            if user_id is not None:
                stmt = stmt.where(TaskRow.user_id == user_id)
            stmt = self._apply_keyword_filter(stmt, q)
            stmt = stmt.order_by(desc(TaskRow.created_at))
            if limit is not None:
                stmt = stmt.limit(limit).offset(offset)
            rows = conn.execute(stmt).all()
            return [self._row_to_dict(r) for r in rows]

    def list_tasks_with_last_seen(self, status: str | None = None, limit: int | None = None,
                                   offset: int = 0, user_id: str | None = None,
                                   q: str | None = None) -> list[dict]:
        """列出任务 + 每个任务最后一次抓到商品的时间（LEFT JOIN + GROUP BY 一次性聚合）"""
        last_seen_subq = (
            select(ItemRow.task_id, func.max(ItemRow.last_seen).label("last_seen_at"))
            .where(ItemRow.task_id.is_not(None))
            .group_by(ItemRow.task_id)
            .subquery()
        )
        with self.engine.connect() as conn:
            stmt = (
                select(*TaskRow.__table__.c, last_seen_subq.c.last_seen_at)
                .outerjoin(last_seen_subq, last_seen_subq.c.task_id == TaskRow.id)
            )
            if status:
                stmt = stmt.where(TaskRow.status == status)
            else:
                # 未明确指定状态时，默认排除已软删除的任务
                # 必须在 SQL 层排除，否则 limit/offset 在内存过滤前已截断
                stmt = stmt.where(TaskRow.status != "deleted")
            if user_id is not None:
                stmt = stmt.where(TaskRow.user_id == user_id)
            stmt = self._apply_keyword_filter(stmt, q)
            stmt = stmt.order_by(desc(TaskRow.created_at))
            if limit is not None:
                stmt = stmt.limit(limit).offset(offset)
            rows = conn.execute(stmt).all()
            out: list[dict] = []
            for r in rows:
                d = self._row_to_dict(r)
                if d.get("last_seen_at") is not None:
                    d["last_seen_at"] = d["last_seen_at"].isoformat()
                out.append(d)
            return out

    def list_task_options(self, user_id: str | None = None, limit: int = TASK_OPTIONS_LIMIT) -> list[dict]:
        """任务下拉候选：只取 id / name / keyword。

        与 list_tasks 的区别是刻意不 JOIN items、不返回 config 大字段，
        因此调用方可以把它当「全量候选」用，而不必受列表分页的 limit 牵连。
        """
        with self.engine.connect() as conn:
            stmt = select(TaskRow.id, TaskRow.name, TaskRow.keyword).where(TaskRow.status != "deleted")
            if user_id is not None:
                stmt = stmt.where(TaskRow.user_id == user_id)
            stmt = stmt.order_by(desc(TaskRow.created_at)).limit(max(1, limit))
            return [{"id": r.id, "name": r.name, "keyword": r.keyword} for r in conn.execute(stmt)]

    def count_tasks(self, status: str | None = None, user_id: str | None = None,
                    q: str | None = None) -> int:
        """统计任务数（带 status / 关键词过滤）。不传 status = 排除已删除"""
        with self.engine.connect() as conn:
            stmt = select(func.count()).select_from(TaskRow)
            if status:
                stmt = stmt.where(TaskRow.status == status)
            else:
                # 默认排除软删除任务
                stmt = stmt.where(TaskRow.status != "deleted")
            if user_id is not None:
                stmt = stmt.where(TaskRow.user_id == user_id)
            stmt = self._apply_keyword_filter(stmt, q)
            return int(conn.execute(stmt).scalar() or 0)

    def update_task_status(self, task_id: str, status: str, user_id: str | None = None) -> None:
        """更新任务状态

        user_id 不为 None 时附加 WHERE 过滤，确保不会跨用户更新（深度防御）。
        为什么需要兜底：API 层已校验 task 归属权，但调用方若遗漏校验，
        repo 层仍能阻止越权写入。SQLAlchemy 的 .where() 可链式追加条件。
        """
        with self.engine.begin() as conn:
            stmt = TaskRow.__table__.update().where(TaskRow.id == task_id)
            if user_id is not None:
                stmt = stmt.where(TaskRow.user_id == user_id)
            conn.execute(stmt.values(status=status, updated_at=_utcnow()))

    def update_task_execution_state(
        self,
        task_id: str,
        state_json: str,
        expected_lease_id: str | None = None,
    ) -> bool:
        """写入任务执行快照；传入 expected_lease_id 时做乐观租约校验。

        T06888：同一任务在进程重启/重复调度后可能出现两个执行者。只有仍持有
        当前 lease_id 的执行者能覆盖状态，旧执行者的迟到写入会被拒绝，
        避免把新run 的进度回滚成旧run。
        """
        statement = TaskRow.__table__.update().where(TaskRow.id == task_id)
        if expected_lease_id is not None:
            # 原子条件更新：SQLite 的 json_extract 在 UPDATE 内比较当前 lease_id，
            # 避免「先 SELECT 后 UPDATE」在并发接管时产生丢失更新。
            statement = statement.where(
                func.json_extract(TaskRow.execution_state, "$.lease_id") == expected_lease_id
            )
        with self.engine.begin() as conn:
            result = conn.execute(
                statement.values(execution_state=state_json, updated_at=_utcnow())
            )
            return int(result.rowcount or 0) > 0

    def delete_task_cascade(self, task_id: str) -> dict[str, int]:
        """级联删除任务的所有关联数据（不含任务行本身）

        删除顺序与原 api_tasks.py 路由保持一致：links → items → events → orders → deps → evaluations。
        任务行本身由调用方通过 update_task_status("deleted") 单独处理，
        以便单任务删除接口能在级联完成后仍返回计数统计。

        返回各表删除行数，供单任务删除接口回填 cascade 响应字段；
        批量删除接口可忽略返回值。
        """
        return {
            "links": self.delete_task_links_by_task(task_id),
            "items": self.delete_items_by_task(task_id),
            "events": self.delete_events_by_task(task_id),
            "orders": self.delete_orders_by_task(task_id),
            "deps": self.delete_deps_by_task(task_id),
            "evaluations": self.delete_evaluations_by_task(task_id),
        }
