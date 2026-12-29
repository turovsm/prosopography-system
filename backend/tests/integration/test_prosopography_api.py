from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.container import AppContainer
from app.main import create_app
from tests.integration.helpers import cleanup_users_and_workspaces, login_auth_headers


@pytest_asyncio.fixture
async def live_container() -> AsyncIterator[AppContainer]:
    settings = get_settings()
    container = AppContainer(settings)
    await container.startup()
    try:
        yield container
    finally:
        await container.shutdown()


@pytest.mark.asyncio
async def test_prosopography_crud_provenance_quota_and_isolation(
    live_container: AppContainer,
) -> None:
    tight_settings = live_container.settings.model_copy(
        update={
            "quota": live_container.settings.quota.model_copy(
                update={"free_max_persons_per_workspace": 2}
            )
        }
    )
    live_container.settings = tight_settings
    app = create_app(settings=tight_settings, container=live_container)

    suffix = uuid4().hex[:8]
    owner_email = f"prosopo-owner-{suffix}@example.com"
    outsider_email = f"prosopo-outsider-{suffix}@example.com"
    created_user_ids: list[UUID] = []

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for email, name in ((owner_email, "Историк"), (outsider_email, "Чужой")):
                reg = await client.post(
                    "/api/v1/auth/register",
                    json={"email": email, "password": "SecurePassword!1825", "full_name": name},
                )
                assert reg.status_code == 201
                created_user_ids.append(UUID(reg.json()["id"]))

            owner_headers = await login_auth_headers(client, user_email=owner_email)
            outsider_headers = await login_auth_headers(client, user_email=outsider_email)

            ws_resp = await client.post(
                "/api/v1/workspaces",
                headers=owner_headers,
                json={
                    "slug": f"ws-prosopo-{suffix}",
                    "name": "Декабристы API",
                    "schema_config": {
                        "attributes": [
                            {"name": "estate", "type": "string", "enum": ["дворянство"]},
                            {"name": "serfs", "type": "integer"},
                        ]
                    },
                },
            )
            assert ws_resp.status_code == 201
            ws_id = ws_resp.json()["id"]

            raw_text = (
                "Волконский Сергей Григорьевич (1788–1865) — генерал-майор, "
                "член Южного общества, соратник Пестеля."
            )
            up_resp = await client.post(
                f"/api/v1/workspaces/{ws_id}/documents",
                headers=owner_headers,
                files={"file": ("source.txt", raw_text.encode(), "text/plain")},
                data={"title": "Архивная справка"},
            )
            assert up_resp.status_code == 201
            doc_id = up_resp.json()["id"]

            # 1. Create two persons (reaches FREE quota=2); third must fail with 403
            p1_resp = await client.post(
                f"/api/v1/workspaces/{ws_id}/persons",
                headers=owner_headers,
                json={
                    "surname": "Волконскій",
                    "given_name": "Сергей",
                    "patronymic": "Григорьевич",
                    "birth_year_min": 1788,
                    "birth_year_max": 1788,
                    "death_year_min": 1865,
                    "death_year_max": 1865,
                    "attributes": {"estate": "дворянство", "serfs": 1500},
                },
            )
            assert p1_resp.status_code == 201
            p1_body = p1_resp.json()
            p1_id = p1_body["id"]
            assert p1_body["surname_normalized"] == "волконский"
            assert p1_body["surname_phonetic"]

            p2_resp = await client.post(
                f"/api/v1/workspaces/{ws_id}/persons",
                headers=owner_headers,
                json={"surname": "Пестель", "given_name": "Павел", "birth_year_min": 1793},
            )
            assert p2_resp.status_code == 201
            p2_id = p2_resp.json()["id"]

            p3_blocked = await client.post(
                f"/api/v1/workspaces/{ws_id}/persons",
                headers=owner_headers,
                json={"surname": "Рылеев"},
            )
            assert p3_blocked.status_code == 403
            assert p3_blocked.json()["error"]["code"] == "person_quota_exceeded"

            # 2. Search (surname + pre-reform normalized given_name), filter, and PATCH person
            list_p = await client.get(
                f"/api/v1/workspaces/{ws_id}/persons",
                headers=owner_headers,
                params={"q": "волкон", "birth_year_from": 1780, "birth_year_to": 1790},
            )
            assert list_p.status_code == 200
            assert list_p.json()["total"] == 1
            assert list_p.json()["items"][0]["id"] == p1_id

            list_by_given = await client.get(
                f"/api/v1/workspaces/{ws_id}/persons",
                headers=owner_headers,
                params={"q": "Сергѣй"},
            )
            assert list_by_given.status_code == 200
            assert list_by_given.json()["total"] == 1
            assert list_by_given.json()["items"][0]["id"] == p1_id

            bad_patch = await client.patch(
                f"/api/v1/workspaces/{ws_id}/persons/{p1_id}",
                headers=owner_headers,
                json={"attributes": {"estate": "мещанство"}},
            )
            assert bad_patch.status_code == 422

            null_surname = await client.patch(
                f"/api/v1/workspaces/{ws_id}/persons/{p1_id}",
                headers=owner_headers,
                json={"surname": None},
            )
            assert null_surname.status_code == 422

            patch_p1 = await client.patch(
                f"/api/v1/workspaces/{ws_id}/persons/{p1_id}",
                headers=owner_headers,
                json={"surname": "Волконский", "death_year_max": None},
            )
            assert patch_p1.status_code == 200
            assert patch_p1.json()["death_year_max"] is None
            assert patch_p1.json()["death_year_min"] == 1865

            # 3. Institutions (post-lowercase length check, create, duplicate -> 409)
            bad_inst_type = await client.post(
                f"/api/v1/workspaces/{ws_id}/institutions",
                headers=owner_headers,
                json={"name": "Длинный тип", "institution_type": "İ" * 100},
            )
            assert bad_inst_type.status_code == 422
            assert bad_inst_type.json()["error"]["code"] == "institution_type_too_long"

            inst_resp = await client.post(
                f"/api/v1/workspaces/{ws_id}/institutions",
                headers=owner_headers,
                json={
                    "name": "Южное общество",
                    "institution_type": "society",
                    "location": "Тульчин",
                },
            )
            assert inst_resp.status_code == 201
            inst_id = inst_resp.json()["id"]

            dup_inst = await client.post(
                f"/api/v1/workspaces/{ws_id}/institutions",
                headers=owner_headers,
                json={"name": "южное общество"},
            )
            assert dup_inst.status_code == 409
            assert dup_inst.json()["error"]["code"] == "duplicate_institution"

            # 4. Affiliations
            aff_resp = await client.post(
                f"/api/v1/workspaces/{ws_id}/affiliations",
                headers=owner_headers,
                json={
                    "person_id": p1_id,
                    "institution_id": inst_id,
                    "document_id": doc_id,
                    "role_title": "член",
                    "start_year": 1820,
                    "end_year": 1825,
                },
            )
            assert aff_resp.status_code == 201
            aff_id = aff_resp.json()["id"]

            # 5. Factoid validation (foreign chunk_id -> 404, edit_distance overflow -> 422) + valid
            quote = "член Южного общества"
            q_start = raw_text.index(quote)

            bad_chunk_fact = await client.post(
                f"/api/v1/workspaces/{ws_id}/factoids",
                headers=owner_headers,
                json={
                    "document_id": doc_id,
                    "factoid_type": "career",
                    "summary": "Чужой чанк",
                    "provenance_spans": [
                        {
                            "quote_text": quote,
                            "char_start": q_start,
                            "char_end": q_start + len(quote),
                            "chunk_id": str(uuid4()),
                        }
                    ],
                },
            )
            assert bad_chunk_fact.status_code == 404
            assert bad_chunk_fact.json()["error"]["code"] == "chunk_not_found"

            bad_dist_fact = await client.post(
                f"/api/v1/workspaces/{ws_id}/factoids",
                headers=owner_headers,
                json={
                    "document_id": doc_id,
                    "factoid_type": "career",
                    "summary": "Переполнение edit_distance",
                    "provenance_spans": [
                        {
                            "quote_text": quote,
                            "char_start": q_start,
                            "char_end": q_start + len(quote),
                            "edit_distance": 2_147_483_648,
                        }
                    ],
                },
            )
            assert bad_dist_fact.status_code == 422

            fact_resp = await client.post(
                f"/api/v1/workspaces/{ws_id}/factoids",
                headers=owner_headers,
                json={
                    "document_id": doc_id,
                    "factoid_type": "career",
                    "summary": "Член Южного общества",
                    "person_id": p1_id,
                    "institution_id": inst_id,
                    "year_start": 1820,
                    "year_end": 1825,
                    "confidence": 0.95,
                    "provenance_spans": [
                        {
                            "quote_text": quote,
                            "char_start": q_start,
                            "char_end": q_start + len(quote),
                        }
                    ],
                },
            )
            assert fact_resp.status_code == 201
            fact_id = fact_resp.json()["id"]
            assert fact_resp.json()["original_person_id"] == p1_id
            assert len(fact_resp.json()["provenance_spans"]) == 1

            # 6. Relations (self-relation rejected, valid relation linked to factoid)
            self_rel = await client.post(
                f"/api/v1/workspaces/{ws_id}/relations",
                headers=owner_headers,
                json={
                    "source_person_id": p1_id,
                    "target_person_id": p1_id,
                    "relation_type": "colleague",
                },
            )
            assert self_rel.status_code == 422

            rel_resp = await client.post(
                f"/api/v1/workspaces/{ws_id}/relations",
                headers=owner_headers,
                json={
                    "source_person_id": p1_id,
                    "target_person_id": p2_id,
                    "relation_type": "co_member",
                    "factoid_id": fact_id,
                },
            )
            assert rel_resp.status_code == 201
            rel_id = rel_resp.json()["id"]

            # 7. Person & Institution dossiers (with totals) + Document Provenance payload
            dossier = await client.get(
                f"/api/v1/workspaces/{ws_id}/persons/{p1_id}",
                headers=owner_headers,
            )
            assert dossier.status_code == 200
            dossier_body = dossier.json()
            assert len(dossier_body["affiliations"]) == 1
            assert dossier_body["affiliations_total"] == 1
            assert len(dossier_body["factoids"]) == 1
            assert dossier_body["factoids_total"] == 1
            assert len(dossier_body["factoids"][0]["provenance_spans"]) == 1
            assert len(dossier_body["relations"]) == 1
            assert dossier_body["relations_total"] == 1

            inst_detail = await client.get(
                f"/api/v1/workspaces/{ws_id}/institutions/{inst_id}",
                headers=owner_headers,
            )
            assert inst_detail.status_code == 200
            assert inst_detail.json()["affiliations_total"] == 1

            prov = await client.get(
                f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/provenance",
                headers=owner_headers,
            )
            assert prov.status_code == 200
            prov_body = prov.json()
            assert prov_body["raw_text"] == raw_text
            assert len(prov_body["entries"]) == 1
            entry = prov_body["entries"][0]
            assert raw_text[entry["span"]["char_start"] : entry["span"]["char_end"]] == quote
            assert entry["factoid"]["id"] == fact_id

            # 8. Cross-workspace isolation -> 403
            assert (
                await client.get(
                    f"/api/v1/workspaces/{ws_id}/persons",
                    headers=outsider_headers,
                )
            ).status_code == 403
            assert (
                await client.get(
                    f"/api/v1/workspaces/{ws_id}/documents/{doc_id}/provenance",
                    headers=outsider_headers,
                )
            ).status_code == 403

            # 9. RESTRICT FK guards return 409; deleting in dependency order succeeds with 204
            del_p1_blocked = await client.delete(
                f"/api/v1/workspaces/{ws_id}/persons/{p1_id}",
                headers=owner_headers,
            )
            assert del_p1_blocked.status_code == 409
            assert del_p1_blocked.json()["error"]["code"] == "person_in_use"

            del_fact_blocked = await client.delete(
                f"/api/v1/workspaces/{ws_id}/factoids/{fact_id}",
                headers=owner_headers,
            )
            assert del_fact_blocked.status_code == 409
            assert del_fact_blocked.json()["error"]["code"] == "factoid_in_use"

            assert (
                await client.delete(
                    f"/api/v1/workspaces/{ws_id}/relations/{rel_id}",
                    headers=owner_headers,
                )
            ).status_code == 204
            assert (
                await client.delete(
                    f"/api/v1/workspaces/{ws_id}/factoids/{fact_id}",
                    headers=owner_headers,
                )
            ).status_code == 204
            assert (
                await client.delete(
                    f"/api/v1/workspaces/{ws_id}/affiliations/{aff_id}",
                    headers=owner_headers,
                )
            ).status_code == 204
            assert (
                await client.delete(
                    f"/api/v1/workspaces/{ws_id}/institutions/{inst_id}",
                    headers=owner_headers,
                )
            ).status_code == 204
            assert (
                await client.delete(
                    f"/api/v1/workspaces/{ws_id}/persons/{p1_id}",
                    headers=owner_headers,
                )
            ).status_code == 204
    finally:
        await cleanup_users_and_workspaces(
            live_container.db_manager.sessionmaker,
            user_ids=created_user_ids,
        )
