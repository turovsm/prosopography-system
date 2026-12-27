import asyncio
import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from app.application.dto.extraction import (
    EnqueueExtractionOutput,
    ExtractionSummaryDTO,
    ImportTabularDocumentDTO,
    ImportTabularDocumentInput,
)
from app.domain.entities.corpus import Document, DocumentChunk
from app.domain.entities.identity import User
from app.domain.entities.prosopography import (
    Affiliation,
    Factoid,
    Institution,
    Person,
    PersonRelation,
    ProvenanceSpan,
)
from app.domain.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)
from app.domain.ports.compute import QuoteMatchResult, TextProcessorPort
from app.domain.ports.llm import (
    ChunkExtractionResult,
    ExtractedPerson,
    FactoidExtractorPort,
    LLMOverrideConfig,
)
from app.domain.ports.messaging import QueueSnapshot, TaskQueuePort
from app.domain.ports.parsers import DocumentParserPort
from app.domain.ports.unit_of_work import UnitOfWorkPort
from app.domain.services.chunking import ChunkingConfig, chunk_document_text
from app.domain.services.tabular_mapper import map_tabular_rows_to_extraction
from app.domain.value_objects.common import (
    ChunkingStrategy,
    DocumentStatus,
    TextSpan,
    UserRole,
    YearRange,
)

_MAX_DOCUMENT_TITLE_CHARS = 500
_MAX_ERROR_MESSAGE_CHARS = 2000
_MAX_SURNAME_CHARS = 200
_MAX_PHONETIC_CHARS = 64
_MAX_INSTITUTION_NAME_CHARS = 300
_MAX_TYPE_CHARS = 100
_MAX_LOCATION_CHARS = 255
_MAX_ROLE_TITLE_CHARS = 255
_DEFAULT_CLAIM_STALE_SECONDS = 1200


@dataclass(frozen=True, slots=True)
class _AnchoredChunkExtraction:
    chunk: DocumentChunk
    extraction: ChunkExtractionResult
    factoid_matches: tuple[QuoteMatchResult, ...]


@dataclass(slots=True)
class _PersistenceCounters:
    persons_created: int = 0
    institutions_linked: int = 0
    affiliations_created: int = 0
    factoids_created: int = 0
    provenance_spans_created: int = 0
    relations_created: int = 0


def _unanchored_match() -> QuoteMatchResult:
    return QuoteMatchResult(
        found=False,
        char_start=0,
        char_end=0,
        edit_distance=0,
        similarity=0.0,
    )


def _resolve_max_persons_per_workspace(
    user: User,
    *,
    free_max_persons: int,
    pro_max_persons: int,
) -> int:
    if user.role is UserRole.ADMIN:
        return 0
    override = user.quota_overrides.get("max_persons_per_workspace")
    if isinstance(override, int) and not isinstance(override, bool) and override >= 0:
        return override
    if user.role is UserRole.PRO:
        return pro_max_persons
    return free_max_persons


def _extract_workspace_llm_overrides(settings_dict: Mapping[str, Any]) -> LLMOverrideConfig | None:
    raw = settings_dict.get("llm")
    if not isinstance(raw, Mapping):
        return None
    provider = raw.get("provider_type")
    mode = raw.get("guided_decoding_mode")
    return LLMOverrideConfig(
        provider_type=provider if provider in ("openai_compatible", "ollama_native") else None,
        guided_decoding_mode=(
            mode
            if mode in ("json_schema", "vllm_guided_json", "ollama_format", "json_object")
            else None
        ),
        base_url=raw["base_url"] if isinstance(raw.get("base_url"), str) else None,
        api_key=raw["api_key"] if isinstance(raw.get("api_key"), str) else None,
        model=raw["model"] if isinstance(raw.get("model"), str) else None,
        temperature=(
            float(raw["temperature"])
            if isinstance(raw.get("temperature"), (int, float))
            and not isinstance(raw.get("temperature"), bool)
            else None
        ),
        max_tokens=(
            raw["max_tokens"]
            if isinstance(raw.get("max_tokens"), int)
            and not isinstance(raw.get("max_tokens"), bool)
            else None
        ),
        extra_headers=(
            {str(k): str(v) for k, v in raw["extra_headers"].items()}
            if isinstance(raw.get("extra_headers"), Mapping)
            else None
        ),
        extra_body=(
            dict(raw["extra_body"]) if isinstance(raw.get("extra_body"), Mapping) else None
        ),
    )


