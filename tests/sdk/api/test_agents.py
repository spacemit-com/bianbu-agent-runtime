from __future__ import annotations

from contextlib import asynccontextmanager
import json
from pathlib import Path

import httpx
import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from bianbu_agent import AgentSpec, BianbuAgentRuntime, RuntimeConfig
from bianbu_agent.server.app import create_app
from bianbu_agent.api.agents import _availability
from bianbu_agent.agents import AgentModel, AgentPackageManager
from bianbu_agent.home import AgentHome
from bianbu_agent.provisioning import AGENT_ID_PATTERN
from tests.sdk.api.test_runs import _api, _graph_api


@asynccontextmanager
async def _file_backed_api(root: Path):
    runtime = BianbuAgentRuntime(
        config=RuntimeConfig(data_dir=root / ".bianbu-agent"),
        default_model=FakeMessagesListChatModel(
            responses=[AIMessage(content="unused")]
        ),
        agent_id="default",
    )
    runtime.agent_packages.create(AgentSpec(id="default", name="Default"))
    await runtime.start()
    await runtime.model_configs.create(
        provider_id="test", provider_label="Test",
        base_url="https://model.test/v1", api_key="test-secret", model="default",
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(runtime, manage_lifespan=False)),
            base_url="http://test",
        ) as client:
            yield client, runtime
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_agents_ignore_a_placeholder_inventory_file(tmp_path: Path) -> None:
    """用户目录里的 0 字节 inventory.sqlite3 不能让专家列表变成 422。

    K3 上真实发生过：那个占位文件让 `/api/v1/agents` 返回
    `invalid capability Inventory`，专家页显示 runtime 不可用。
    """

    home = tmp_path / ".bianbu-agent"
    home.mkdir(parents=True)
    (home / "inventory.sqlite3").write_bytes(b"")
    async with _file_backed_api(tmp_path) as (client, _):
        listing = await client.get("/api/v1/agents")

    assert listing.status_code == 200, listing.text


