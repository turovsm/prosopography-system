import asyncio
from typing import Any
from uuid import UUID

from celery import Celery
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import CelerySettings, RedisSettings
from app.domain.exceptions import ServiceUnavailableError
from app.domain.ports.messaging import QueueSnapshot
from app.infrastructure.messaging.celery_app import (
    EXTRACT_DOCUMENT_TASK_NAME,
    create_celery_app,
)


class CeleryTaskQueueAdapter:
    """Celery 5 + Redis adapter implementing TaskQueuePort with priority queues."""

    def __init__(
        self,
        *,
        celery_settings: CelerySettings,
        redis_settings: RedisSettings,
        celery_app: Celery | None = None,
    ) -> None:
        self._celery_settings = celery_settings
        self._redis_settings = redis_settings
        self._celery_app = celery_app
        self._broker_redis: Redis | None = None

    def init(self) -> None:
        if self._broker_redis is None:
            broker_url = self._redis_settings.build_url(db=self._celery_settings.broker_db)
            self._broker_redis = Redis.from_url(
                broker_url,
                socket_timeout=self._redis_settings.socket_timeout_seconds,
                socket_connect_timeout=self._redis_settings.socket_connect_timeout_seconds,
                decode_responses=True,
            )

    async def close(self) -> None:
        if self._broker_redis is not None:
            await self._broker_redis.aclose()
            self._broker_redis = None

    def _get_celery(self) -> Celery:
        if self._celery_app is None:
            self._celery_app = create_celery_app()
        return self._celery_app

    def _send_task_sync(
        self,
        *,
        workspace_id: UUID,
        document_id: UUID,
        actor_user_id: UUID,
        queue_name: str,
        reprocess: bool,
    ) -> str:
        result = self._get_celery().send_task(
            EXTRACT_DOCUMENT_TASK_NAME,
            kwargs={
                "workspace_id": str(workspace_id),
                "document_id": str(document_id),
                "actor_user_id": str(actor_user_id),
                "reprocess": reprocess,
            },
            queue=queue_name,
            retry=False,
        )
        return str(result.id)

    async def enqueue_document_extraction(
        self,
        *,
        workspace_id: UUID,
        document_id: UUID,
        actor_user_id: UUID,
        priority: bool,
        reprocess: bool = False,
    ) -> tuple[str, str]:
        queue_name = (
            self._celery_settings.priority_queue
            if priority
            else self._celery_settings.standard_queue
        )
        try:
            task_id = await asyncio.to_thread(
                self._send_task_sync,
                workspace_id=workspace_id,
                document_id=document_id,
                actor_user_id=actor_user_id,
                queue_name=queue_name,
                reprocess=reprocess,
            )
        except Exception as exc:
            raise ServiceUnavailableError(
                f"Failed to enqueue extraction task: {type(exc).__name__}",
                code="queue_unavailable",
            ) from exc
        return task_id, queue_name

    def _inspect_workers_sync(self) -> tuple[dict[str, int], dict[str, int]]:
        workers_by_queue: dict[str, int] = {}
        active_by_queue: dict[str, int] = {}
        inspector = self._get_celery().control.inspect(
            timeout=self._celery_settings.inspect_timeout_seconds
        )
        active_queues: dict[str, list[dict[str, Any]]] | None = inspector.active_queues()
        if isinstance(active_queues, dict):
            for queue_defs in active_queues.values():
                if not isinstance(queue_defs, list):
                    continue
                seen_for_worker: set[str] = set()
                for q_def in queue_defs:
                    q_name = q_def.get("name") if isinstance(q_def, dict) else None
                    if isinstance(q_name, str) and q_name not in seen_for_worker:
                        seen_for_worker.add(q_name)
                        workers_by_queue[q_name] = workers_by_queue.get(q_name, 0) + 1

        active_tasks: dict[str, list[dict[str, Any]]] | None = inspector.active()
        if isinstance(active_tasks, dict):
            for task_list in active_tasks.values():
                if not isinstance(task_list, list):
                    continue
                for task in task_list:
                    if not isinstance(task, dict):
                        continue
                    delivery = task.get("delivery_info")
                    q_name = delivery.get("routing_key") if isinstance(delivery, dict) else None
                    if isinstance(q_name, str):
                        active_by_queue[q_name] = active_by_queue.get(q_name, 0) + 1
        return workers_by_queue, active_by_queue

    async def get_queue_snapshots(self) -> list[QueueSnapshot]:
        if self._broker_redis is None:
            self.init()
        assert self._broker_redis is not None

        queue_names = (
            self._celery_settings.priority_queue,
            self._celery_settings.standard_queue,
        )
        pending_counts: dict[str, int] = {}
        try:
            for q_name in queue_names:
                length = await self._broker_redis.llen(q_name)
                pending_counts[q_name] = int(length)
        except (RedisError, OSError) as exc:
            raise ServiceUnavailableError(
                f"Failed to inspect Redis task queues: {type(exc).__name__}",
                code="queue_unavailable",
            ) from exc

        try:
            workers_by_queue, active_by_queue = await asyncio.to_thread(self._inspect_workers_sync)
        except Exception as exc:
            raise ServiceUnavailableError(
                f"Failed to inspect Celery workers: {type(exc).__name__}",
                code="queue_inspection_unavailable",
            ) from exc

        return [
            QueueSnapshot(
                queue_name=q_name,
                pending_count=pending_counts.get(q_name, 0),
                active_workers=workers_by_queue.get(q_name, 0),
                active_tasks=active_by_queue.get(q_name, 0),
            )
            for q_name in queue_names
        ]