def _match_quotes_batched(
    text_processor: TextProcessorPort,
    chunk_text: str,
    quotes: list[str],
    *,
    max_quote_chars: int,
    max_quotes_per_batch: int,
) -> tuple[QuoteMatchResult, ...]:
    """Match quotes within max_quote_chars; leave over-budget quotes unanchored."""
    if not quotes:
        return ()

    results: list[QuoteMatchResult] = [_unanchored_match() for _ in quotes]
    eligible: list[tuple[int, str]] = [
        (idx, q) for idx, q in enumerate(quotes) if q and len(q) <= max_quote_chars
    ]
    for start in range(0, len(eligible), max_quotes_per_batch):
        batch_slice = eligible[start : start + max_quotes_per_batch]
        batch_quotes = [q for _, q in batch_slice]
        matched = text_processor.find_quotes_batch(chunk_text, batch_quotes)
        for (orig_idx, _), match_res in zip(batch_slice, matched, strict=False):
            results[orig_idx] = match_res
    return tuple(results)


def _merge_year_range(existing: YearRange, incoming: YearRange) -> tuple[YearRange, bool]:
    new_min = existing.min_year if existing.min_year is not None else incoming.min_year
    new_max = existing.max_year if existing.max_year is not None else incoming.max_year
    if new_min is not None and new_max is not None and new_min > new_max:
        return existing, False
    merged = YearRange(min_year=new_min, max_year=new_max)
    return merged, merged != existing


