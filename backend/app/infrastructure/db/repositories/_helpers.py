from collections.abc import Callable, Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

_PG_FOREIGN_KEY_VIOLATION = "23503"
_PG_UNIQUE_VIOLATION = "23505"


def _extract_pg_sqlstate(exc: IntegrityError) -> str | None:
    orig = getattr(exc.orig, "__cause__", exc.orig)
    sqlstate = getattr(orig, "sqlstate", None)
    return str(sqlstate) if sqlstate is not None else None


async def _paginate[ModelT, DomainT](
    session: AsyncSession,
    model_cls: type[ModelT],
    *,
    filters: Sequence[Any],
    order_by: Sequence[Any],
    limit: int,
    offset: int,
    mapper: Callable[[ModelT], DomainT],
) -> tuple[list[DomainT], int]:
    total = int(
        (await session.scalar(select(func.count()).select_from(model_cls).where(*filters))) or 0
    )
    stmt = select(model_cls).where(*filters).order_by(*order_by).limit(limit).offset(offset)
    rows = (await session.scalars(stmt)).all()
    return [mapper(row) for row in rows], total
