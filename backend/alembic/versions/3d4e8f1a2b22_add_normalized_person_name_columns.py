"""add_normalized_person_name_columns

Revision ID: 3d4e8f1a2b22
Revises: 2c8a7d9e4f11
Create Date: 2026-12-29 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "3d4e8f1a2b22"
down_revision: str | Sequence[str] | None = "2c8a7d9e4f11"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MAX_NAME_CHARS = 200


def upgrade() -> None:
    op.add_column(
        "persons",
        sa.Column(
            "given_name_normalized",
            sa.String(length=_MAX_NAME_CHARS),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "persons",
        sa.Column(
            "patronymic_normalized",
            sa.String(length=_MAX_NAME_CHARS),
            nullable=False,
            server_default="",
        ),
    )

    if not context.is_offline_mode():
        import prosopo_core

        conn = op.get_bind()
        rows = conn.execute(
            sa.text(
                "SELECT id, given_name, patronymic FROM persons "
                "WHERE given_name <> '' OR patronymic <> ''"
            )
        ).fetchall()
        if rows:
            update_stmt = sa.text(
                "UPDATE persons "
                "SET given_name_normalized = :given_norm, "
                "    patronymic_normalized = :pat_norm "
                "WHERE id = :person_id"
            )
            params = [
                {
                    "person_id": row.id,
                    "given_norm": prosopo_core.normalize_historical_ru(row.given_name)[
                        :_MAX_NAME_CHARS
                    ],
                    "pat_norm": prosopo_core.normalize_historical_ru(row.patronymic)[
                        :_MAX_NAME_CHARS
                    ],
                }
                for row in rows
            ]
            conn.execute(update_stmt, params)
    else:
        op.execute(
            sa.text(
                "DO $$ BEGIN "
                "IF EXISTS (SELECT 1 FROM persons "
                "WHERE given_name <> '' OR patronymic <> '' LIMIT 1) THEN "
                "RAISE EXCEPTION 'Offline upgrade of revision 3d4e8f1a2b22 cannot backfill "
                "persons.given_name_normalized and patronymic_normalized; run an online "
                "migration or backfill existing rows before completing this revision.'; "
                "END IF; END $$;"
            )
        )

    op.alter_column("persons", "given_name_normalized", server_default=None)
    op.alter_column("persons", "patronymic_normalized", server_default=None)

    op.create_index(
        "ix_persons_workspace_given_norm",
        "persons",
        ["workspace_id", "given_name_normalized"],
        unique=False,
    )
    op.create_index(
        "ix_persons_workspace_patronymic_norm",
        "persons",
        ["workspace_id", "patronymic_normalized"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_persons_workspace_patronymic_norm", table_name="persons")
    op.drop_index("ix_persons_workspace_given_norm", table_name="persons")
    op.drop_column("persons", "patronymic_normalized")
    op.drop_column("persons", "given_name_normalized")