class _PersonRegistry:
    """In-document deduplication & lookup table keyed on (surname, given_name, patronymic)."""

    def __init__(
        self,
        *,
        workspace_id: UUID,
        text_processor: TextProcessorPort,
        max_persons: int,
        existing_count: int,
        seed_persons: Sequence[Person] = (),
    ) -> None:
        self._workspace_id = workspace_id
        self._text_processor = text_processor
        self._max_persons = max_persons
        self._existing_count = existing_count
        self._by_identity: dict[tuple[str, str, str], Person] = {}
        self._by_surname_given: dict[tuple[str, str], list[Person]] = {}
        self._by_surname: dict[str, list[Person]] = {}
        self.created_count = 0

        for person in seed_persons:
            self._index_person(person)

    def _norm(self, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            return ""
        return self._text_processor.normalize_historical_ru(stripped)[:_MAX_SURNAME_CHARS]

    def _index_person(self, person: Person) -> None:
        s_norm = person.surname_normalized or self._norm(person.surname)
        g_norm = self._norm(person.given_name)
        p_norm = self._norm(person.patronymic)
        identity_key = (s_norm, g_norm, p_norm)
        if identity_key in self._by_identity:
            return
        self._by_identity[identity_key] = person
        self._by_surname_given.setdefault((s_norm, g_norm), []).append(person)
        self._by_surname.setdefault(s_norm, []).append(person)

    def _replace_indexed(self, key: tuple[str, str, str], updated: Person) -> None:
        self._by_identity[key] = updated
        s_norm, g_norm, _ = key
        sg_list = self._by_surname_given.get((s_norm, g_norm), [])
        for idx, item in enumerate(sg_list):
            if item.id == updated.id:
                sg_list[idx] = updated
                break
        s_list = self._by_surname.get(s_norm, [])
        for idx, item in enumerate(s_list):
            if item.id == updated.id:
                s_list[idx] = updated
                break

    def lookup(
        self,
        surname: str | None,
        given_name: str = "",
        patronymic: str = "",
    ) -> Person | None:
        if not surname:
            return None
        s_norm = self._norm(surname)
        if not s_norm:
            return None
        g_norm = self._norm(given_name)
        p_norm = self._norm(patronymic)

        exact = self._by_identity.get((s_norm, g_norm, p_norm))
        if exact is not None:
            return exact

        # If patronymic is omitted, allow matching a unique (surname, given_name) entry.
        if g_norm and not p_norm:
            sg_candidates = self._by_surname_given.get((s_norm, g_norm), [])
            if len(sg_candidates) == 1:
                return sg_candidates[0]
            return None

        # If both given_name and patronymic are present, never match a different patronymic;
        # only fall back to an unambiguous patronymic-less record with the same given_name.
        if g_norm and p_norm:
            sg_candidates = self._by_surname_given.get((s_norm, g_norm), [])
            if len(sg_candidates) == 1 and not self._norm(sg_candidates[0].patronymic):
                return sg_candidates[0]
            return None

        # Unique-surname fallback is allowed ONLY when both given_name and patronymic are omitted.
        if not g_norm and not p_norm:
            s_candidates = self._by_surname.get(s_norm, [])
            if len(s_candidates) == 1:
                return s_candidates[0]

        return None

    async def get_or_create(
        self,
        uow: UnitOfWorkPort,
        extracted: ExtractedPerson,
    ) -> Person | None:
        s_norm = self._norm(extracted.surname)
        if not s_norm:
            return None
        g_norm = self._norm(extracted.given_name)
        p_norm = self._norm(extracted.patronymic)
        key = (s_norm, g_norm, p_norm)

        existing = self._by_identity.get(key)
        if existing is not None:
            changed = False
            merged_birth, birth_changed = _merge_year_range(
                existing.birth,
                YearRange(min_year=extracted.birth_year_min, max_year=extracted.birth_year_max),
            )
            if birth_changed:
                existing.birth = merged_birth
                changed = True

            merged_death, death_changed = _merge_year_range(
                existing.death,
                YearRange(min_year=extracted.death_year_min, max_year=extracted.death_year_max),
            )
            if death_changed:
                existing.death = merged_death
                changed = True

            if extracted.attributes:
                merged_attrs = dict(existing.attributes)
                for attr_key, attr_val in extracted.attributes.items():
                    if attr_val is None or (isinstance(attr_val, str) and not attr_val.strip()):
                        continue
                    current_val = merged_attrs.get(attr_key)
                    if current_val is None or (
                        isinstance(current_val, str) and not current_val.strip()
                    ):
                        merged_attrs[attr_key] = attr_val
                        changed = True
                if changed:
                    existing.attributes = merged_attrs

            if changed:
                updated = await uow.prosopography.update_person(existing)
                self._replace_indexed(key, updated)
                return updated
            return existing

        if (
            self._max_persons > 0
            and (self._existing_count + self.created_count) >= self._max_persons
        ):
            raise ForbiddenError(
                f"Workspace person quota exceeded ({self._max_persons})",
                code="person_quota_exceeded",
            )

        phonetic = self._text_processor.encode_phonetic_ru(extracted.surname.strip())[
            :_MAX_PHONETIC_CHARS
        ]
        person = await uow.prosopography.add_person(
            Person(
                id=uuid4(),
                workspace_id=self._workspace_id,
                surname=extracted.surname.strip()[:_MAX_SURNAME_CHARS],
                given_name=extracted.given_name.strip()[:_MAX_SURNAME_CHARS],
                patronymic=extracted.patronymic.strip()[:_MAX_SURNAME_CHARS],
                surname_normalized=s_norm,
                surname_phonetic=phonetic,
                birth=YearRange(
                    min_year=extracted.birth_year_min,
                    max_year=extracted.birth_year_max,
                ),
                death=YearRange(
                    min_year=extracted.death_year_min,
                    max_year=extracted.death_year_max,
                ),
                attributes=dict(extracted.attributes),
            )
        )
        self._index_person(person)
        self.created_count += 1
        return person


async def _persist_extraction_unit(
    *,
    uow: UnitOfWorkPort,
    workspace_id: UUID,
    document_id: UUID,
    chunk_id: UUID | None,
    base_char_offset: int,
    extraction: ChunkExtractionResult,
    factoid_matches: tuple[QuoteMatchResult, ...],
    text_processor: TextProcessorPort,
    person_registry: _PersonRegistry,
    institution_cache: dict[str, Institution],
    counters: _PersistenceCounters,
) -> None:
    async def _get_or_create_inst(
        name: str,
        inst_type: str = "other",
        location: str = "",
    ) -> Institution | None:
        cleaned = name.strip()[:_MAX_INSTITUTION_NAME_CHARS]
        if not cleaned:
            return None
        norm = text_processor.normalize_historical_ru(cleaned)[:_MAX_INSTITUTION_NAME_CHARS]
        if not norm:
            return None
        cached = institution_cache.get(norm)
        if cached is not None:
            return cached
        inst = await uow.prosopography.get_or_create_institution(
            Institution(
                id=uuid4(),
                workspace_id=workspace_id,
                name=cleaned,
                name_normalized=norm,
                institution_type=inst_type.strip()[:_MAX_TYPE_CHARS] or "other",
                location=location.strip()[:_MAX_LOCATION_CHARS],
            )
        )
        institution_cache[norm] = inst
        counters.institutions_linked += 1
        return inst

    # 1. Persons
    for p in extraction.persons:
        await person_registry.get_or_create(uow, p)

    # 2. Institutions
    for inst in extraction.institutions:
        await _get_or_create_inst(inst.name, inst.institution_type, inst.location)

    # 3. Affiliations
    for aff in extraction.affiliations:
        person = person_registry.lookup(
            aff.person_surname,
            aff.person_given_name,
            aff.person_patronymic,
        )
        if person is None:
            person = await person_registry.get_or_create(
                uow,
                ExtractedPerson(
                    surname=aff.person_surname,
                    given_name=aff.person_given_name,
                    patronymic=aff.person_patronymic,
                ),
            )
        institution = await _get_or_create_inst(aff.institution_name)
        if person is None or institution is None:
            continue
        await uow.prosopography.add_affiliation(
            Affiliation(
                id=uuid4(),
                workspace_id=workspace_id,
                person_id=person.id,
                institution_id=institution.id,
                role_title=aff.role_title.strip()[:_MAX_ROLE_TITLE_CHARS],
                period=YearRange(min_year=aff.start_year, max_year=aff.end_year),
                weight=1.0,
            )
        )
        counters.affiliations_created += 1

    # 4. Factoids + Provenance Spans
    spans_to_insert: list[ProvenanceSpan] = []
    for factoid_item, quote_match in zip(extraction.factoids, factoid_matches, strict=False):
        person = person_registry.lookup(
            factoid_item.person_surname,
            factoid_item.person_given_name,
            factoid_item.person_patronymic,
        )
        if person is None and factoid_item.person_surname:
            person = await person_registry.get_or_create(
                uow,
                ExtractedPerson(
                    surname=factoid_item.person_surname,
                    given_name=factoid_item.person_given_name,
                    patronymic=factoid_item.person_patronymic,
                ),
            )
        institution = (
            await _get_or_create_inst(factoid_item.institution_name)
            if factoid_item.institution_name
            else None
        )
        persisted_factoid = await uow.prosopography.add_factoid(
            Factoid(
                id=uuid4(),
                workspace_id=workspace_id,
                document_id=document_id,
                person_id=person.id if person is not None else None,
                original_person_id=person.id if person is not None else None,
                institution_id=institution.id if institution is not None else None,
                factoid_type=factoid_item.factoid_type.strip()[:_MAX_TYPE_CHARS] or "other",
                summary=factoid_item.summary.strip(),
                attributes=dict(factoid_item.attributes),
                period=YearRange(min_year=factoid_item.year_start, max_year=factoid_item.year_end),
                confidence=factoid_item.confidence,
            )
        )
        counters.factoids_created += 1

        if quote_match.found:
            abs_start = base_char_offset + quote_match.char_start
            abs_end = base_char_offset + quote_match.char_end
            if abs_end > abs_start:
                spans_to_insert.append(
                    ProvenanceSpan(
                        id=uuid4(),
                        workspace_id=workspace_id,
                        factoid_id=persisted_factoid.id,
                        document_id=document_id,
                        chunk_id=chunk_id,
                        quote_text=factoid_item.quote,
                        span=TextSpan(char_start=abs_start, char_end=abs_end),
                        edit_distance=max(0, quote_match.edit_distance),
                        similarity=max(0.0, min(1.0, quote_match.similarity)),
                    )
                )

    if spans_to_insert:
        await uow.prosopography.add_provenance_spans(spans_to_insert)
        counters.provenance_spans_created += len(spans_to_insert)

    # 5. Interpersonal Relations (each linked to a document-scoped social_tie factoid)
    for rel in extraction.relations:
        src = person_registry.lookup(
            rel.source_surname,
            rel.source_given_name,
            rel.source_patronymic,
        )
        if src is None:
            src = await person_registry.get_or_create(
                uow,
                ExtractedPerson(
                    surname=rel.source_surname,
                    given_name=rel.source_given_name,
                    patronymic=rel.source_patronymic,
                ),
            )
        tgt = person_registry.lookup(
            rel.target_surname,
            rel.target_given_name,
            rel.target_patronymic,
        )
        if tgt is None:
            tgt = await person_registry.get_or_create(
                uow,
                ExtractedPerson(
                    surname=rel.target_surname,
                    given_name=rel.target_given_name,
                    patronymic=rel.target_patronymic,
                ),
            )
        if src is None or tgt is None or src.id == tgt.id:
            continue

        rel_type = rel.relation_type.strip()[:_MAX_TYPE_CHARS] or "other"
        backing_factoid = await uow.prosopography.add_factoid(
            Factoid(
                id=uuid4(),
                workspace_id=workspace_id,
                document_id=document_id,
                person_id=src.id,
                original_person_id=src.id,
                factoid_type="social_tie",
                summary=f"{src.surname} — {tgt.surname} ({rel_type})",
                attributes={"relation_type": rel_type, "target_person_id": str(tgt.id)},
                confidence=1.0,
            )
        )
        counters.factoids_created += 1

        await uow.prosopography.add_relation(
            PersonRelation(
                id=uuid4(),
                workspace_id=workspace_id,
                source_person_id=src.id,
                target_person_id=tgt.id,
                relation_type=rel_type,
                weight=rel.weight if rel.weight > 0 else 1.0,
                factoid_id=backing_factoid.id,
            )
        )
        counters.relations_created += 1


class ProcessDocumentExtractionUseCase:
    """Runs LLM Guided Decoding + C++ Sellers provenance anchoring + quota-guarded persistence."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        llm_extractor: FactoidExtractorPort,
        text_processor: TextProcessorPort,
        *,
        free_max_persons: int,
        pro_max_persons: int,
        max_quote_chars: int,
        max_quotes_per_batch: int,
        claim_stale_seconds: int = _DEFAULT_CLAIM_STALE_SECONDS,
        extraction_timeout_seconds: float | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._llm_extractor = llm_extractor
        self._text_processor = text_processor
        self._free_max_persons = free_max_persons
        self._pro_max_persons = pro_max_persons
        self._max_quote_chars = max_quote_chars
        self._max_quotes_per_batch = max_quotes_per_batch
        self._claim_stale_seconds = claim_stale_seconds
        self._extraction_timeout_seconds = extraction_timeout_seconds

    async def _mark_claimed_failed(
        self,
        workspace_id: UUID,
        document_id: UUID,
        claim_token: datetime,
        error_message: str,
    ) -> None:
        async with self._uow_factory() as uow:
            await uow.documents.fail_claimed_extraction(
                workspace_id,
                document_id,
                claim_token=claim_token,
                error_message=error_message[:_MAX_ERROR_MESSAGE_CHARS],
            )
            await uow.commit()

    async def execute(
        self,
        *,
        workspace_id: UUID,
        document_id: UUID,
        reprocess: bool = False,
        overrides: LLMOverrideConfig | None = None,
    ) -> ExtractionSummaryDTO:
        # Phase 1: Atomically lock & claim the document in a short transaction.
        async with self._uow_factory() as uow:
            workspace = await uow.workspaces.get_by_id(workspace_id)
            if workspace is None:
                raise NotFoundError("Workspace not found", code="workspace_not_found")
            claimed = await uow.documents.claim_for_extraction(
                workspace_id,
                document_id,
                reprocess=reprocess,
                stale_after_seconds=self._claim_stale_seconds,
            )
            if claimed is None:
                return ExtractionSummaryDTO(
                    document_id=document_id,
                    status=DocumentStatus.COMPLETED,
                    persons_created=0,
                    institutions_linked=0,
                    affiliations_created=0,
                    factoids_created=0,
                    provenance_spans_created=0,
                    relations_created=0,
                    chunks_processed=0,
                )
            _document, claim_token = claimed
            chunks = await uow.documents.list_chunks(workspace_id, document_id)
            await uow.commit()

        # Phase 2: Perform slow LLM + Sellers matching outside any DB transaction.
        effective_overrides = overrides or _extract_workspace_llm_overrides(workspace.settings)
        anchored_chunks: list[_AnchoredChunkExtraction] = []
        try:
            async with asyncio.timeout(self._extraction_timeout_seconds):
                for chunk in chunks:
                    extracted = await self._llm_extractor.extract_chunk(
                        chunk.text,
                        schema_config=workspace.schema_config,
                        overrides=effective_overrides,
                    )
                    quotes = [f.quote for f in extracted.factoids]
                    matches = _match_quotes_batched(
                        self._text_processor,
                        chunk.text,
                        quotes,
                        max_quote_chars=self._max_quote_chars,
                        max_quotes_per_batch=self._max_quotes_per_batch,
                    )
                    anchored_chunks.append(
                        _AnchoredChunkExtraction(
                            chunk=chunk,
                            extraction=extracted,
                            factoid_matches=matches,
                        )
                    )
        except TimeoutError as exc:
            await self._mark_claimed_failed(
                workspace_id,
                document_id,
                claim_token,
                "Document extraction timed out",
            )
            raise ServiceUnavailableError(
                "Document extraction exceeded time limit",
                code="extraction_timeout",
            ) from exc
        except BaseException as exc:
            error_msg = (
                "Document extraction cancelled or interrupted by worker timeout"
                if isinstance(exc, asyncio.CancelledError)
                else str(exc)
            )
            await asyncio.shield(
                self._mark_claimed_failed(workspace_id, document_id, claim_token, error_msg)
            )
            raise

        # Phase 3: Re-verify claim, enforce owner-locked person quota, and persist atomically.
        counters = _PersistenceCounters()
        try:
            async with self._uow_factory() as uow:
                owner = await uow.users.get_by_id_for_update(workspace.owner_id)
                if owner is None:
                    raise NotFoundError("Workspace owner not found", code="user_not_found")

                still_owned = await uow.documents.verify_extraction_claim(
                    workspace_id,
                    document_id,
                    claim_token=claim_token,
                )
                if not still_owned:
                    raise ConflictError(
                        "Extraction claim was superseded by another worker",
                        code="extraction_claim_lost",
                    )

                prior_persons: list[Person] = []
                if reprocess:
                    prior_persons = await uow.prosopography.list_persons_for_document(
                        workspace_id,
                        document_id,
                    )
                    await uow.prosopography.delete_document_extractions(workspace_id, document_id)

                max_persons = _resolve_max_persons_per_workspace(
                    owner,
                    free_max_persons=self._free_max_persons,
                    pro_max_persons=self._pro_max_persons,
                )
                existing_persons = await uow.prosopography.count_active_persons(workspace_id)

                person_registry = _PersonRegistry(
                    workspace_id=workspace_id,
                    text_processor=self._text_processor,
                    max_persons=max_persons,
                    existing_count=existing_persons,
                    seed_persons=prior_persons,
                )
                institution_cache: dict[str, Institution] = {}

                for item in anchored_chunks:
                    await _persist_extraction_unit(
                        uow=uow,
                        workspace_id=workspace_id,
                        document_id=document_id,
                        chunk_id=item.chunk.id,
                        base_char_offset=item.chunk.span.char_start,
                        extraction=item.extraction,
                        factoid_matches=item.factoid_matches,
                        text_processor=self._text_processor,
                        person_registry=person_registry,
                        institution_cache=institution_cache,
                        counters=counters,
                    )

                counters.persons_created = person_registry.created_count
                await uow.documents.update_status(
                    workspace_id,
                    document_id,
                    status=DocumentStatus.COMPLETED,
                    error_message=None,
                )
                await uow.commit()
        except ConflictError as exc:
            if exc.code != "extraction_claim_lost":
                await self._mark_claimed_failed(workspace_id, document_id, claim_token, str(exc))
            raise
        except BaseException as exc:
            error_msg = (
                "Document extraction cancelled during persistence"
                if isinstance(exc, asyncio.CancelledError)
                else str(exc)
            )
            await asyncio.shield(
                self._mark_claimed_failed(workspace_id, document_id, claim_token, error_msg)
            )
            raise

        return ExtractionSummaryDTO(
            document_id=document_id,
            status=DocumentStatus.COMPLETED,
            persons_created=counters.persons_created,
            institutions_linked=counters.institutions_linked,
            affiliations_created=counters.affiliations_created,
            factoids_created=counters.factoids_created,
            provenance_spans_created=counters.provenance_spans_created,
            relations_created=counters.relations_created,
            chunks_processed=len(anchored_chunks),
        )


class ImportTabularDocumentUseCase:
    """Deterministically imports structured CSV/XLSX/JSON files without invoking an LLM."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        parser: DocumentParserPort,
        text_processor: TextProcessorPort,
        *,
        max_upload_bytes: int,
        chunking_config: ChunkingConfig,
        free_max_persons: int,
        pro_max_persons: int,
    ) -> None:
        self._uow_factory = uow_factory
        self._parser = parser
        self._text_processor = text_processor
        self._max_upload_bytes = max_upload_bytes
        self._chunking_config = chunking_config
        self._free_max_persons = free_max_persons
        self._pro_max_persons = pro_max_persons

    async def execute(self, data: ImportTabularDocumentInput) -> ImportTabularDocumentDTO:
        if not data.content:
            raise ValidationError("Uploaded file is empty", code="empty_document")
        if len(data.content) > self._max_upload_bytes:
            raise ValidationError(
                f"File exceeds maximum allowed upload size ({self._max_upload_bytes} bytes)",
                code="file_too_large",
            )

        parsed = self._parser.parse(
            data.content,
            mime_type=data.mime_type,
            filename=data.filename,
        )
        if parsed.tabular_rows is None or not parsed.tabular_rows:
            raise ValidationError(
                "Uploaded file does not contain structured tabular records "
                "(CSV, XLSX, or JSON array)",
                code="not_tabular_document",
            )

        raw_text = parsed.raw_text.replace("\r\n", "\n")
        if not raw_text.strip():
            raise ValidationError(
                "Document contains no extractable text",
                code="empty_document_text",
            )

        content_sha256 = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
        title = (data.title or Path(data.filename).stem or "Untitled Dataset").strip()
        if not title:
            title = "Untitled Dataset"
        if len(title) > _MAX_DOCUMENT_TITLE_CHARS:
            raise ValidationError(
                f"Document title must not exceed {_MAX_DOCUMENT_TITLE_CHARS} characters",
                code="title_too_long",
            )

        chunking_result = chunk_document_text(
            raw_text,
            strategy=ChunkingStrategy.PARAGRAPH,
            config=self._chunking_config,
        )

        document_id = uuid4()
        counters = _PersistenceCounters()

        async with self._uow_factory() as uow:
            workspace = await uow.workspaces.get_by_id(data.workspace_id)
            if workspace is None:
                raise NotFoundError("Workspace not found", code="workspace_not_found")

            owner = await uow.users.get_by_id_for_update(workspace.owner_id)
            if owner is None:
                raise NotFoundError("Workspace owner not found", code="user_not_found")

            if await uow.documents.get_by_sha256(data.workspace_id, content_sha256) is not None:
                raise ConflictError(
                    "A document with identical content already exists in this workspace",
                    code="duplicate_document",
                )

            document = await uow.documents.add(
                Document(
                    id=document_id,
                    workspace_id=data.workspace_id,
                    title=title,
                    source_citation=data.source_citation.strip(),
                    publication_year=data.publication_year,
                    mime_type=parsed.detected_mime_type,
                    content_sha256=content_sha256,
                    raw_text=raw_text,
                    char_count=len(raw_text),
                    status=DocumentStatus.COMPLETED,
                    created_by=data.actor_user_id,
                )
            )
            chunk_entities = [
                DocumentChunk(
                    id=uuid4(),
                    workspace_id=data.workspace_id,
                    document_id=document.id,
                    chunk_index=item.chunk_index,
                    span=item.span,
                    text=item.text,
                )
                for item in chunking_result.chunks
            ]
            await uow.documents.replace_chunks(data.workspace_id, document.id, chunk_entities)

            extraction = map_tabular_rows_to_extraction(
                parsed.tabular_rows,
                schema_config=workspace.schema_config,
            )

            # Exact deterministic quote offsets in raw_text (edit_distance=0, similarity=1.0).
            factoid_matches: list[QuoteMatchResult] = []
            search_cursor = 0
            for factoid in extraction.factoids:
                idx = raw_text.find(factoid.quote, search_cursor)
                if idx == -1:
                    idx = raw_text.find(factoid.quote)
                if idx >= 0:
                    factoid_matches.append(
                        QuoteMatchResult(
                            found=True,
                            char_start=idx,
                            char_end=idx + len(factoid.quote),
                            edit_distance=0,
                            similarity=1.0,
                        )
                    )
                    search_cursor = idx + len(factoid.quote)
                else:
                    factoid_matches.append(_unanchored_match())

            max_persons = _resolve_max_persons_per_workspace(
                owner,
                free_max_persons=self._free_max_persons,
                pro_max_persons=self._pro_max_persons,
            )
            existing_persons = await uow.prosopography.count_active_persons(data.workspace_id)
            person_registry = _PersonRegistry(
                workspace_id=data.workspace_id,
                text_processor=self._text_processor,
                max_persons=max_persons,
                existing_count=existing_persons,
            )
            institution_cache: dict[str, Institution] = {}

            await _persist_extraction_unit(
                uow=uow,
                workspace_id=data.workspace_id,
                document_id=document.id,
                chunk_id=None,
                base_char_offset=0,
                extraction=extraction,
                factoid_matches=tuple(factoid_matches),
                text_processor=self._text_processor,
                person_registry=person_registry,
                institution_cache=institution_cache,
                counters=counters,
            )
            counters.persons_created = person_registry.created_count
            await uow.commit()

        summary = ExtractionSummaryDTO(
            document_id=document.id,
            status=DocumentStatus.COMPLETED,
            persons_created=counters.persons_created,
            institutions_linked=counters.institutions_linked,
            affiliations_created=counters.affiliations_created,
            factoids_created=counters.factoids_created,
            provenance_spans_created=counters.provenance_spans_created,
            relations_created=counters.relations_created,
            chunks_processed=len(chunk_entities),
        )
        return ImportTabularDocumentDTO(
            document=document,
            extraction=summary,
            tabular_row_count=len(parsed.tabular_rows),
        )


