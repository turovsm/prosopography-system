from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class QueueSnapshot:
    queue_name: str
    pending_count: int
    active_workers: int
    active_tasks: int


class TaskQueuePort(Protocol):
    async def enqueue_document_extraction(
        self,
        *,
        workspace_id: UUID,
        document_id: UUID,
        actor_user_id: UUID,
        priority: bool,
        reprocess: bool = False,
    ) -> tuple[str, str]:
        """Enqueue extraction and return (task_id, queue_name)."""
        ...

    async def get_queue_snapshots(self) -> list[QueueSnapshot]: ...
