from __future__ import annotations

import re
from pathlib import Path

import yaml

from bianbu_agent.models.providers import PROVIDER_TEMPLATES


ROOT = Path(__file__).resolve().parents[2]


def test_minimax_provider_template_uses_openai_compatible_endpoint() -> None:
    template = next(item for item in PROVIDER_TEMPLATES if item["id"] == "minimax")

    assert template == {
        "id": "minimax",
        "name": "MiniMax",
        "protocol": "openai-compatible",
        "default_base_url": "https://api.minimaxi.com/v1",
    }


def test_package_ships_no_default_provider_model_or_credential() -> None:
    models = ROOT / "resources" / "models"
    assert not (models / "custom-bibit" / "provider.yaml").exists()
    entries = models / "entries"
    assert not entries.is_dir() or not list(entries.glob("*.yaml"))
    assert not list(models.glob("*.example.yaml"))
    source = ROOT / "resources" / "agents" / "com.bianbu.627d97ad908c" / "agent.yaml"
    assert "model" not in yaml.safe_load(source.read_text(encoding="utf-8"))["agent"]


def test_builtin_bibit_expert_uses_private_capabilities() -> None:
    expert = ROOT / "resources" / "agents" / "com.bianbu.627d97ad908c"
    agent = yaml.safe_load((expert / "agent.yaml").read_text())["agent"]
    assert agent["name"] == "BibitEdgeAssistant"
    assert agent["skills"] == ["using-apm"]
    assert "plugins" not in agent
    # using-apm is a device-wide preset Skill, not this Expert's private one.
    assert (ROOT / "resources" / "skills" / "using-apm" / "SKILL.md").is_file()
    assert not (expert / "skills" / "using-apm").exists()
    assert (expert / "plugins" / "bianbu.security" / "plugin.yaml").is_file()


def test_console_provider_templates_match_the_runtime_catalog() -> None:
    source = (
        ROOT / "bianbu_agent" / "console" / "web" / "static" / "js" / "console.js"
    ).read_text(encoding="utf-8")
    start = source.index("const PROVIDER_TEMPLATES = [")
    block = source[start : source.index("];", start)]
    rows = re.findall(
        r"\{id: '([^']*)', name: '([^']*)', protocol: '([^']*)',"
        r" default_base_url: '([^']*)'\}",
        block,
    )
    assert rows, "console.js no longer declares a flat PROVIDER_TEMPLATES array"
    assert [
        {
            "id": identifier,
            "name": name,
            "protocol": protocol,
            "default_base_url": base_url,
        }
        for identifier, name, protocol, base_url in rows
    ] == [dict(template) for template in PROVIDER_TEMPLATES]
