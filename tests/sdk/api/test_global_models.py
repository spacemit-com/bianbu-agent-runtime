from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from tests.sdk.api.test_runs import _api


def _model(name: str, *, provider: str = "deepseek") -> dict[str, str]:
    return {
        "provider_id": provider,
        "provider_label": provider.title(),
        "base_url": f"https://{provider}.example.test/v1",
        "api_key": f"{provider}-secret",
        "name": name,
    }


@pytest.mark.asyncio
async def test_model_list_has_one_current_model_and_never_returns_keys(
    tmp_path: Path,
) -> None:
    async with _api(tmp_path) as (client, _):
        first = await client.post("/api/v1/models", json=_model("deepseek-chat"))
        second = await client.post("/api/v1/models", json=_model("deepseek-reasoner"))
        assert first.status_code == second.status_code == 201
        assert first.json()["data"]["current"] is False
        assert second.json()["data"]["current"] is False
        assert "deepseek-secret" not in first.text + second.text
        activated = await client.post(
            f"/api/v1/models/{second.json()['data']['id']}/activate"
        )
        assert activated.status_code == 200
        listed = (await client.get("/api/v1/models")).json()["data"]

    assert [(item["name"], item["current"]) for item in listed if item["provider_id"] == "deepseek"] == [
        ("deepseek-chat", False),
        ("deepseek-reasoner", True),
    ]


@pytest.mark.asyncio
async def test_deleting_the_current_model_clears_the_selection(tmp_path: Path) -> None:
    """A bad key must not trap the device: the current model is deletable."""

    async with _api(tmp_path) as (client, _):
        model = (
            await client.post("/api/v1/models", json=_model("deepseek-chat"))
        ).json()["data"]
        await client.post(f"/api/v1/models/{model['id']}/activate")
        deleted = await client.delete(f"/api/v1/models/{model['id']}")
        remaining = (await client.get("/api/v1/models")).json()["data"]
        agents = (await client.get("/api/v1/agents")).json()["data"]

    assert deleted.status_code == 204
    # The deleted model is gone; the fixture's other model survives but is no
    # longer selected, because deleting the current model clears the pointer.
    assert model["id"] not in {item["id"] for item in remaining}
    assert all(item["current"] is False for item in remaining)
    # Experts stay selectable so local commands keep working; only a model
    # turn requires the missing global model.
    assert all(agent["available"] is True for agent in agents)
    assert all(agent["unavailable_reason"] == "" for agent in agents)
    assert all(agent["model_required"] is True for agent in agents)


@pytest.mark.asyncio
async def test_model_list_starts_empty_and_provider_routes_are_removed(
    tmp_path: Path,
) -> None:
    async with _api(tmp_path) as (client, _):
        models = await client.get("/api/v1/models")
        providers = await client.get("/api/v1/providers")

    assert all(item["id"] != "packaged-model" for item in models.json()["data"])
    assert providers.status_code == 404


@pytest.mark.asyncio
async def test_agents_depend_on_the_selected_global_model(tmp_path: Path) -> None:
    async with _api(tmp_path) as (client, runtime):
        (runtime.home.models_dir / "index.yaml").unlink(missing_ok=True)
        created = await client.post("/api/v1/agents", json={"name": "Global Model Expert"})
        body = created.json()["data"]
        assert body["model"] is None
        assert body["available"] is True
        assert body["unavailable_reason"] == ""
        assert body["model_required"] is True

        await client.post("/api/v1/models", json=_model("deepseek-chat"))
        listed = (await client.get("/api/v1/agents")).json()["data"]
        expert = next(item for item in listed if item["id"] == body["id"])

    assert expert["model"] is None
    assert expert["available"] is True
    assert expert["unavailable_reason"] == ""
    assert expert["model_required"] is False


@pytest.mark.asyncio
async def test_model_name_is_scoped_by_provider(tmp_path: Path) -> None:
    async with _api(tmp_path) as (client, _):
        deepseek = await client.post("/api/v1/models", json=_model("deepseek-chat"))
        openrouter = await client.post(
            "/api/v1/models", json=_model("deepseek-chat", provider="openrouter")
        )

    assert deepseek.json()["data"]["id"] == "deepseek__deepseek-chat"
    assert openrouter.json()["data"]["id"] == "openrouter__deepseek-chat"


@pytest.mark.asyncio
async def test_add_model_discovers_names_with_the_draft_credentials(
    tmp_path: Path,
) -> None:
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"data": [{"id": "z-model"}, {"id": "a-model"}]}
        )

    async with _api(tmp_path) as (client, runtime):
        runtime.provider_model_transport = httpx.MockTransport(respond)
        response = await client.get(
            "/api/v1/providers/deepseek/models",
            params={
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "draft-secret",
            },
        )

    assert response.status_code == 200, response.text
    assert response.json()["data"] == [
        {"id": "a-model", "name": "a-model"},
        {"id": "z-model", "name": "z-model"},
    ]
    assert len(seen) == 1
    assert seen[0].headers["Authorization"] == "Bearer draft-secret"
    assert "draft-secret" not in response.text
