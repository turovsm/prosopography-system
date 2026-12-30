from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, select

from app.core.config import EntityResolutionSettings, QuotaSettings, get_settings
from app.core.container import AppContainer
from app.infrastructure.db.models import AuditLogModel
from app.main import create_app
from tests.integration.helpers import cleanup_users_and_workspaces, login_auth_headers


@dataclass(frozen=True, slots=True)
class ERApi:
    client: AsyncClient
    container: AppContainer
    workspace_id: UUID
    owner_id: UUID
    outsider_headers: dict[str, str]

    async def create(self, path: str, **fields: object) -> str:
        response = await self.client.post(path, json=fields)
        assert response.status_code == 201, response.text
        return str(response.json()["id"])

    async def upload(self, text: str = "Иванов служил в училище.") -> str:
        response = await self.client.post(
            "documents",
            files={"file": ("source.txt", text.encode(), "text/plain")},
            data={"title": "Справка"},
        )
        assert response.status_code == 201, response.text
        return str(response.json()["id"])

    async def assert_audits(self, *actions: str) -> None:
        async with self.container.db_manager.sessionmaker() as session:
            rows = (
                await session.scalars(
                    select(AuditLogModel)
                    .where(
                        AuditLogModel.workspace_id == self.workspace_id,
                        AuditLogModel.action.like("er.%"),
                    )
                    .order_by(AuditLogModel.created_at, AuditLogModel.id)
                )
            ).all()
        assert [row.action for row in rows] == list(actions)
        assert all(row.actor_user_id == self.owner_id for row in rows)


@pytest_asyncio.fixture(name="api")
async def _er_api() -> AsyncIterator[ERApi]:
    settings = get_settings()
    settings = settings.model_copy(
        update={
            "er": EntityResolutionSettings(),
            "quota": QuotaSettings(),
            "cpp": settings.cpp.model_copy(update={"max_er_batch_size": 100}),
        }
    )
    container = AppContainer(settings)
    await container.startup()
    users: list[UUID] = []
    workspaces: list[UUID] = []
    try:
        app = create_app(settings=settings, container=container)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            suffix = uuid4().hex[:12]
            headers = []
            for name in ("owner", "outsider"):
                email = f"er-{name}-{suffix}@example.com"
                registration = await client.post(
                    "/api/v1/auth/register",
                    json={
                        "email": email,
                        "password": "SecurePassword!1825",
                        "full_name": name,
                    },
                )
                assert registration.status_code == 201
                users.append(UUID(registration.json()["id"]))
                headers.append(await login_auth_headers(client, user_email=email))
            client.headers.update(headers[0])
            workspace = await client.post(
                "/api/v1/workspaces", json={"slug": f"er-{suffix}", "name": "Архив"}
            )
            assert workspace.status_code == 201, workspace.text
            workspaces.append(UUID(workspace.json()["id"]))
            client.base_url = f"http://test/api/v1/workspaces/{workspaces[0]}/"
            yield ERApi(client, container, workspaces[0], users[0], headers[1])
    finally:
        try:
            sessions = container.db_manager.sessionmaker
            # Audit foreign keys are set to NULL on workspace/user deletion.
            async with sessions() as session:
                await session.execute(
                    delete(AuditLogModel).where(
                        AuditLogModel.workspace_id.in_(workspaces)
                        | AuditLogModel.actor_user_id.in_(users)
                    )
                )
                await session.commit()
            await cleanup_users_and_workspaces(sessions, user_ids=users)
        finally:
            await container.shutdown()


