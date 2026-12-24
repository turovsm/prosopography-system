"""align_workspaces_and_roles

Revision ID: 1b9f4e2a7c10
Revises: 086afadb96a7
Create Date: 2026-12-23 23:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "1b9f4e2a7c10"
down_revision: str | Sequence[str] | None = "086afadb96a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DOC_STATUS = postgresql.ENUM(
    "pending",
    "chunked",
    "extracting",
    "completed",
    "failed",
    name="document_status_enum",
    create_type=False,
)
_ER_DECISION = postgresql.ENUM(
    "hitl_review",
    "auto_merge",
    name="er_decision_enum",
    create_type=False,
)
_ER_STATUS = postgresql.ENUM(
    "pending",
    "approved",
    "rejected",
    "auto_merged",
    name="er_candidate_status_enum",
    create_type=False,
)

_LEGACY_TABLES = (
    "provenance_spans",
    "person_relations",
    "factoids",
    "er_candidates",
    "document_chunks",
    "affiliations",
    "project_memberships",
    "persons",
    "institutions",
    "graph_snapshots",
    "documents",
    "projects",
)

_WORKSPACE_TABLES = (
    "provenance_spans",
    "person_relations",
    "person_merge_events",
    "factoids",
    "er_candidates",
    "document_chunks",
    "affiliations",
    "persons",
    "institutions",
    "graph_snapshots",
    "documents",
    "audit_logs",
    "workspaces",
    "schema_presets",
)


def _assert_tables_empty(table_names: Sequence[str]) -> None:
    if context.is_offline_mode():
        for table_name in table_names:
            op.execute(
                sa.text(
                    "DO $$ BEGIN "
                    f'IF EXISTS (SELECT 1 FROM "{table_name}" LIMIT 1) THEN '
                    f"RAISE EXCEPTION 'Refusing destructive schema transition: "
                    f'table "{table_name}" contains data.\'; '
                    "END IF; END $$;"
                )
            )
        return

    conn = op.get_bind()
    for table_name in table_names:
        has_rows = conn.execute(
            sa.text(f'SELECT EXISTS (SELECT 1 FROM "{table_name}" LIMIT 1)')
        ).scalar()
        if has_rows:
            raise RuntimeError(
                f"Refusing destructive schema transition: table '{table_name}' contains data. "
                "Export or migrate existing rows before running revision 1b9f4e2a7c10."
            )


def upgrade() -> None:
    # 1. Drop old project-scoped tables from initial draft revision (users stays intact).
    _assert_tables_empty(_LEGACY_TABLES)
    for table_name in _LEGACY_TABLES:
        op.drop_table(table_name)

    for enum_name in ("tenant_role_enum", "institution_type_enum", "factoid_type_enum"):
        postgresql.ENUM(name=enum_name).drop(op.get_bind(), checkfirst=True)

    # 2. Add platform role and per-user quota overrides to users.
    user_role_enum = postgresql.ENUM("free", "pro", "admin", name="user_role_enum")
    user_role_enum.create(op.get_bind(), checkfirst=True)
    op.add_column(
        "users",
        sa.Column(
            "role",
            postgresql.ENUM("free", "pro", "admin", name="user_role_enum", create_type=False),
            nullable=False,
            server_default="free",
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "quota_overrides_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    # 3. Create schema_presets, workspaces, and audit_logs.
    op.create_table(
        "schema_presets",
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "schema_definition_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("is_system", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_schema_presets_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schema_presets")),
    )
    op.create_index(op.f("ix_schema_presets_slug"), "schema_presets", ["slug"], unique=True)

    op.create_table(
        "workspaces",
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("preset_id", sa.UUID(), nullable=True),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "schema_config_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("settings_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_workspaces_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["preset_id"],
            ["schema_presets.id"],
            name=op.f("fk_workspaces_preset_id_schema_presets"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspaces")),
        sa.UniqueConstraint("owner_id", "slug", name="uq_workspaces_owner_slug"),
    )
    op.create_index("ix_workspaces_owner_id", "workspaces", ["owner_id"], unique=False)

    op.create_table(
        "audit_logs",
        sa.Column("actor_user_id", sa.UUID(), nullable=True),
        sa.Column("workspace_id", sa.UUID(), nullable=True),
        sa.Column("action", sa.String(length=120), nullable=False),
        sa.Column("target_type", sa.String(length=120), nullable=False),
        sa.Column("target_id", sa.UUID(), nullable=True),
        sa.Column("details_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_audit_logs_actor_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_audit_logs_workspace_id_workspaces"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_logs")),
    )
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"], unique=False)
    op.create_index(
        "ix_audit_logs_actor_created", "audit_logs", ["actor_user_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_audit_logs_workspace_created",
        "audit_logs",
        ["workspace_id", "created_at"],
        unique=False,
    )

    # 4. Create workspace-scoped corpus & prosopography tables.
    op.create_table(
        "documents",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("source_citation", sa.Text(), nullable=False),
        sa.Column("publication_year", sa.SmallInteger(), nullable=True),
        sa.Column("mime_type", sa.String(length=100), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False),
        sa.Column("status", _DOC_STATUS, nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("char_count >= 0", name=op.f("ck_documents_char_count_non_negative")),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_documents_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_documents_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("workspace_id", "content_sha256", name="uq_documents_workspace_sha256"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_documents_workspace_id_id"),
    )
    op.create_index(
        "ix_documents_workspace_status", "documents", ["workspace_id", "status"], unique=False
    )

    op.create_table(
        "graph_snapshots",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("node_count", sa.Integer(), nullable=False),
        sa.Column("edge_count", sa.Integer(), nullable=False),
        sa.Column("num_communities", sa.Integer(), nullable=False),
        sa.Column("modularity", sa.Double(), nullable=False),
        sa.Column("config_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("metrics_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "edge_count >= 0", name=op.f("ck_graph_snapshots_edge_count_non_negative")
        ),
        sa.CheckConstraint(
            "node_count >= 0", name=op.f("ck_graph_snapshots_node_count_non_negative")
        ),
        sa.CheckConstraint(
            "num_communities >= 0", name=op.f("ck_graph_snapshots_num_communities_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_graph_snapshots_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_graph_snapshots")),
    )
    op.create_index(
        "ix_graph_snapshots_workspace_created",
        "graph_snapshots",
        ["workspace_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "institutions",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("core_id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column("name_normalized", sa.String(length=300), nullable=False),
        sa.Column("institution_type", sa.String(length=100), nullable=False),
        sa.Column("location", sa.String(length=255), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_institutions_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_institutions")),
        sa.UniqueConstraint("core_id", name=op.f("uq_institutions_core_id")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_institutions_workspace_id_id"),
        sa.UniqueConstraint(
            "workspace_id", "name_normalized", name="uq_institutions_workspace_name_norm"
        ),
    )

    op.create_table(
        "persons",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("core_id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("surname", sa.String(length=200), nullable=False),
        sa.Column("given_name", sa.String(length=200), nullable=False),
        sa.Column("patronymic", sa.String(length=200), nullable=False),
        sa.Column("surname_normalized", sa.String(length=200), nullable=False),
        sa.Column("surname_phonetic", sa.String(length=64), nullable=False),
        sa.Column("birth_year_min", sa.SmallInteger(), nullable=True),
        sa.Column("birth_year_max", sa.SmallInteger(), nullable=True),
        sa.Column("death_year_min", sa.SmallInteger(), nullable=True),
        sa.Column("death_year_max", sa.SmallInteger(), nullable=True),
        sa.Column("attributes_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_merged", sa.Boolean(), nullable=False),
        sa.Column("merged_into_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "birth_year_min IS NULL OR birth_year_max IS NULL OR birth_year_min <= birth_year_max",
            name=op.f("ck_persons_birth_year_order"),
        ),
        sa.CheckConstraint(
            "death_year_min IS NULL OR death_year_max IS NULL OR death_year_min <= death_year_max",
            name=op.f("ck_persons_death_year_order"),
        ),
        sa.CheckConstraint(
            "merged_into_id IS NULL OR merged_into_id <> id", name=op.f("ck_persons_no_self_merge")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "merged_into_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_persons_workspace_merged_into",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_persons_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_persons")),
        sa.UniqueConstraint("core_id", name=op.f("uq_persons_core_id")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_persons_workspace_id_id"),
    )
    op.create_index(
        "ix_persons_workspace_active", "persons", ["workspace_id", "is_merged"], unique=False
    )
    op.create_index(
        "ix_persons_workspace_phonetic",
        "persons",
        ["workspace_id", "surname_phonetic"],
        unique=False,
    )
    op.create_index(
        "ix_persons_workspace_surname_norm",
        "persons",
        ["workspace_id", "surname_normalized"],
        unique=False,
    )

    op.create_table(
        "affiliations",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("person_id", sa.UUID(), nullable=False),
        sa.Column("institution_id", sa.UUID(), nullable=False),
        sa.Column("role_title", sa.String(length=255), nullable=False),
        sa.Column("start_year", sa.SmallInteger(), nullable=True),
        sa.Column("end_year", sa.SmallInteger(), nullable=True),
        sa.Column("weight", sa.Double(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "start_year IS NULL OR end_year IS NULL OR start_year <= end_year",
            name=op.f("ck_affiliations_year_order"),
        ),
        sa.CheckConstraint("weight > 0", name=op.f("ck_affiliations_weight_positive")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "institution_id"],
            ["institutions.workspace_id", "institutions.id"],
            name="fk_affiliations_workspace_institution",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_affiliations_workspace_person",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_affiliations")),
    )
    op.create_index(
        "ix_affiliations_workspace_institution",
        "affiliations",
        ["workspace_id", "institution_id"],
        unique=False,
    )
    op.create_index(
        "ix_affiliations_workspace_person",
        "affiliations",
        ["workspace_id", "person_id"],
        unique=False,
    )

    op.create_table(
        "document_chunks",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_start >= 0 AND char_end > char_start", name=op.f("ck_document_chunks_valid_span")
        ),
        sa.CheckConstraint(
            "chunk_index >= 0", name=op.f("ck_document_chunks_chunk_index_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_document_chunks_workspace_document",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_chunks")),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_doc_idx"),
        sa.UniqueConstraint("workspace_id", "id", name="uq_document_chunks_workspace_id_id"),
    )

    op.create_table(
        "er_candidates",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("left_person_id", sa.UUID(), nullable=False),
        sa.Column("right_person_id", sa.UUID(), nullable=False),
        sa.Column("total_score", sa.Double(), nullable=False),
        sa.Column("name_score", sa.Double(), nullable=False),
        sa.Column("date_score", sa.Double(), nullable=True),
        sa.Column("context_score", sa.Double(), nullable=True),
        sa.Column("decision", _ER_DECISION, nullable=False),
        sa.Column("status", _ER_STATUS, nullable=False),
        sa.Column("reviewed_by", sa.UUID(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "context_score IS NULL OR (context_score >= 0 AND context_score <= 1)",
            name=op.f("ck_er_candidates_context_score_unit_interval"),
        ),
        sa.CheckConstraint(
            "date_score IS NULL OR (date_score >= 0 AND date_score <= 1)",
            name=op.f("ck_er_candidates_date_score_unit_interval"),
        ),
        sa.CheckConstraint(
            "left_person_id < right_person_id", name=op.f("ck_er_candidates_canonical_pair_order")
        ),
        sa.CheckConstraint(
            "name_score >= 0 AND name_score <= 1",
            name=op.f("ck_er_candidates_name_score_unit_interval"),
        ),
        sa.CheckConstraint(
            "total_score >= 0 AND total_score <= 1",
            name=op.f("ck_er_candidates_total_score_unit_interval"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "left_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_er_candidates_workspace_left_person",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "right_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_er_candidates_workspace_right_person",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name=op.f("fk_er_candidates_reviewed_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_er_candidates")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_er_candidates_workspace_id_id"),
        sa.UniqueConstraint(
            "workspace_id",
            "left_person_id",
            "right_person_id",
            name="uq_er_candidates_workspace_pair",
        ),
    )
    op.create_index(
        "ix_er_candidates_workspace_status",
        "er_candidates",
        ["workspace_id", "status"],
        unique=False,
    )

    op.create_table(
        "factoids",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("person_id", sa.UUID(), nullable=True),
        sa.Column("original_person_id", sa.UUID(), nullable=True),
        sa.Column("institution_id", sa.UUID(), nullable=True),
        sa.Column("factoid_type", sa.String(length=100), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("attributes_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("year_start", sa.SmallInteger(), nullable=True),
        sa.Column("year_end", sa.SmallInteger(), nullable=True),
        sa.Column("confidence", sa.Double(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name=op.f("ck_factoids_confidence_unit_interval")
        ),
        sa.CheckConstraint(
            "year_start IS NULL OR year_end IS NULL OR year_start <= year_end",
            name=op.f("ck_factoids_year_order"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_factoids_workspace_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "institution_id"],
            ["institutions.workspace_id", "institutions.id"],
            name="fk_factoids_workspace_institution",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "original_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_factoids_workspace_original_person",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_factoids_workspace_person",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_factoids")),
        sa.UniqueConstraint("workspace_id", "id", name="uq_factoids_workspace_id_id"),
    )
    op.create_index(
        "ix_factoids_workspace_person", "factoids", ["workspace_id", "person_id"], unique=False
    )
    op.create_index(
        "ix_factoids_workspace_type", "factoids", ["workspace_id", "factoid_type"], unique=False
    )

    op.create_table(
        "person_merge_events",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("source_person_id", sa.UUID(), nullable=False),
        sa.Column("target_person_id", sa.UUID(), nullable=False),
        sa.Column("candidate_id", sa.UUID(), nullable=True),
        sa.Column("reassigned_refs_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("performed_by", sa.UUID(), nullable=True),
        sa.Column("is_reverted", sa.Boolean(), nullable=False),
        sa.Column("reverted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_person_id <> target_person_id",
            name=op.f("ck_person_merge_events_no_self_merge_event"),
        ),
        sa.ForeignKeyConstraint(
            ["performed_by"],
            ["users.id"],
            name=op.f("fk_person_merge_events_performed_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "candidate_id"],
            ["er_candidates.workspace_id", "er_candidates.id"],
            name="fk_person_merge_events_workspace_candidate",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "source_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_person_merge_events_workspace_source",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_person_merge_events_workspace_target",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_person_merge_events")),
    )
    op.create_index(
        "ix_person_merge_events_workspace_reverted",
        "person_merge_events",
        ["workspace_id", "is_reverted"],
        unique=False,
    )

    op.create_table(
        "person_relations",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("source_person_id", sa.UUID(), nullable=False),
        sa.Column("target_person_id", sa.UUID(), nullable=False),
        sa.Column("relation_type", sa.String(length=100), nullable=False),
        sa.Column("weight", sa.Double(), nullable=False),
        sa.Column("factoid_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_person_id <> target_person_id",
            name=op.f("ck_person_relations_no_self_relation"),
        ),
        sa.CheckConstraint("weight > 0", name=op.f("ck_person_relations_weight_positive")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "factoid_id"],
            ["factoids.workspace_id", "factoids.id"],
            name="fk_person_relations_workspace_factoid",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "source_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_person_relations_workspace_source",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "target_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_person_relations_workspace_target",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_person_relations")),
    )
    op.create_index(
        "ix_person_relations_workspace_source",
        "person_relations",
        ["workspace_id", "source_person_id"],
        unique=False,
    )
    op.create_index(
        "ix_person_relations_workspace_target",
        "person_relations",
        ["workspace_id", "target_person_id"],
        unique=False,
    )

    op.create_table(
        "provenance_spans",
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("factoid_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("chunk_id", sa.UUID(), nullable=True),
        sa.Column("quote_text", sa.Text(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("edit_distance", sa.Integer(), nullable=False),
        sa.Column("similarity", sa.Double(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_start >= 0 AND char_end > char_start", name=op.f("ck_provenance_spans_valid_span")
        ),
        sa.CheckConstraint(
            "edit_distance >= 0", name=op.f("ck_provenance_spans_edit_distance_non_negative")
        ),
        sa.CheckConstraint(
            "similarity >= 0 AND similarity <= 1",
            name=op.f("ck_provenance_spans_similarity_unit_interval"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "chunk_id"],
            ["document_chunks.workspace_id", "document_chunks.id"],
            name="fk_provenance_spans_workspace_chunk",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_provenance_spans_workspace_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "factoid_id"],
            ["factoids.workspace_id", "factoids.id"],
            name="fk_provenance_spans_workspace_factoid",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provenance_spans")),
    )
    op.create_index(
        "ix_provenance_spans_workspace_document",
        "provenance_spans",
        ["workspace_id", "document_id"],
        unique=False,
    )
    op.create_index(
        "ix_provenance_spans_workspace_factoid",
        "provenance_spans",
        ["workspace_id", "factoid_id"],
        unique=False,
    )


def downgrade() -> None:
    _assert_tables_empty(_WORKSPACE_TABLES)
    for table_name in _WORKSPACE_TABLES:
        op.drop_table(table_name)

    op.drop_column("users", "quota_overrides_json")
    op.drop_column("users", "role")
    postgresql.ENUM(name="user_role_enum").drop(op.get_bind(), checkfirst=True)

    # Restore the complete 086afadb96a7 predecessor schema.
    op.create_table(
        "projects",
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("settings_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects")),
    )
    op.create_index(op.f("ix_projects_slug"), "projects", ["slug"], unique=True)

    op.create_table(
        "documents",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("source_citation", sa.Text(), nullable=False),
        sa.Column("publication_year", sa.SmallInteger(), nullable=True),
        sa.Column("mime_type", sa.String(length=100), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False),
        sa.Column("status", _DOC_STATUS, nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("char_count >= 0", name=op.f("ck_documents_char_count_non_negative")),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_documents_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_documents_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_documents")),
        sa.UniqueConstraint("project_id", "content_sha256", name="uq_documents_project_sha256"),
        sa.UniqueConstraint("project_id", "id", name="uq_documents_project_id_id"),
    )
    op.create_index(
        "ix_documents_project_status", "documents", ["project_id", "status"], unique=False
    )

    op.create_table(
        "graph_snapshots",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("node_count", sa.Integer(), nullable=False),
        sa.Column("edge_count", sa.Integer(), nullable=False),
        sa.Column("num_communities", sa.Integer(), nullable=False),
        sa.Column("modularity", sa.Double(), nullable=False),
        sa.Column("config_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("metrics_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "edge_count >= 0", name=op.f("ck_graph_snapshots_edge_count_non_negative")
        ),
        sa.CheckConstraint(
            "node_count >= 0", name=op.f("ck_graph_snapshots_node_count_non_negative")
        ),
        sa.CheckConstraint(
            "num_communities >= 0", name=op.f("ck_graph_snapshots_num_communities_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_graph_snapshots_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_graph_snapshots")),
    )
    op.create_index(
        "ix_graph_snapshots_project_created",
        "graph_snapshots",
        ["project_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "institutions",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("core_id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=False),
        sa.Column("name_normalized", sa.String(length=300), nullable=False),
        sa.Column(
            "institution_type",
            sa.Enum(
                "military",
                "university",
                "ministry",
                "society",
                "church",
                "other",
                name="institution_type_enum",
            ),
            nullable=False,
        ),
        sa.Column("location", sa.String(length=255), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_institutions_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_institutions")),
        sa.UniqueConstraint("core_id", name=op.f("uq_institutions_core_id")),
        sa.UniqueConstraint("project_id", "id", name="uq_institutions_project_id_id"),
        sa.UniqueConstraint(
            "project_id", "name_normalized", name="uq_institutions_project_name_norm"
        ),
    )

    op.create_table(
        "persons",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("core_id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("surname", sa.String(length=200), nullable=False),
        sa.Column("given_name", sa.String(length=200), nullable=False),
        sa.Column("patronymic", sa.String(length=200), nullable=False),
        sa.Column("surname_normalized", sa.String(length=200), nullable=False),
        sa.Column("surname_phonetic", sa.String(length=64), nullable=False),
        sa.Column("birth_year_min", sa.SmallInteger(), nullable=True),
        sa.Column("birth_year_max", sa.SmallInteger(), nullable=True),
        sa.Column("death_year_min", sa.SmallInteger(), nullable=True),
        sa.Column("death_year_max", sa.SmallInteger(), nullable=True),
        sa.Column("is_merged", sa.Boolean(), nullable=False),
        sa.Column("merged_into_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "birth_year_min IS NULL OR birth_year_max IS NULL OR birth_year_min <= birth_year_max",
            name=op.f("ck_persons_birth_year_order"),
        ),
        sa.CheckConstraint(
            "death_year_min IS NULL OR death_year_max IS NULL OR death_year_min <= death_year_max",
            name=op.f("ck_persons_death_year_order"),
        ),
        sa.CheckConstraint(
            "merged_into_id IS NULL OR merged_into_id <> id", name=op.f("ck_persons_no_self_merge")
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "merged_into_id"],
            ["persons.project_id", "persons.id"],
            name="fk_persons_project_merged_into",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_persons_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_persons")),
        sa.UniqueConstraint("core_id", name=op.f("uq_persons_core_id")),
        sa.UniqueConstraint("project_id", "id", name="uq_persons_project_id_id"),
    )
    op.create_index(
        "ix_persons_project_active", "persons", ["project_id", "is_merged"], unique=False
    )
    op.create_index(
        "ix_persons_project_phonetic", "persons", ["project_id", "surname_phonetic"], unique=False
    )
    op.create_index(
        "ix_persons_project_surname_norm",
        "persons",
        ["project_id", "surname_normalized"],
        unique=False,
    )

    op.create_table(
        "project_memberships",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column(
            "role",
            sa.Enum("owner", "editor", "reviewer", "viewer", name="tenant_role_enum"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_project_memberships_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_project_memberships_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_memberships")),
        sa.UniqueConstraint("project_id", "user_id", name="uq_project_memberships_project_user"),
    )
    op.create_index(
        op.f("ix_project_memberships_project_id"),
        "project_memberships",
        ["project_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_project_memberships_user_id"), "project_memberships", ["user_id"], unique=False
    )

    op.create_table(
        "affiliations",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("person_id", sa.UUID(), nullable=False),
        sa.Column("institution_id", sa.UUID(), nullable=False),
        sa.Column("role_title", sa.String(length=255), nullable=False),
        sa.Column("start_year", sa.SmallInteger(), nullable=True),
        sa.Column("end_year", sa.SmallInteger(), nullable=True),
        sa.Column("weight", sa.Double(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "start_year IS NULL OR end_year IS NULL OR start_year <= end_year",
            name=op.f("ck_affiliations_year_order"),
        ),
        sa.CheckConstraint("weight > 0", name=op.f("ck_affiliations_weight_positive")),
        sa.ForeignKeyConstraint(
            ["project_id", "institution_id"],
            ["institutions.project_id", "institutions.id"],
            name="fk_affiliations_project_institution",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "person_id"],
            ["persons.project_id", "persons.id"],
            name="fk_affiliations_project_person",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_affiliations")),
    )
    op.create_index(
        "ix_affiliations_project_institution",
        "affiliations",
        ["project_id", "institution_id"],
        unique=False,
    )
    op.create_index(
        "ix_affiliations_project_person", "affiliations", ["project_id", "person_id"], unique=False
    )

    op.create_table(
        "document_chunks",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_start >= 0 AND char_end > char_start", name=op.f("ck_document_chunks_valid_span")
        ),
        sa.CheckConstraint(
            "chunk_index >= 0", name=op.f("ck_document_chunks_chunk_index_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "document_id"],
            ["documents.project_id", "documents.id"],
            name="fk_document_chunks_project_document",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_chunks")),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_document_chunks_doc_idx"),
        sa.UniqueConstraint("project_id", "id", name="uq_document_chunks_project_id_id"),
    )

    op.create_table(
        "er_candidates",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("left_person_id", sa.UUID(), nullable=False),
        sa.Column("right_person_id", sa.UUID(), nullable=False),
        sa.Column("total_score", sa.Double(), nullable=False),
        sa.Column("name_score", sa.Double(), nullable=False),
        sa.Column("date_score", sa.Double(), nullable=True),
        sa.Column("context_score", sa.Double(), nullable=True),
        sa.Column("decision", _ER_DECISION, nullable=False),
        sa.Column("status", _ER_STATUS, nullable=False),
        sa.Column("reviewed_by", sa.UUID(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "context_score IS NULL OR (context_score >= 0 AND context_score <= 1)",
            name=op.f("ck_er_candidates_context_score_unit_interval"),
        ),
        sa.CheckConstraint(
            "date_score IS NULL OR (date_score >= 0 AND date_score <= 1)",
            name=op.f("ck_er_candidates_date_score_unit_interval"),
        ),
        sa.CheckConstraint(
            "left_person_id < right_person_id", name=op.f("ck_er_candidates_canonical_pair_order")
        ),
        sa.CheckConstraint(
            "name_score >= 0 AND name_score <= 1",
            name=op.f("ck_er_candidates_name_score_unit_interval"),
        ),
        sa.CheckConstraint(
            "total_score >= 0 AND total_score <= 1",
            name=op.f("ck_er_candidates_total_score_unit_interval"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "left_person_id"],
            ["persons.project_id", "persons.id"],
            name="fk_er_candidates_project_left_person",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "right_person_id"],
            ["persons.project_id", "persons.id"],
            name="fk_er_candidates_project_right_person",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name=op.f("fk_er_candidates_reviewed_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_er_candidates")),
        sa.UniqueConstraint(
            "project_id", "left_person_id", "right_person_id", name="uq_er_candidates_project_pair"
        ),
    )
    op.create_index(
        "ix_er_candidates_project_status", "er_candidates", ["project_id", "status"], unique=False
    )

    op.create_table(
        "factoids",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("person_id", sa.UUID(), nullable=True),
        sa.Column("institution_id", sa.UUID(), nullable=True),
        sa.Column(
            "factoid_type",
            sa.Enum(
                "birth",
                "death",
                "education",
                "career",
                "military",
                "family",
                "social_tie",
                "residence",
                "other",
                name="factoid_type_enum",
            ),
            nullable=False,
        ),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("attributes_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("year_start", sa.SmallInteger(), nullable=True),
        sa.Column("year_end", sa.SmallInteger(), nullable=True),
        sa.Column("confidence", sa.Double(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name=op.f("ck_factoids_confidence_unit_interval")
        ),
        sa.CheckConstraint(
            "year_start IS NULL OR year_end IS NULL OR year_start <= year_end",
            name=op.f("ck_factoids_year_order"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "document_id"],
            ["documents.project_id", "documents.id"],
            name="fk_factoids_project_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "institution_id"],
            ["institutions.project_id", "institutions.id"],
            name="fk_factoids_project_institution",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "person_id"],
            ["persons.project_id", "persons.id"],
            name="fk_factoids_project_person",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_factoids")),
        sa.UniqueConstraint("project_id", "id", name="uq_factoids_project_id_id"),
    )
    op.create_index(
        "ix_factoids_project_person", "factoids", ["project_id", "person_id"], unique=False
    )
    op.create_index(
        "ix_factoids_project_type", "factoids", ["project_id", "factoid_type"], unique=False
    )

    op.create_table(
        "person_relations",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("source_person_id", sa.UUID(), nullable=False),
        sa.Column("target_person_id", sa.UUID(), nullable=False),
        sa.Column("relation_type", sa.String(length=100), nullable=False),
        sa.Column("weight", sa.Double(), nullable=False),
        sa.Column("factoid_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_person_id <> target_person_id",
            name=op.f("ck_person_relations_no_self_relation"),
        ),
        sa.CheckConstraint("weight > 0", name=op.f("ck_person_relations_weight_positive")),
        sa.ForeignKeyConstraint(
            ["project_id", "factoid_id"],
            ["factoids.project_id", "factoids.id"],
            name="fk_person_relations_project_factoid",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "source_person_id"],
            ["persons.project_id", "persons.id"],
            name="fk_person_relations_project_source",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "target_person_id"],
            ["persons.project_id", "persons.id"],
            name="fk_person_relations_project_target",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_person_relations")),
    )
    op.create_index(
        "ix_person_relations_project_source",
        "person_relations",
        ["project_id", "source_person_id"],
        unique=False,
    )
    op.create_index(
        "ix_person_relations_project_target",
        "person_relations",
        ["project_id", "target_person_id"],
        unique=False,
    )

    op.create_table(
        "provenance_spans",
        sa.Column("project_id", sa.UUID(), nullable=False),
        sa.Column("factoid_id", sa.UUID(), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("chunk_id", sa.UUID(), nullable=True),
        sa.Column("quote_text", sa.Text(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("edit_distance", sa.Integer(), nullable=False),
        sa.Column("similarity", sa.Double(), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_start >= 0 AND char_end > char_start", name=op.f("ck_provenance_spans_valid_span")
        ),
        sa.CheckConstraint(
            "edit_distance >= 0", name=op.f("ck_provenance_spans_edit_distance_non_negative")
        ),
        sa.CheckConstraint(
            "similarity >= 0 AND similarity <= 1",
            name=op.f("ck_provenance_spans_similarity_unit_interval"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "chunk_id"],
            ["document_chunks.project_id", "document_chunks.id"],
            name="fk_provenance_spans_project_chunk",
            ondelete="RESTRICT",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "document_id"],
            ["documents.project_id", "documents.id"],
            name="fk_provenance_spans_project_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "factoid_id"],
            ["factoids.project_id", "factoids.id"],
            name="fk_provenance_spans_project_factoid",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provenance_spans")),
    )
    op.create_index(
        "ix_provenance_spans_project_document",
        "provenance_spans",
        ["project_id", "document_id"],
        unique=False,
    )
    op.create_index(
        "ix_provenance_spans_project_factoid",
        "provenance_spans",
        ["project_id", "factoid_id"],
        unique=False,
    )
