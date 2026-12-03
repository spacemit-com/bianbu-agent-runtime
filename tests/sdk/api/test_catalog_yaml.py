from __future__ import annotations

import stat
from pathlib import Path

import pytest
import yaml

from tests.sdk.api.test_runs import _api


@pytest.mark.asyncio
async def test_global_catalog_is_one_private_atomic_yaml_document(
    tmp_path: Path,
) -> None:
    async with _api(tmp_path) as (client, runtime):
        assert (
            await client.post(
                "/api/v1/models",
                json={
                    "provider_id": "deepseek", "provider_label": "DeepSeek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-private", "name": "deepseek-chat",
                },
            )
        ).status_code == 201
        assert (
            await client.post(
                "/api/v1/models",
                json={
                    "provider_id": "deepseek", "provider_label": "DeepSeek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-private", "name": "deepseek-reasoner",
                },
            )
        ).status_code == 201

        await runtime.model_configs.activate("deepseek__deepseek-chat")
        index = runtime.home.models_dir / "index.yaml"
        entries = runtime.home.models_dir / "entries"
        assert not (runtime.home.models_dir / "providers.yaml").exists()
        assert stat.S_IMODE(index.stat().st_mode) == 0o600
        assert yaml.safe_load(index.read_text(encoding="utf-8")) == {
            "schema_version": 1,
            "current_model": "deepseek__deepseek-chat",
        }
        assert sorted(path.name for path in entries.glob("deepseek__*.yaml")) == [
            "deepseek__deepseek-chat.yaml",
            "deepseek__deepseek-reasoner.yaml",
        ]
        first = yaml.safe_load(
            (entries / "deepseek__deepseek-chat.yaml").read_text(encoding="utf-8")
        )
        second = yaml.safe_load(
            (entries / "deepseek__deepseek-reasoner.yaml").read_text(encoding="utf-8")
        )

    assert first == {
        "schema_version": 1,
        "id": "deepseek__deepseek-chat",
        "provider_id": "deepseek",
        "provider_label": "DeepSeek",
        "protocol": "openai-compatible",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-private",
        "model": "deepseek-chat",
    }
    assert second == {
        **first,
        "id": "deepseek__deepseek-reasoner",
        "model": "deepseek-reasoner",
    }


@pytest.mark.asyncio
async def test_switching_and_deleting_current_model_is_one_yaml_decision(
    tmp_path: Path,
) -> None:
    async with _api(tmp_path) as (client, runtime):
        first = (await client.post(
            "/api/v1/models", json={
                "provider_id": "deepseek", "provider_label": "DeepSeek",
                "base_url": "https://api.deepseek.com/v1", "api_key": "sk-private",
                "name": "chat",
            }
        )).json()["data"]
        second = (await client.post(
            "/api/v1/models", json={
                "provider_id": "deepseek", "provider_label": "DeepSeek",
                "base_url": "https://api.deepseek.com/v1", "api_key": "sk-private",
                "name": "reasoner",
            }
        )).json()["data"]

        await client.post(f"/api/v1/models/{second['id']}/activate")
        index = runtime.home.models_dir / "index.yaml"
        switched = yaml.safe_load(index.read_text(encoding="utf-8"))
        assert switched["current_model"] == "deepseek__reasoner"
        # Deleting the current model clears the pointer instead of refusing.
        deleted = await client.delete(f"/api/v1/models/{second['id']}")
        assert deleted.status_code == 204
        assert not index.exists()
        remaining = (await client.get("/api/v1/models")).json()["data"]
        await client.delete(f"/api/v1/models/{first['id']}")

    # The fixture ships one extra model; only the deleted one is gone and
    # nothing is selected any more.
    assert second["id"] not in {item["id"] for item in remaining}
    assert first["id"] in {item["id"] for item in remaining}
    assert all(item["current"] is False for item in remaining)
    assert not (runtime.home.models_dir / "entries" / "deepseek__chat.yaml").exists()
    assert not (runtime.home.models_dir / "entries" / "deepseek__reasoner.yaml").exists()


@pytest.mark.asyncio
async def test_same_model_name_for_different_providers_has_two_stable_ids(
    tmp_path: Path,
) -> None:
    async with _api(tmp_path) as (client, _):
        first = await client.post(
            "/api/v1/models",
            json={
                "provider_id": "deepseek", "provider_label": "DeepSeek",
                "base_url": "https://api.deepseek.com/v1", "api_key": "one",
                "name": "deepseek-chat",
            },
        )
        second = await client.post(
            "/api/v1/models",
            json={
                "provider_id": "openrouter", "provider_label": "OpenRouter",
                "base_url": "https://openrouter.ai/api/v1", "api_key": "two",
                "name": "deepseek-chat",
            },
        )

    assert first.status_code == second.status_code == 201
    assert first.json()["data"]["id"] == "deepseek__deepseek-chat"
    assert second.json()["data"]["id"] == "openrouter__deepseek-chat"