class EnqueueDocumentExtractionUseCase:
    """Dispatches async extraction onto ai_priority (pro/admin) or ai_standard (free)."""

    def __init__(
        self,
        uow_factory: Callable[[], UnitOfWorkPort],
        task_queue: TaskQueuePort,
    ) -> None:
        self._uow_factory = uow_factory
        self._task_queue = task_queue

    async def execute(
        self,
        *,
        workspace_id: UUID,
        document_id: UUID,
        actor: User,
        reprocess: bool = False,
    ) -> EnqueueExtractionOutput:
        async with self._uow_factory() as uow:
            document = await uow.documents.get_by_id(workspace_id, document_id)
            if document is None:
                raise NotFoundError("Document not found", code="document_not_found")
            if document.status is DocumentStatus.COMPLETED and not reprocess:
                raise ConflictError(
                    "Document has already been extracted; pass reprocess=true to re-run",
                    code="document_already_completed",
                )
            if document.status is DocumentStatus.EXTRACTING and not reprocess:
                raise ConflictError(
                    "Document extraction is already in progress",
                    code="document_already_extracting",
                )
            chunks = await uow.documents.list_chunks(workspace_id, document_id)
            if not chunks:
                raise ValidationError(
                    "Document has no chunks available for extraction",
                    code="document_has_no_chunks",
                )
            await uow.documents.update_status(
                workspace_id,
                document_id,
                status=DocumentStatus.PENDING,
                error_message=None,
            )
            await uow.commit()

        priority = actor.role in {UserRole.PRO, UserRole.ADMIN}
        task_id, queue_name = await self._task_queue.enqueue_document_extraction(
            workspace_id=workspace_id,
            document_id=document_id,
            actor_user_id=actor.id,
            priority=priority,
            reprocess=reprocess,
        )
        return EnqueueExtractionOutput(
            document_id=document_id,
            task_id=task_id,
            queue_name=queue_name,
            status=DocumentStatus.PENDING,
        )


class GetQueueStatsAdminUseCase:
    def __init__(self, task_queue: TaskQueuePort) -> None:
        self._task_queue = task_queue

    async def execute(self) -> list[QueueSnapshot]:
        return await self._task_queue.get_queue_snapshots()
