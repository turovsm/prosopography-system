import asyncio
from typing import Any
from uuid import UUID

from app.core.config import get_settings
from app.infrastructure.messaging.celery_app import (
    EXTRACT_DOCUMENT_TASK_NAME,
    celery_app,
)


async def _run_document_extraction(
    *,
    workspace_id: UUID,
    document_id: UUID,
    reprocess: bool,
) -> dict[str, Any]:
    from app.core.container import AppContainer

    container = AppContainer(get_settings())
    await container.startup()
    try:
        use_case = container.build_process_document_extraction_use_case()
        summary = await use_case.execute(
            workspace_id=workspace_id,
            document_id=document_id,
            reprocess=reprocess,
        )
        return {
            "document_id": str(summary.document_id),
            "status": summary.status.value,
            "persons_created": summary.persons_created,
            "institutions_linked": summary.institutions_linked,
            "affiliations_created": summary.affiliations_created,
            "factoids_created": summary.factoids_created,
            "provenance_spans_created": summary.provenance_spans_created,
            "relations_created": summary.relations_created,
            "chunks_processed": summary.chunks_processed,
        }
    finally:
        await container.shutdown()


@celery_app.task(name=EXTRACT_DOCUMENT_TASK_NAME)  # type: ignore[untyped-decorator]
def extract_document_task(
    *,
    workspace_id: str,
    document_id: str,
    actor_user_id: str,
    reprocess: bool = False,
) -> dict[str, Any]:
    _ = actor_user_id
    return asyncio.run(
        _run_document_extraction(
            workspace_id=UUID(workspace_id),
            document_id=UUID(document_id),
            reprocess=reprocess,
        )
    )