def _ok(response: Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    result = response.json()
    assert isinstance(result, dict)
    return result


def _error(response: Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


async def _seed(api: ERApi) -> list[str]:
    institution = await api.create("institutions", name="Училище")
    document = await api.upload()
    people = []
    for _ in range(2):
        person = await api.create(
            "persons",
            surname="Иванов",
            given_name="Иван",
            patronymic="Иванович",
            birth_year_min=1800,
            birth_year_max=1800,
            death_year_min=1860,
            death_year_max=1861,
        )
        people.append(person)
        await api.create(
            "affiliations",
            person_id=person,
            institution_id=institution,
            document_id=document,
            role_title="учитель",
        )
    for _ in range(2):
        people.append(
            await api.create("persons", surname="Петров", given_name="П.", patronymic="Петрович")
        )
    return people


async def _pending(api: ERApi) -> dict[str, Any]:
    await _seed(api)
    _ok(await api.client.post("er/run", json={"apply_auto_merges": False}))
    page = _ok(await api.client.get("er/candidates?decision=hitl_review&status=pending"))
    assert page["total"] == 1
    candidate = page["items"][0]
    assert isinstance(candidate, dict)
    return candidate


async def test_er_run_validation_and_configuration(api: ERApi) -> None:
    client = api.client
    for field, value in (
        ("auto_merge_threshold", -0.01),
        ("hitl_threshold", 1.01),
        ("min_surname_jw", 2),
        ("chrono_window_years", -1),
        ("chrono_window_years", 32768),
        ("chrono_window_years", 1.5),
        ("chrono_window_years", 5.0),
        ("chrono_window_years", True),
        ("chrono_window_years", "5"),
        ("weight_name", 0),
        ("weight_date", -1),
        ("weight_context", -1),
        ("weight_date", False),
        ("min_surname_jw", True),
        ("weight_name", "1"),
        ("apply_auto_merges", 1),
        ("apply_auto_merges", "false"),
        ("apply_auto_merges", None),
        ("unknown", 1),
        ("actor_user_id", str(api.owner_id)),
        ("workspace_id", str(api.workspace_id)),
    ):
        response = await client.post("er/run", json={field: value})
        assert response.status_code == 422, (field, value, response.text)
        assert response.json()["detail"][0]["loc"] == ["body", field]
    for invalid in (
        {"hitl_threshold": 0.95},
        {"weight_name": 1e-12},
        {"hitl_threshold": 0.8, "auto_merge_threshold": 0.7},
    ):
        _error(await client.post("er/run", json=invalid), 422, "invalid_er_config")
    for raw_body in (
        '{"weight_date":1e999}',
        '{"weight_date":NaN}',
        '{"weight_date":Infinity}',
        '{"weight_date":-Infinity}',
        '{"weight_date":[1e999]}',
        '{"unknown":{"nested":NaN}}',
    ):
        response = await client.post(
            "er/run",
            content=raw_body,
            headers={"Content-Type": "application/json"},
        )
        _error(response, 422, "invalid_er_config")
    for valid in (
        {},
        {"weight_date": None, "auto_merge_threshold": 1},
        {
            "auto_merge_threshold": 1,
            "hitl_threshold": 0,
            "chrono_window_years": 32767,
            "weight_name": 2,
            "weight_date": 0,
            "weight_context": 0,
            "min_surname_jw": 1,
        },
    ):
        assert _ok(await client.post("er/run", json=valid))["persons_evaluated"] == 0
    for path in ("er/candidates", "merges"):
        for query in ("limit=0", "limit=201", "offset=-1"):
            assert (await client.get(f"{path}?{query}")).status_code == 422
    for query in ("status=bad", "decision=bad"):
        assert (await client.get(f"er/candidates?{query}")).status_code == 422


@pytest.mark.parametrize("empty_body", [False, True])
async def test_er_run_candidates_and_auto_merge(api: ERApi, empty_body: bool) -> None:
    client = api.client
    people = await _seed(api)
    summary = _ok(await client.post("er/run", json={"apply_auto_merges": False}))
    assert summary == {
        "persons_evaluated": 4,
        "candidates_upserted": 2,
        "auto_merged_count": 0,
        "hitl_pending_count": 1,
        "skipped_auto_merges": 0,
        "merge_event_ids": [],
    }
    assert _ok(await client.get("merges"))["total"] == 0
    page = _ok(await client.get("er/candidates"))
    assert (page["total"], page["limit"], page["offset"]) == (2, 50, 0)
    assert _ok(await client.get("er/candidates?status=pending")) == page
    for offset in range(3):
        part = _ok(await client.get(f"er/candidates?limit=1&offset={offset}"))
        assert part == {
            "total": 2,
            "limit": 1,
            "offset": offset,
            "items": page["items"][offset : offset + 1],
        }
    auto = _ok(await client.get("er/candidates?decision=auto_merge"))
    assert auto["total"] == 1
    item = auto["items"][0]
    assert item["status"] == "pending" and item["context_score"] == 1
    assert {item["left_person_id"], item["right_person_id"]} == set(people[:2])
    path = f"er/candidates/{item['id']}"
    assert _ok(await client.get(path)) == item
    for side in ("left", "right"):
        person = item[f"{side}_person"]
        assert person["id"] == item[f"{side}_person_id"]
        assert person["workspace_id"] == str(api.workspace_id)
        assert person["surname_normalized"] == "иванов" and person["birth_year_min"] == 1800
        assert not person["is_merged"]
    run = (
        await client.post("er/run")
        if empty_body
        else await client.post("er/run", json={"apply_auto_merges": True})
    )
    applied = _ok(run)
    assert applied["auto_merged_count"] == applied["hitl_pending_count"] == 1
    event_page = _ok(await client.get("merges"))
    assert event_page["total"] == 1
    event = event_page["items"][0]
    assert applied["merge_event_ids"] == [event["id"]]
    assert event["candidate_id"] == item["id"]
    updated = _ok(await client.get(path))
    assert updated["status"] == "auto_merged"
    assert {
        p["id"] for p in (updated["left_person"], updated["right_person"]) if p["is_merged"]
    } == {event["source_person_id"]}
    assert _ok(await client.get("er/candidates?status=pending&decision=auto_merge"))["total"] == 0
    await api.assert_audits("er.run", "er.run")


@pytest.mark.parametrize("mode", ["empty", "object", "explicit"])
async def test_er_candidate_approval(api: ERApi, mode: str) -> None:
    client = api.client
    candidate = await _pending(api)
    path = f"er/candidates/{candidate['id']}"
    approve = f"{path}/approve"
    invalid = await client.post(approve, json={"target_person_id": str(uuid4())})
    _error(invalid, 422, "er_invalid_merge_target")
    assert _ok(await client.get(path)) == candidate
    target = candidate["left_person_id"]
    source = candidate["right_person_id"]
    if mode == "explicit":
        source, target = target, source
        response = await client.post(approve, json={"target_person_id": target})
    elif mode == "object":
        response = await client.post(approve, json={})
    else:
        response = await client.post(approve)
    event = _ok(response)
    assert event["target_person_id"] == target and event["source_person_id"] == source
    assert event["candidate_id"] == candidate["id"]
    assert event["workspace_id"] == str(api.workspace_id)
    assert event["performed_by"] == str(api.owner_id)
    assert event["created_at"] and not event["is_reverted"] and event["reverted_at"] is None
    _error(await client.post(approve), 409, "er_candidate_reviewed")
    updated = _ok(await client.get(path))
    assert updated["status"] == "approved"
    assert updated["reviewed_by"] == str(api.owner_id) and updated["reviewed_at"]
    await api.assert_audits("er.run", "er.candidate_approved")


async def test_er_candidate_rejection(api: ERApi) -> None:
    client = api.client
    candidate = await _pending(api)
    path = f"er/candidates/{candidate['id']}"
    rejected = _ok(await client.post(f"{path}/reject"))
    assert rejected["status"] == "rejected"
    assert rejected["reviewed_by"] == str(api.owner_id) and rejected["reviewed_at"]
    detail = _ok(await client.get(path))
    assert rejected == {
        key: value for key, value in detail.items() if key not in ("left_person", "right_person")
    }
    _error(await client.post(f"{path}/reject"), 409, "er_candidate_reviewed")
    assert _ok(await client.get("merges"))["total"] == 0
    await api.assert_audits("er.run", "er.candidate_rejected")


async def test_er_manual_merge_history_and_revert(api: ERApi) -> None:
    client = api.client
    source, target, other_source, other_target = await _seed(api)
    document = await api.upload("Служил в училище")
    fact = await api.create(
        "factoids",
        person_id=source,
        document_id=document,
        factoid_type="career",
        summary="Служил в училище",
    )
    payload = {"source_person_id": source, "target_person_id": target}
    self_merge = await client.post("persons/merge", json={**payload, "target_person_id": source})
    _error(self_merge, 422, "er_self_merge")
    event = _ok(await client.post("persons/merge", json=payload))
    assert event["candidate_id"] is None and event["performed_by"] == str(api.owner_id)
    assert event["source_person_id"] == source and event["target_person_id"] == target
    assert event["created_at"] and event["reverted_at"] is None and not event["is_reverted"]
    assert [row["id"] for row in event["reassigned_refs"]["factoids"]] == [fact]
    moved = _ok(await client.get(f"factoids/{fact}"))
    assert moved["person_id"] == target and moved["original_person_id"] == source
    _error(await client.post("persons/merge", json=payload), 409, "person_is_merged")
    other = _ok(
        await client.post(
            "persons/merge",
            json={
                "source_person_id": other_source,
                "target_person_id": other_target,
            },
        )
    )
    history = _ok(await client.get("merges"))
    assert history["total"] == 2
    assert {row["id"] for row in history["items"]} == {event["id"], other["id"]}
    for offset in range(2):
        part = _ok(await client.get(f"merges?limit=1&offset={offset}"))
        assert part == {
            "total": 2,
            "limit": 1,
            "offset": offset,
            "items": [history["items"][offset]],
        }
    revert = f"merges/{event['id']}/revert"
    reverted = _ok(await client.post(revert))
    assert reverted["id"] == event["id"] and reverted["is_reverted"] and reverted["reverted_at"]
    _error(await client.post(revert), 409, "er_merge_already_reverted")
    for flag, expected in (("true", reverted), ("false", other)):
        page = _ok(await client.get(f"merges?is_reverted={flag}"))
        assert page["total"] == 1 and page["items"] == [expected]
    restored = _ok(await client.get(f"factoids/{fact}"))
    assert restored["person_id"] == restored["original_person_id"] == source
    assert not _ok(await client.get(f"persons/{source}"))["person"]["is_merged"]
    await api.assert_audits("er.persons_merged", "er.persons_merged", "er.merge_reverted")


async def test_er_workspace_authorization_and_isolation(api: ERApi) -> None:
    client = api.client
    candidate = await _pending(api)
    path = f"er/candidates/{candidate['id']}"
    auto = _ok(await client.get("er/candidates?decision=auto_merge"))["items"][0]
    event = _ok(await client.post(f"er/candidates/{auto['id']}/approve"))
    revert = f"merges/{event['id']}/revert"
    payload = {
        "source_person_id": candidate["left_person_id"],
        "target_person_id": candidate["right_person_id"],
    }
    for method, route in (
        ("POST", "er/run"),
        ("GET", "er/candidates"),
        ("GET", path),
        ("POST", f"{path}/approve"),
        ("POST", f"{path}/reject"),
        ("POST", "persons/merge"),
        ("GET", "merges"),
        ("POST", revert),
    ):
        body = payload if route == "persons/merge" else None
        denied = await client.request(method, route, headers=api.outsider_headers, json=body)
        _error(denied, 403, "workspace_access_denied")
        anonymous = client.build_request(method, route, json=body)
        del anonymous.headers["authorization"]
        _error(await client.send(anonymous), 401, "missing_token")
    assert _ok(await client.get(path)) == candidate
    assert _ok(await client.get("merges"))["items"] == [event]
    await api.assert_audits("er.run", "er.candidate_approved")
    _error(await client.get(f"er/candidates/{uuid4()}"), 404, "er_candidate_not_found")
    _error(await client.post(f"merges/{uuid4()}/revert"), 404, "er_merge_event_not_found")

    # The same owner can access both workspaces, but their resource IDs are scoped.
    other_id = await api.create(
        "http://test/api/v1/workspaces", slug=f"er-{uuid4().hex[:12]}", name="Другой архив"
    )
    other_url = f"http://test/api/v1/workspaces/{other_id}"
    _error(await client.get(f"{other_url}/{path}"), 404, "er_candidate_not_found")
    _error(await client.post(f"{other_url}/{revert}"), 404, "er_merge_event_not_found")
    _error(await client.post(f"{other_url}/persons/merge", json=payload), 404, "person_not_found")


async def test_merged_person_rejects_new_references(api: ERApi) -> None:
    client = api.client
    source = await api.create("persons", surname="Иванов")
    target = await api.create("persons", surname="Ивановъ")
    other = await api.create("persons", surname="Петров")
    document = await api.upload()
    institution = await api.create("institutions", name="Училище")
    _ok(
        await client.post(
            "persons/merge",
            json={
                "source_person_id": source,
                "target_person_id": target,
            },
        )
    )

    for path, fields in (
        ("factoids", {"document_id": document, "factoid_type": "career", "summary": "Учитель"}),
        ("affiliations", {"institution_id": institution, "document_id": document}),
    ):
        denied = await client.post(path, json={**fields, "person_id": source})
        _error(denied, 409, "person_is_merged")
        created = await client.post(path, json={**fields, "person_id": target})
        assert created.status_code == 201 and created.json()["person_id"] == target

    fact_id = await api.create(
        "factoids", document_id=document, factoid_type="career", summary="Служил", person_id=other
    )
    fact_path = f"factoids/{fact_id}"
    _error(await client.patch(fact_path, json={"person_id": source}), 409, "person_is_merged")
    assert _ok(await client.get(fact_path))["person_id"] == other
    assigned = _ok(await client.patch(fact_path, json={"person_id": target}))
    assert assigned["person_id"] == target and assigned["original_person_id"] == other
    edited = _ok(await client.patch(fact_path, json={"summary": "Преподавал"}))
    assert edited["person_id"] == target and edited["summary"] == "Преподавал"

    for first, second in (
        ("source_person_id", "target_person_id"),
        ("target_person_id", "source_person_id"),
    ):
        relation = {second: other, "relation_type": "colleague"}
        denied = await client.post("relations", json={**relation, first: source})
        _error(denied, 409, "person_is_merged")
        created = await client.post("relations", json={**relation, first: target})
        assert created.status_code == 201 and created.json()[first] == target
