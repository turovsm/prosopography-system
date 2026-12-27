import asyncio
from datetime import datetime
from typing import Any
from uuid import UUID

from celery.exceptions import SoftTimeLimitExceeded

from app.application.use_cases.extraction import ExtractionClaimRef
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
    claim_ref: ExtractionClaimRef,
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
            claim_ref=claim_ref,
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


async def _reconcile_timeout_status(
    *,
    workspace_id: UUID,
    document_id: UUID,
    claim_token: datetime,
) -> None:
    from app.core.container import AppContainer

    container = AppContainer(get_settings())
    await container.startup()
    try:
        async with container.create_uow() as uow:
            await uow.documents.fail_claimed_extraction(
                workspace_id,
                document_id,
                claim_token=claim_token,
                error_message="Document extraction exceeded Celery soft time limit",
            )
            await uow.commit()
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
    ws_uuid = UUID(workspace_id)
    doc_uuid = UUID(document_id)
    claim_ref = ExtractionClaimRef()
    try:
        return asyncio.run(
            _run_document_extraction(
                workspace_id=ws_uuid,
                document_id=doc_uuid,
                reprocess=reprocess,
                claim_ref=claim_ref,
            )
        )
    except SoftTimeLimitExceeded:
        if claim_ref.token is not None:
            asyncio.run(
                _reconcile_timeout_status(
                    workspace_id=ws_uuid,
                    document_id=doc_uuid,
                    claim_token=claim_ref.token,
                )
            )
        raise
