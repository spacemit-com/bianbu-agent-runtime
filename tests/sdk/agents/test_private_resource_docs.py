from pathlib import Path

from bianbu_agent.agents.private_resources import discover_private_resources


def test_private_resource_trees_ignore_documentation_files(tmp_path: Path) -> None:
    root = tmp_path / "agent"
    root.mkdir()
    (root / "plugins").mkdir()
    (root / "plugins" / "README.md").write_text("explanation", encoding="utf-8")

    private = discover_private_resources(root, "expert")

    assert private.plugin_ids == ()
