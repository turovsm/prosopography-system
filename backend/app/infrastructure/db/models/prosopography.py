import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.value_objects.common import ERCandidateStatus, ERDecision
from app.infrastructure.db.base import Base
from app.infrastructure.db.models.mixins import (
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    pg_enum,
)


class PersonModel(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "persons"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_persons_workspace_id_id"),
        ForeignKeyConstraint(
            ["workspace_id", "merged_into_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_persons_workspace_merged_into",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "birth_year_min IS NULL OR birth_year_max IS NULL OR birth_year_min <= birth_year_max",
            name="birth_year_order",
        ),
        CheckConstraint(
            "death_year_min IS NULL OR death_year_max IS NULL OR death_year_min <= death_year_max",
            name="death_year_order",
        ),
        CheckConstraint("merged_into_id IS NULL OR merged_into_id <> id", name="no_self_merge"),
        Index("ix_persons_workspace_phonetic", "workspace_id", "surname_phonetic"),
        Index("ix_persons_workspace_surname_norm", "workspace_id", "surname_normalized"),
        Index("ix_persons_workspace_given_norm", "workspace_id", "given_name_normalized"),
        Index("ix_persons_workspace_patronymic_norm", "workspace_id", "patronymic_normalized"),
        Index("ix_persons_workspace_active", "workspace_id", "is_merged"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    core_id: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=False),
        nullable=False,
        unique=True,
    )
    surname: Mapped[str] = mapped_column(String(200), nullable=False)
    given_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    patronymic: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    surname_normalized: Mapped[str] = mapped_column(String(200), nullable=False)
    given_name_normalized: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    patronymic_normalized: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    surname_phonetic: Mapped[str] = mapped_column(String(64), nullable=False)
    birth_year_min: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    birth_year_max: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    death_year_min: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    death_year_max: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    attributes_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )
    is_merged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class InstitutionModel(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "institutions"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_institutions_workspace_id_id"),
        UniqueConstraint(
            "workspace_id", "name_normalized", name="uq_institutions_workspace_name_norm"
        ),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    core_id: Mapped[int] = mapped_column(
        BigInteger,
        Identity(always=False),
        nullable=False,
        unique=True,
    )
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    name_normalized: Mapped[str] = mapped_column(String(300), nullable=False)
    institution_type: Mapped[str] = mapped_column(String(100), nullable=False, default="other")
    location: Mapped[str] = mapped_column(String(255), nullable=False, default="")


class AffiliationModel(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "affiliations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_affiliations_workspace_person",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "institution_id"],
            ["institutions.workspace_id", "institutions.id"],
            name="fk_affiliations_workspace_institution",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_affiliations_workspace_document",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "start_year IS NULL OR end_year IS NULL OR start_year <= end_year",
            name="year_order",
        ),
        CheckConstraint("weight > 0", name="weight_positive"),
        Index("ix_affiliations_workspace_person", "workspace_id", "person_id"),
        Index("ix_affiliations_workspace_institution", "workspace_id", "institution_id"),
        Index("ix_affiliations_workspace_document", "workspace_id", "document_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    institution_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    role_title: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    start_year: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    end_year: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    weight: Mapped[float] = mapped_column(Double, nullable=False, default=1.0)


class DocumentPersonModel(CreatedAtMixin, Base):
    __tablename__ = "document_persons"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_document_persons_workspace_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_document_persons_workspace_person",
            ondelete="CASCADE",
        ),
        Index("ix_document_persons_workspace_person", "workspace_id", "person_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)


class FactoidModel(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "factoids"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_factoids_workspace_id_id"),
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_factoids_workspace_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_factoids_workspace_person",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "original_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_factoids_workspace_original_person",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "institution_id"],
            ["institutions.workspace_id", "institutions.id"],
            name="fk_factoids_workspace_institution",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "year_start IS NULL OR year_end IS NULL OR year_start <= year_end",
            name="year_order",
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_unit_interval"),
        Index("ix_factoids_workspace_person", "workspace_id", "person_id"),
        Index("ix_factoids_workspace_type", "workspace_id", "factoid_type"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    person_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    original_person_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    institution_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    factoid_type: Mapped[str] = mapped_column(String(100), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    attributes_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )
    year_start: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    year_end: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    confidence: Mapped[float] = mapped_column(Double, nullable=False, default=1.0)


class ProvenanceSpanModel(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "provenance_spans"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "factoid_id"],
            ["factoids.workspace_id", "factoids.id"],
            name="fk_provenance_spans_workspace_factoid",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "document_id"],
            ["documents.workspace_id", "documents.id"],
            name="fk_provenance_spans_workspace_document",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "chunk_id"],
            ["document_chunks.workspace_id", "document_chunks.id"],
            name="fk_provenance_spans_workspace_chunk",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint("char_start >= 0 AND char_end > char_start", name="valid_span"),
        CheckConstraint("edit_distance >= 0", name="edit_distance_non_negative"),
        CheckConstraint("similarity >= 0 AND similarity <= 1", name="similarity_unit_interval"),
        Index("ix_provenance_spans_workspace_factoid", "workspace_id", "factoid_id"),
        Index("ix_provenance_spans_workspace_document", "workspace_id", "document_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    factoid_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    chunk_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    quote_text: Mapped[str] = mapped_column(Text, nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    edit_distance: Mapped[int] = mapped_column(Integer, nullable=False)
    similarity: Mapped[float] = mapped_column(Double, nullable=False)


class PersonRelationModel(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "person_relations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "source_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_person_relations_workspace_source",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_person_relations_workspace_target",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "factoid_id"],
            ["factoids.workspace_id", "factoids.id"],
            name="fk_person_relations_workspace_factoid",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint("source_person_id <> target_person_id", name="no_self_relation"),
        CheckConstraint("weight > 0", name="weight_positive"),
        Index("ix_person_relations_workspace_source", "workspace_id", "source_person_id"),
        Index("ix_person_relations_workspace_target", "workspace_id", "target_person_id"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target_person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    relation_type: Mapped[str] = mapped_column(String(100), nullable=False)
    weight: Mapped[float] = mapped_column(Double, nullable=False, default=1.0)
    factoid_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


class ERCandidateModel(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "er_candidates"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_er_candidates_workspace_id_id"),
        UniqueConstraint(
            "workspace_id",
            "left_person_id",
            "right_person_id",
            name="uq_er_candidates_workspace_pair",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "left_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_er_candidates_workspace_left_person",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "right_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_er_candidates_workspace_right_person",
            ondelete="CASCADE",
        ),
        CheckConstraint("left_person_id < right_person_id", name="canonical_pair_order"),
        CheckConstraint("total_score >= 0 AND total_score <= 1", name="total_score_unit_interval"),
        CheckConstraint("name_score >= 0 AND name_score <= 1", name="name_score_unit_interval"),
        CheckConstraint(
            "date_score IS NULL OR (date_score >= 0 AND date_score <= 1)",
            name="date_score_unit_interval",
        ),
        CheckConstraint(
            "context_score IS NULL OR (context_score >= 0 AND context_score <= 1)",
            name="context_score_unit_interval",
        ),
        Index("ix_er_candidates_workspace_status", "workspace_id", "status"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    left_person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    right_person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    total_score: Mapped[float] = mapped_column(Double, nullable=False)
    name_score: Mapped[float] = mapped_column(Double, nullable=False)
    date_score: Mapped[float | None] = mapped_column(Double, nullable=True)
    context_score: Mapped[float | None] = mapped_column(Double, nullable=True)
    decision: Mapped[ERDecision] = mapped_column(
        pg_enum(ERDecision, "er_decision_enum"),
        nullable=False,
    )
    status: Mapped[ERCandidateStatus] = mapped_column(
        pg_enum(ERCandidateStatus, "er_candidate_status_enum"),
        nullable=False,
        default=ERCandidateStatus.PENDING,
    )
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PersonMergeEventModel(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "person_merge_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "source_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_person_merge_events_workspace_source",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "target_person_id"],
            ["persons.workspace_id", "persons.id"],
            name="fk_person_merge_events_workspace_target",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "candidate_id"],
            ["er_candidates.workspace_id", "er_candidates.id"],
            name="fk_person_merge_events_workspace_candidate",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint("source_person_id <> target_person_id", name="no_self_merge_event"),
        Index("ix_person_merge_events_workspace_reverted", "workspace_id", "is_reverted"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target_person_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reassigned_refs_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )
    performed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_reverted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GraphSnapshotModel(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "graph_snapshots"
    __table_args__ = (
        CheckConstraint("node_count >= 0", name="node_count_non_negative"),
        CheckConstraint("edge_count >= 0", name="edge_count_non_negative"),
        CheckConstraint("num_communities >= 0", name="num_communities_non_negative"),
        Index("ix_graph_snapshots_workspace_created", "workspace_id", "created_at"),
    )

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
    )
    node_count: Mapped[int] = mapped_column(Integer, nullable=False)
    edge_count: Mapped[int] = mapped_column(Integer, nullable=False)
    num_communities: Mapped[int] = mapped_column(Integer, nullable=False)
    modularity: Mapped[float] = mapped_column(Double, nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