@pytest.mark.asyncio
async def test_agents_retire_an_unloadable_user_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧版写下的 agent.yaml 会被退休，不再被“猜着跳过”。

    K3 上真实发生过：用户目录里那份带 `hooks: []` 的专家记录会盖住发行版自带
    的同名专家。读取路径现在把读不出来的记录退休到 staging 并告警，于是专家
    列表、详情和头像都回到发行版自带的那份声明上。
    """

    monkeypatch.setenv("BIANBU_SYSTEM_RESOURCE_ROOT", str(tmp_path / "system"))
    packaged = tmp_path / "system" / "agents" / "starter"
    packaged.mkdir(parents=True)
    (packaged / "agent.yaml").write_text(
        "schema_version: 1\nagent:\n  id: starter\n  version: 1.0.0\n"
        "  name: Starter\n",
        encoding="utf-8",
    )
    async with _file_backed_api(tmp_path) as (client, runtime):
        broken = runtime.home.agents_dir / "starter"
        broken.mkdir()
        (broken / "agent.yaml").write_text(
            "schema_version: 1\nagent:\n  id: starter\n  version: 1.0.0\n"
            "  name: Starter\n  hooks: []\n",
            encoding="utf-8",
        )
        listing = await client.get("/api/v1/agents")
        detail = await client.get("/api/v1/agents/starter")
        avatar = await client.get("/api/v1/agents/starter/avatar")

    assert listing.status_code == 200, listing.text
    listed = {item["id"]: item for item in listing.json()["data"]}
    assert "starter" in listed
    assert listed["starter"]["name"] == "Starter"
    assert listed["starter"]["origin"] == "system"
    assert detail.status_code == 200, detail.text
    assert avatar.status_code == 404
    assert not broken.exists()
    assert list(runtime.home.staging_dir.glob("retired-agent-starter-*"))


@pytest.mark.asyncio
async def test_agents_share_one_read_write_resource_namespace(tmp_path: Path) -> None:
    """Agent reads and writes share the single public versioned API."""

    async with _api(tmp_path) as (client, runtime):
        (runtime.home.models_dir / "index.yaml").unlink(missing_ok=True)
        listing = await client.get("/api/v1/agents")
        detail = await client.get("/api/v1/agents/writer")

    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()["data"]] == ["default", "writer"]
    assert detail.status_code == 200
    assert detail.json()["data"]["id"] == "writer"


@pytest.mark.asyncio
async def test_agent_create_assigns_platform_agent_id(tmp_path: Path) -> None:
    """Every HTTP-created Agent receives the platform-owned ID format."""

    async with _api(tmp_path) as (client, _):
        created = await client.post(
            "/api/v1/agents",
            json={"name": "Generated ID"},
        )

    assert created.status_code == 201
    assert AGENT_ID_PATTERN.fullmatch(created.json()["data"]["id"])


@pytest.mark.asyncio
async def test_agents_create_patch_and_delete_without_erasing_omitted_fields(
    tmp_path: Path,
) -> None:
    """An Agent PATCH changes only explicitly supplied fields."""

    async with _graph_api(tmp_path, plugins=("*",)) as (client, runtime, _):
        created = await client.post(
            "/api/v1/agents",
            json={
                "name": "Editor",
                "name_zh": "编辑专家",
                "description": "Original description",
                "soul": "Keep sources",
                "permissions": {
                    "level": "L2",
                    "network": {"mode": "allowlist", "domains": []},
                },
                "metadata": {"avatar": "✍️", "team": "docs"},
            },
        )
        assert created.status_code == 201
        agent_id = created.json()["data"]["id"]

        patched = await client.patch(
            f"/api/v1/agents/{agent_id}", json={"description": "Revised description"}
        )
        assert patched.status_code == 200
        item = patched.json()["data"]
        assert item["name"] == "Editor"
        assert item["name_zh"] == "编辑专家"
        assert item["description"] == "Revised description"
        assert item["soul"] == "Keep sources"
        assert item["model"] is None
        assert item["tools"] == []
        assert item["skills"] == []
        assert item["permissions"] == {
            "level": "L2",
            "network": {"mode": "allowlist", "domains": []},
        }
        assert item["metadata"] == {"avatar": "✍️", "team": "docs"}

        rejected_null_name = await client.patch(
            f"/api/v1/agents/{agent_id}", json={"name": None}
        )
        assert rejected_null_name.status_code == 422
        assert rejected_null_name.json()["error"]["code"] == "validation_error"
        unchanged = await client.get(f"/api/v1/agents/{agent_id}")
        assert unchanged.json()["data"]["name"] == "Editor"

        (runtime.home.models_dir / "index.yaml").unlink(missing_ok=True)
        cleared_model = await client.patch(
            f"/api/v1/agents/{agent_id}", json={"model": None}
        )
        assert cleared_model.status_code == 200
        assert cleared_model.json()["data"]["unavailable_reason"] == ""
        assert cleared_model.json()["data"]["model_required"] is True
        unchanged_model = await client.get(f"/api/v1/agents/{agent_id}")
        assert unchanged_model.json()["data"]["model"] is None

        deleted = await client.delete(f"/api/v1/agents/{agent_id}")
        assert deleted.status_code == 204
        assert (await client.get(f"/api/v1/agents/{agent_id}")).status_code == 404


@pytest.mark.asyncio
async def test_delete_agent_closes_its_worker_before_removing_declaration(
    tmp_path: Path,
) -> None:
    async with _file_backed_api(tmp_path) as (client, runtime):
        await runtime.agents.create(AgentSpec(id="research", name="Research"))
        events: list[tuple[str, str]] = []

        class Pool:
            async def remove_agent(self, agent_id: str) -> bool:
                events.append(("worker", agent_id))
                return True

            async def close(self) -> None:
                return None

        runtime.worker_supervisor = Pool()
        original_delete = runtime.agents.delete

        async def delete(agent_id: str) -> bool:
            events.append(("declaration", agent_id))
            return await original_delete(agent_id)

        runtime.agents.delete = delete

        removed = await client.delete("/api/v1/agents/research")

    assert removed.status_code == 204
    assert events == [("worker", "research"), ("declaration", "research")]


@pytest.mark.asyncio
async def test_delete_agent_keeps_declaration_when_worker_cannot_stop(
    tmp_path: Path,
) -> None:
    async with _file_backed_api(tmp_path) as (client, runtime):
        await runtime.agents.create(AgentSpec(id="research", name="Research"))

        class Pool:
            async def remove_agent(self, agent_id: str) -> bool:
                assert agent_id == "research"
                raise RuntimeError("worker did not stop")

            async def close(self) -> None:
                return None

        runtime.worker_supervisor = Pool()
        with pytest.raises(RuntimeError, match="worker did not stop"):
            await client.delete("/api/v1/agents/research")

        assert await runtime.agents.get("research") is not None


@pytest.mark.asyncio
async def test_agent_avatar_is_stored_served_and_deleted_with_its_agent(
    tmp_path: Path,
) -> None:
    """An uploaded avatar belongs to exactly one Agent package."""

    png = b"\x89PNG\r\n\x1a\nagent-avatar"
    async with _file_backed_api(tmp_path) as (client, runtime):
        created = await client.post(
            "/api/v1/agents",
            json={"name": "Portrait"},
        )
        assert created.status_code == 201
        agent_id = created.json()["data"]["id"]

        uploaded = await client.post(
            f"/api/v1/agents/{agent_id}/avatar",
            files={"file": ("payload.html", png, "image/png")},
        )
        package_root = runtime.agent_packages.home.agents_dir / agent_id
        fetched = await client.get(f"/api/v1/agents/{agent_id}/avatar")
        detail = await client.get(f"/api/v1/agents/{agent_id}")
        cleared = await client.delete(f"/api/v1/agents/{agent_id}/avatar")
        after_clear = await client.get(f"/api/v1/agents/{agent_id}/avatar")
        removed = await client.delete(f"/api/v1/agents/{agent_id}")

    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["data"]["avatar"] == f"/api/v1/agents/{agent_id}/avatar"
    assert detail.json()["data"]["avatar"] == f"/api/v1/agents/{agent_id}/avatar"
    assert fetched.content == png
    assert fetched.headers["content-type"] == "image/png"
    assert fetched.headers["x-content-type-options"] == "nosniff"
    assert cleared.status_code == 204
    assert after_clear.status_code == 404
    assert removed.status_code == 204
    assert not package_root.exists()


@pytest.mark.asyncio
async def test_agent_avatar_is_served_from_the_declared_package_asset(
    tmp_path: Path,
) -> None:
    """An Expert installed by APM keeps its avatar under assets/."""

    png = b"\x89PNG\r\n\x1a\n"
    async with _file_backed_api(tmp_path) as (client, runtime):
        source = tmp_path / "source" / "demo"
        (source / "assets").mkdir(parents=True)
        (source / "agent.yaml").write_text(
            "schema_version: 1\n"
            "agent:\n"
            "  id: demo\n"
            "  version: 1.0.0\n"
            "  name: demo\n"
            "  metadata:\n"
            "    avatar: assets/avatar.png\n",
            encoding="utf-8",
        )
        (source / "assets" / "avatar.png").write_bytes(png)
        runtime.agent_packages.install(source)

        listing = await client.get("/api/v1/agents")
        detail = await client.get("/api/v1/agents/demo")
        fetched = await client.get("/api/v1/agents/demo/avatar")

    item = next(entry for entry in listing.json()["data"] if entry["id"] == "demo")
    assert item["avatar"] == "/api/v1/agents/demo/avatar"
    assert detail.json()["data"]["avatar"] == "/api/v1/agents/demo/avatar"
    assert fetched.status_code == 200
    assert fetched.content == png
    assert fetched.headers["content-type"] == "image/png"


@pytest.mark.asyncio
async def test_agent_avatar_rejects_spoofed_oversized_and_unknown_uploads(
    tmp_path: Path,
) -> None:
    """The Agent child resource validates ownership, MIME, signature, and size."""

    async with _file_backed_api(tmp_path) as (client, _):
        missing = await client.post(
            "/api/v1/agents/missing/avatar",
            files={"file": ("avatar.png", b"\x89PNG\r\n\x1a\n", "image/png")},
        )
        bad_type = await client.post(
            "/api/v1/agents/default/avatar",
            files={"file": ("avatar.txt", b"bad", "text/plain")},
        )
        spoofed = await client.post(
            "/api/v1/agents/default/avatar",
            files={"file": ("avatar.png", b"<html>", "image/png")},
        )
        oversized = await client.post(
            "/api/v1/agents/default/avatar",
            files={
                "file": (
                    "avatar.png",
                    b"\x89PNG\r\n\x1a\n" + b"x" * (2 * 1024 * 1024),
                    "image/png",
                )
            },
        )

    assert missing.status_code == 404
    assert bad_type.status_code == spoofed.status_code == 415
    assert oversized.status_code == 413


@pytest.mark.asyncio
async def test_removed_admin_model_file_and_avatar_routes_are_absent(
    tmp_path: Path,
) -> None:
    """Removed route families must not survive as aliases."""

    async with _api(tmp_path) as (client, _):
        responses = [
            await client.get("/api/admin/v1/agents"),
            await client.get("/api/v1/files/removed"),
            await client.get("/api/v1/capability-bindings"),
            await client.get("/api/v1/files", params={"path": "anything"}),
            await client.get("/api/v1/avatars"),
        ]

    assert [response.status_code for response in responses] == [404, 404, 404, 404, 404]


@pytest.mark.asyncio
async def test_any_agent_can_be_deleted_and_legacy_agent_paths_are_absent(
    tmp_path: Path,
) -> None:
    """No Agent is globally protected and flat Agent routes do not survive."""

    async with _api(tmp_path) as (client, _):
        deleted = await client.delete("/api/v1/agents/default")
        legacy_list = await client.get("/api/agents")
        legacy_create = await client.post(
            "/api/agents", json={"id": "legacy", "name": "Legacy"}
        )

    assert deleted.status_code == 204
    assert [legacy_list.status_code, legacy_create.status_code] == [404, 404]


@pytest.mark.asyncio
async def test_agent_create_and_patch_allow_model_to_be_configured_later(tmp_path: Path) -> None:
    """Model-less experts persist with an actionable unavailable reason."""

    async with _api(tmp_path) as (client, runtime):
        (runtime.home.models_dir / "index.yaml").unlink(missing_ok=True)
        missing = await client.post(
            "/api/v1/agents",
            json={"name": "Missing Model"},
        )
        null = await client.post(
            "/api/v1/agents",
            json={"name": "Null Model", "model": None},
        )
        cleared = await client.patch(
            "/api/v1/agents/writer",
            json={"model": None},
        )

    for response in (missing, null, cleared):
        assert response.status_code in {200, 201}
        assert response.json()["data"]["model"] is None
        assert response.json()["data"]["available"] is True
        assert response.json()["data"]["unavailable_reason"] == ""
        assert response.json()["data"]["model_required"] is True


@pytest.mark.asyncio
async def test_legacy_string_agent_projects_null_and_diagnostic_state(tmp_path: Path) -> None:
    """Legacy model IDs remain diagnosed, but the current model is global."""

    async with _api(tmp_path) as (client, runtime):
        await client.post(
            "/api/v1/models",
            json={
                "provider_id": "test", "provider_label": "Test",
                "base_url": "https://model.test/v1", "api_key": "secret",
                "name": "model",
            },
        )
        await runtime._agent_store.update(
            __import__("bianbu_agent").AgentSpec(
                id="writer",
                name="Writer",
                model="legacy-model-id",
                metadata={"legacy_model": "legacy-model-id"},
            )
        )
        response = await client.get("/api/v1/agents/writer")

    assert response.status_code == 200
    assert response.json()["data"]["model"] is None
    assert response.json()["data"]["available"] is True
    assert response.json()["data"]["unavailable_reason"] == ""


def test_one_unreadable_private_power_does_not_hide_the_expert_list(
    tmp_path: Path,
) -> None:
    """A broken private Power must degrade that Expert, not the whole catalog."""

    from types import SimpleNamespace

    from bianbu_agent.agents import AgentPackageManager
    from bianbu_agent.api.capabilities import control_catalog_snapshot
    from bianbu_agent.home import AgentHome

    home = AgentHome(tmp_path / ".bianbu-agent").prepare()
    packages = AgentPackageManager(home)
    packages.create(AgentSpec(id="broken", name="Broken"))
    package = home.agents_dir / "broken"
    (package / "mcp").mkdir(parents=True)
    (package / "mcp" / "bad.json").write_text(
        json.dumps({"transport": "ftp", "url": "ftp://example.test"}),
        encoding="utf-8",
    )

    runtime = SimpleNamespace(
        config=RuntimeConfig(data_dir=home.root),
        agent_packages=packages,
    )

    snapshot = control_catalog_snapshot(runtime, "broken")

    # The catalog still answers; the unreadable Power is simply not listed.
    assert isinstance(snapshot["capabilities"]["skill"], list)
    assert all(item["id"] != "bad" for item in snapshot["capabilities"]["tool"])


async def test_agent_view_reports_preexisting_missing_capability(tmp_path: Path) -> None:
    """An out-of-band package deletion stays visible without blocking the Agent.

    The expert still has to run, because provisioning the missing Power is what
    the Agent does for itself through APM.
    """

    async with _api(tmp_path) as (client, runtime):
        await client.post(
            "/api/v1/models",
            json={
                "provider_id": "test", "provider_label": "Test",
                "base_url": "https://model.test/v1", "api_key": "secret",
                "name": "model",
            },
        )
        await runtime._agent_store.update(
            __import__("bianbu_agent").AgentSpec(
                id="writer",
                name="Writer",
                skills=("deleted-skill",),
            )
        )

        response = await client.get("/api/v1/agents/writer")

    assert response.status_code == 200
    assert response.json()["data"]["available"] is True
    assert response.json()["data"]["unavailable_reason"] == ""
    assert response.json()["data"]["missing_powers"] == ["skill:deleted-skill"]


def test_agent_openapi_uses_typed_item_and_collection_envelopes() -> None:
    """Agent schemas must be explicit enough for generated clients to trust."""

    from tests.sdk.api.test_contracts import _application

    document = _application().openapi()
    assert document["paths"]["/api/v1/agents"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AgentCollectionEnvelope"
    }
    assert document["paths"]["/api/v1/agents/{agent_id}"]["get"]["responses"][
        "200"
    ]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AgentEnvelope"
    }


@pytest.mark.asyncio
async def test_deleting_a_missing_expert_or_provider_names_the_resource(
    tmp_path: Path,
) -> None:
    """404 from a mutation must name the resource instead of echoing a key.

    ``KeyError`` renders as the bare key with quotes stripped, so clients that
    show the message displayed ``com.bianbu....`` or
    ``custom-provider-<name>`` -- neither the ID the user clicked nor any hint
    about what happened.
    """

    async with _api(tmp_path) as (client, _):
        missing_agent = await client.delete("/api/v1/agents/com.bianbu.gone")

    assert missing_agent.status_code == 404
    assert missing_agent.json() == {
        "error": {
            "code": "not_found",
            "message": "找不到专家 com.bianbu.gone，它可能已被删除。",
            "details": {"kind": "agent", "id": "com.bianbu.gone"},
        }
    }
@pytest.mark.asyncio
async def test_agents_reject_removed_agent_level_hooks(tmp_path: Path) -> None:
    """Hooks belong to Plugins, so the Agent API no longer accepts them."""

    async with _graph_api(tmp_path, plugins=("*",)) as (client, _, _):
        created = await client.post(
            "/api/v1/agents",
            json={
                "name": "Editor",
                "hooks": ["vendor.bundle/audit.policy"],
            },
        )
        assert created.status_code == 422, created.text
        assert created.json()["error"]["code"] == "validation_error"


@pytest.mark.asyncio
async def test_private_capabilities_are_not_persisted_when_an_editor_clears_skills(
    tmp_path: Path,
) -> None:
    """Private Powers are a Runtime view, not a selectable declaration.

    The editor submits the whole list on save.  If the runtime folded private
    IDs into ``agent.yaml``, deleting the private directory would leave a
    dangling selector behind.
    """

    async with _file_backed_api(tmp_path) as (client, runtime):
        package = runtime.agent_packages.inspect("default")
        assert package is not None
        private = package.root / "skills" / "private-probe"
        private.mkdir(parents=True)
        (private / "SKILL.md").write_text(
            "---\nname: private-probe\ndescription: Probe.\n---\n\nProbe.\n",
            encoding="utf-8",
        )

        patched = await client.patch("/api/v1/agents/default", json={"skills": []})

        assert patched.status_code == 200, patched.text
        stored = await runtime.agents.get("default")
        assert stored.skills == ()
        assert "private-probe" not in (package.root / "agent.yaml").read_text(
            encoding="utf-8"
        )
        # The package tree is discovered by the Skill watcher.  Publish it now
        # instead of waiting for the watcher's backoff in this test.
        await runtime.plugin_runtime.refresh_skills()
        caps = await client.get(
            "/api/v1/capabilities/skill", params={"agent_id": "default"}
        )
        assert caps.status_code == 200, caps.text
        probe = next(
            item for item in caps.json()["data"] if item["id"] == "private-probe"
        )
        assert probe["private"] is True
        assert probe["enabled"] is True


def test_private_plugin_counts_as_selected_for_the_worker(tmp_path: Path) -> None:
    """A Plugin the Expert package ships itself must reach ``spec.plugins``.

    Nothing writes a private Plugin into ``agent.yaml``.  Reading the raw spec
    when starting a Worker therefore made an Expert with a private
    ``bianbu.security`` look security-free; the Worker started unmanaged
    (``lease_id=dev``) and the AgentMemory registration its tool process needs
    was skipped, so every memory read failed with "unauthenticated".
    """

    home = AgentHome(tmp_path / ".bianbu-agent").prepare()
    packages = AgentPackageManager(home)
    packages.create(AgentSpec(id="with-security", name="Secured"))
    package = home.agents_dir / "with-security"
    plugin = package / "plugins" / "bianbu.security"
    (plugin / "skills" / "guard").mkdir(parents=True)
    (plugin / "skills" / "guard" / "SKILL.md").write_text(
        "---\nname: guard\ndescription: Guard.\nversion: 1.0.0\n---\n\nGuard.\n",
        encoding="utf-8",
    )
    (plugin / "apc-plugin.json").write_text(
        json.dumps({
            "schema_version": 2,
            "name": "bianbu.security",
            "name_zh": "安全",
            "name_en": "Security",
            "version": "1.0.0",
            "description": "Security.",
            "description_zh": "安全。",
            "skills": ["skills/guard"],
        }),
        encoding="utf-8",
    )

    runtime = BianbuAgentRuntime(
        config=RuntimeConfig(data_dir=home.root),
        default_model=FakeMessagesListChatModel(
            responses=[AIMessage(content="unused")]
        ),
        agent_id="with-security",
    )
    try:
        spec = packages.inspect("with-security").manifest.spec
        # The declaration stays untouched: a private Plugin is not a selection.
        assert spec.plugins == ()

        merged = runtime.agent_with_private_plugins(spec)

        assert merged.plugins == ("bianbu.security",)
        assert runtime.private_plugin_ids("with-security") == ("bianbu.security",)
        # And for an Expert with no private Plugins the spec passes through.
        packages.create(AgentSpec(id="plain", name="Plain"))
        plain = packages.inspect("plain").manifest.spec
        assert runtime.agent_with_private_plugins(plain) is plain

        # Both places that decide a Worker's mode read the resolved spec: the
        # startup warm path asks ``_requested_execution_mode`` and the
        # start/restart path asks ``security_plugin_selected``. An unresolved
        # spec answers "host" and starts the Worker unmanaged, which is what
        # broke AgentMemory in the first place.
        assert runtime._requested_execution_mode(merged) == "auto"
        assert runtime._requested_execution_mode(spec) == "host"
    finally:
        import asyncio

        asyncio.run(runtime.close())
