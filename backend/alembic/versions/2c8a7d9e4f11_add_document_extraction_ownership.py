"""add_document_extraction_ownership

Revision ID: 2c8a7d9e4f11
Revises: 1b9f4e2a7c10
Create Date: 2026-12-27 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "2c8a7d9e4f11"
down_revision: str | Sequence[str] | None = "1b9f4e2a7c10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "affiliations",
        sa.Column("document_id", sa.UUID(), nullable=True),
    )
    op.create_foreign_key(
        "fk_affiliations_workspace_document",
        "affiliations",
        "documents",
        ["workspace_id", "document_id"],
        ["workspace_id", "id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_affiliations_workspace_document",
        "affiliations",
        ["workspace_id", "document_id"],
        unique=False,
    )

    op.create_table(
        "document_persons",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("person_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_document_persons_workspace_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_document_persons_workspace_person",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "workspace_id",
            "document_id",
            "person_id",
            name=op.f("pk_document_persons"),
        ),
    )
    op.create_index(
        "ix_document_persons_workspace_person",
        "document_persons",
        ["workspace_id", "person_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_document_persons_workspace_person", table_name="document_persons")
    op.drop_table("document_persons")

    op.drop_index("ix_affiliations_workspace_document", table_name="affiliations")
    op.drop_constraint("fk_affiliations_workspace_document", "affiliations", type_="foreignkey")
    op.drop_column("affiliations", "document_id")
