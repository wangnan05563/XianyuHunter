"""通知摘要条目数据访问（FR-24）

免打扰期间被抑制的 Event 先落到 notification_digest_items，再由
NotificationDigestService 按小时/天合并成一条摘要通知。这里只做持久化，
不判断免打扰、不拼文案，避免数据层掺业务策略。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import desc, func, select

from xianyu_hunter.infra.db_models import NotificationDigestItemRow, _utcnow


class NotificationDigestMixin:
    """Repository 的通知摘要条目方法"""

    def upsert_digest_item(
        self,
        *,
        user_id: str,
        event_key: str,
        bucket_key: str,
        event_type: str,
        severity: str,
        task_id: str,
        item_id: str,
        title: str,
        body: str,
        deep_link: str,
        payload_json: str,
        seen_at: datetime | None = None,
    ) -> None:
        """写入/累加一条摘要条目；同一 user+event+bucket 只占一行"""
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        user_id = user_id or "default"
        seen = seen_at or _utcnow()
        with self.engine.begin() as conn:
            stmt = sqlite_insert(NotificationDigestItemRow).values(
                user_id=user_id,
                event_key=event_key,
                bucket_key=bucket_key,
                event_type=event_type,
                severity=severity,
                task_id=task_id,
                item_id=item_id,
                title=title,
                body=body,
                deep_link=deep_link,
                payload_json=payload_json,
                count=1,
                status="pending",
                digest_key=None,
                first_seen_at=seen,
                last_seen_at=seen,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["user_id", "event_key", "bucket_key"],
                set_={
                    # 同一事件重复到达只涨计数；不把 included 拉回 pending
                    "count": NotificationDigestItemRow.count + 1,
                    "last_seen_at": stmt.excluded.last_seen_at,
                    "title": stmt.excluded.title,
                    "body": stmt.excluded.body,
                    "deep_link": stmt.excluded.deep_link,
                    "payload_json": stmt.excluded.payload_json,
                },
            )
            conn.execute(stmt)

    def list_digest_items(
        self,
        *,
        user_id: str,
        bucket_keys: list[str] | None = None,
        status: str = "pending",
        limit: int = 500,
    ) -> list[dict]:
        """读取摘要条目；按首次出现时间正序，保证摘要里的顺序稳定"""
        user_id = user_id or "default"
        with self.engine.connect() as conn:
            stmt = select(NotificationDigestItemRow).where(
                NotificationDigestItemRow.user_id == user_id,
                NotificationDigestItemRow.status == status,
            )
            if bucket_keys is not None:
                stmt = stmt.where(NotificationDigestItemRow.bucket_key.in_(bucket_keys))
            stmt = stmt.order_by(
                NotificationDigestItemRow.first_seen_at.asc(),
                NotificationDigestItemRow.id.asc(),
            ).limit(limit)
            rows = conn.execute(stmt).mappings().all()
        return [self._digest_row_to_dict(dict(row)) for row in rows]

    def list_pending_digest_buckets(self, *, user_id: str) -> list[dict]:
        """按 bucket 聚合待发摘要，供服务判断哪些窗口可以收口"""
        user_id = user_id or "default"
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(
                    NotificationDigestItemRow.bucket_key,
                    func.count(NotificationDigestItemRow.id).label("item_count"),
                    func.sum(NotificationDigestItemRow.count).label("event_count"),
                    func.min(NotificationDigestItemRow.first_seen_at).label("first_seen_at"),
                    func.max(NotificationDigestItemRow.last_seen_at).label("last_seen_at"),
                )
                .where(
                    NotificationDigestItemRow.user_id == user_id,
                    NotificationDigestItemRow.status == "pending",
                )
                .group_by(NotificationDigestItemRow.bucket_key)
                .order_by(NotificationDigestItemRow.bucket_key.asc())
            ).all()
        return [
            {
                "bucket_key": row.bucket_key,
                "item_count": int(row.item_count or 0),
                "event_count": int(row.event_count or 0),
                "first_seen_at": row.first_seen_at,
                "last_seen_at": row.last_seen_at,
            }
            for row in rows
        ]

    def mark_digest_items_included(
        self, *, user_id: str, item_ids: list[int], digest_key: str
    ) -> int:
        """把条目归入摘要；只更新 pending 行，重复收口不会重复计数"""
        if not item_ids:
            return 0
        user_id = user_id or "default"
        with self.engine.begin() as conn:
            result = conn.execute(
                NotificationDigestItemRow.__table__.update()
                .where(
                    NotificationDigestItemRow.user_id == user_id,
                    NotificationDigestItemRow.id.in_(item_ids),
                    NotificationDigestItemRow.status == "pending",
                )
                .values(status="included", digest_key=digest_key)
            )
            return int(result.rowcount or 0)

    def latest_digest_items(self, *, user_id: str, limit: int = 10) -> list[dict]:
        """最近已归入摘要的条目，供设置页展示“上一份摘要包含什么”"""
        user_id = user_id or "default"
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(NotificationDigestItemRow)
                .where(
                    NotificationDigestItemRow.user_id == user_id,
                    NotificationDigestItemRow.status == "included",
                )
                .order_by(desc(NotificationDigestItemRow.last_seen_at))
                .limit(limit)
            ).mappings().all()
        return [self._digest_row_to_dict(dict(row)) for row in rows]

    @staticmethod
    def _digest_row_to_dict(row: NotificationDigestItemRow | dict) -> dict:
        if isinstance(row, dict):
            values = row
        else:
            values = {column.name: getattr(row, column.name) for column in row.__table__.columns}
        return {
            "id": values.get("id"),
            "user_id": values.get("user_id"),
            "event_key": values.get("event_key"),
            "bucket_key": values.get("bucket_key"),
            "event_type": values.get("event_type"),
            "severity": values.get("severity"),
            "task_id": values.get("task_id"),
            "item_id": values.get("item_id"),
            "title": values.get("title"),
            "body": values.get("body"),
            "deep_link": values.get("deep_link"),
            "count": values.get("count"),
            "status": values.get("status"),
            "digest_key": values.get("digest_key"),
            "first_seen_at": values.get("first_seen_at"),
            "last_seen_at": values.get("last_seen_at"),
        }
