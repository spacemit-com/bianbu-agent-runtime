"""Paths of the capabilities shipped inside the Bibit starter expert."""

from pathlib import Path
import shutil


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STARTER_AGENT_ID = "com.bianbu.627d97ad908c"
STARTER_EXPERT = PROJECT_ROOT / "resources" / "agents" / STARTER_AGENT_ID
STARTER_SKILLS = STARTER_EXPERT / "skills"
STARTER_PLUGINS = STARTER_EXPERT / "plugins"


def starter_plugin(plugin_id: str) -> Path:
    """Return one shipped Plugin root from the starter expert's private tree."""

    return STARTER_PLUGINS / plugin_id


def materialize_expert_resources(destination: Path, *, expert: bool = False) -> Path:
    """Copy the shipped private capabilities into a shared-resource root.

    The package ships them inside the starter expert, while the loaders still
    read device-wide ``plugins/`` and ``skills/`` directories.  Tests that
    exercise installation use this helper to copy the actual private trees.
    """

    destination = Path(destination)
    shutil.copytree(STARTER_PLUGINS, destination / "plugins", dirs_exist_ok=True)
    shutil.copytree(STARTER_SKILLS, destination / "skills", dirs_exist_ok=True)
    if expert:
        shutil.copytree(STARTER_EXPERT, destination / "agents" / STARTER_AGENT_ID, dirs_exist_ok=True)
    return destination
