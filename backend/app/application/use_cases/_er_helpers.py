import hashlib
from collections.abc import Mapping, Sequence
from uuid import UUID, uuid4

from app.application.dto.er import RunEntityResolutionInput
from app.domain.entities.prosopography import ERCandidate
from app.domain.exceptions import ValidationError
from app.domain.ports.compute import (
    ERInputRecord,
    ERMatchResult,
    ERRunConfig,
    validate_er_run_config,
)
from app.domain.ports.repositories import ERPersonInput


def _hash_token(token: str) -> int:
    # noinspection PyTypeChecker
    digest = hashlib.blake2b(token.encode(), digest_size=8).digest()
    return int.from_bytes(digest, byteorder="big", signed=False)


def build_context_hashes(
    *, institution_ids: Sequence[UUID], document_ids: Sequence[UUID]
) -> tuple[int, ...]:
    hashes = {
        _hash_token(f"{prefix}:{ref}")
        for prefix, refs in (("inst", institution_ids), ("doc", document_ids))
        for ref in refs
    }
    return tuple(sorted(hashes))


def resolve_er_config(data: RunEntityResolutionInput, defaults: ERRunConfig) -> ERRunConfig:
    def effective[T](override: T | None, default: T) -> T:
        return default if override is None else override

    config = ERRunConfig(
        auto_merge_threshold=effective(data.auto_merge_threshold, defaults.auto_merge_threshold),
        hitl_threshold=effective(data.hitl_threshold, defaults.hitl_threshold),
        chrono_window_years=effective(data.chrono_window_years, defaults.chrono_window_years),
        weight_name=effective(data.weight_name, defaults.weight_name),
        weight_date=effective(data.weight_date, defaults.weight_date),
        weight_context=effective(data.weight_context, defaults.weight_context),
        min_surname_jw=effective(data.min_surname_jw, defaults.min_surname_jw),
    )
    validate_er_run_config(config)
    return config


def build_er_input_records(
    persons: Sequence[ERPersonInput],
) -> tuple[tuple[ERInputRecord, ...], dict[int, UUID]]:
    identities: dict[int, UUID] = {}
    records = []
    for p in persons:
        if type(p.core_id) is not int or not 0 <= p.core_id < 2**64 or p.core_id in identities:
            raise ValidationError("Invalid or duplicate ER identity", code="invalid_er_identity")
        identities[p.core_id] = p.person_id
        records.append(
            ERInputRecord(
                entity_id=p.core_id,
                surname=p.surname,
                given_name=p.given_name,
                patronymic=p.patronymic,
                surname_phonetic=p.surname_phonetic,
                birth_min=p.birth_min,
                birth_max=p.birth_max,
                death_min=p.death_min,
                death_max=p.death_max,
                is_new=True,
                context_hashes=build_context_hashes(
                    institution_ids=p.institution_ids, document_ids=p.document_ids
                ),
            )
        )
    return tuple(records), identities


def build_er_candidates(
    workspace_id: UUID, matches: Sequence[ERMatchResult], person_ids_by_core_id: Mapping[int, UUID]
) -> list[ERCandidate]:
    candidates = []
    seen: set[tuple[UUID, UUID]] = set()
    for match in sorted(matches, key=lambda m: (-m.total_score, m.left_id, m.right_id)):
        a = person_ids_by_core_id.get(match.left_id)
        b = person_ids_by_core_id.get(match.right_id)
        if not isinstance(a, UUID) or not isinstance(b, UUID) or a == b:
            raise ValidationError("Invalid ER match identity", code="invalid_er_match")
        left, right = (a, b) if a < b else (b, a)
        if (left, right) in seen:
            raise ValidationError("Duplicate ER result pair", code="er_duplicate_pair")
        seen.add((left, right))
        candidates.append(
            ERCandidate(
                id=uuid4(),
                workspace_id=workspace_id,
                left_person_id=left,
                right_person_id=right,
                total_score=match.total_score,
                name_score=match.name_score,
                date_score=match.date_score,
                context_score=match.context_score,
                decision=match.decision,
            )
        )
    return candidates
