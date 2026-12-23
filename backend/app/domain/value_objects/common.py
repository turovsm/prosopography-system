from dataclasses import dataclass
from enum import StrEnum

from app.domain.exceptions import ValidationError


class TenantRole(StrEnum):
    OWNER = "owner"
    EDITOR = "editor"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


class DocumentStatus(StrEnum):
    PENDING = "pending"
    CHUNKED = "chunked"
    EXTRACTING = "extracting"
    COMPLETED = "completed"
    FAILED = "failed"


class InstitutionType(StrEnum):
    MILITARY = "military"
    UNIVERSITY = "university"
    MINISTRY = "ministry"
    SOCIETY = "society"
    CHURCH = "church"
    OTHER = "other"


class FactoidType(StrEnum):
    BIRTH = "birth"
    DEATH = "death"
    EDUCATION = "education"
    CAREER = "career"
    MILITARY = "military"
    FAMILY = "family"
    SOCIAL_TIE = "social_tie"
    RESIDENCE = "residence"
    OTHER = "other"


class ERDecision(StrEnum):
    HITL_REVIEW = "hitl_review"
    AUTO_MERGE = "auto_merge"


class ERCandidateStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    AUTO_MERGED = "auto_merged"


@dataclass(frozen=True, slots=True)
class YearRange:
    min_year: int | None = None
    max_year: int | None = None

    def __post_init__(self) -> None:
        if (
            self.min_year is not None
            and self.max_year is not None
            and self.min_year > self.max_year
        ):
            raise ValidationError(
                f"min_year ({self.min_year}) cannot exceed max_year ({self.max_year})",
                code="invalid_year_range",
            )


@dataclass(frozen=True, slots=True)
class TextSpan:
    char_start: int
    char_end: int

    def __post_init__(self) -> None:
        if self.char_start < 0:
            raise ValidationError("char_start must be non-negative", code="invalid_text_span")
        if self.char_end <= self.char_start:
            raise ValidationError(
                "char_end must be strictly greater than char_start",
                code="invalid_text_span",
            )
