"""Global model catalog stored as one immutable YAML file per model."""

from __future__ import annotations

import asyncio
import os
import re
import stat
import tempfile
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Mapping

import yaml

from bianbu_agent.errors import ModelResolutionError
from bianbu_agent.models._record_lock import ModelRecordFileLock
from bianbu_agent.models.providers import normalize_provider_configuration


SCHEMA_VERSION = 1
_ENTRY_FIELDS = frozenset(
    {
        "schema_version",
        "id",
        "provider_id",
        "provider_label",
        "protocol",
        "base_url",
        "api_key",
        "model",
        "observed_model_profiles",
    }
)
_INDEX_FIELDS = frozenset({"schema_version", "current_model"})
_SAFE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")


@dataclass(frozen=True, slots=True)
class GlobalModelEntry:
    id: str
    provider_id: str
    provider_label: str
    protocol: str
    base_url: str
    api_key: str
    model: str
    observed_model_profiles: Mapping[str, object] = dataclass_field(
        default_factory=dict, compare=False,
    )

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "observed_model_profiles",
            dict(self.observed_model_profiles),
        )

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)


def model_id(provider_id: str, model: str) -> str:
    """Build the stable ``provider_id__model`` identity used by file and index."""

    provider = _safe_token(provider_id, "provider_id")
    name = _safe_token(model, "model")
    return f"{provider}__{name}"


class GlobalModelCatalog:
    """Read/write immutable model entries and the single current-model pointer."""

    def __init__(self, root: Path) -> None:
        candidate = Path(root).expanduser()
        if candidate.is_symlink():
            raise ValueError("model directory must not be a symbolic link")
        self.root = candidate.resolve()
        self.entries_dir = self.root / "entries"
        self.index_path = self.root / "index.yaml"
        self._lock = ModelRecordFileLock(self.root)
        self._async_lock = asyncio.Lock()
        self.capability_revision = 0
        self.capability_change_handler: Callable[[], Awaitable[None]] | None = None

    async def open(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("unsafe model directory")

    def ensure_open(self) -> None:
        """Create the private roots before a synchronous resolver reads them."""

        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("unsafe model directory")

    async def close(self) -> None:
        return None

    async def list(self) -> list[GlobalModelEntry]:
        async with self._async_lock:
            with self._lock.shared():
                return self._list_locked()

    def list_sync(self) -> list[GlobalModelEntry]:
        """List entries for synchronous resolvers on the same atomic store."""

        with self._lock.shared():
            return self._list_locked()

    async def get(self, entry_id: str) -> GlobalModelEntry | None:
        normalized = _validate_entry_id(entry_id)
        async with self._async_lock:
            with self._lock.shared():
                return self._read_locked(normalized)

    async def cache_provider_model_profiles(
        self, provider_id: str, profiles: Mapping[str, object], *, base_url: str
    ) -> None:
        """Persist discovery metadata on matching provider/model entries."""

        async with self._async_lock:
            with self._lock.exclusive():
                for entry in self._list_locked():
                    if entry.provider_id != provider_id:
                        continue
                    if entry.base_url.rstrip("/") != base_url.rstrip("/"):
                        continue
                    path = self._entry_path(entry.id)
                    payload = {
                        "schema_version": SCHEMA_VERSION,
                        "id": entry.id,
                        "provider_id": entry.provider_id,
                        "provider_label": entry.provider_label,
                        "protocol": entry.protocol,
                        "base_url": entry.base_url,
                        "api_key": entry.api_key,
                        "model": entry.model,
                        "observed_model_profiles": {
                            "models": {
                                entry.model: dict(profiles[entry.model])
                            } if isinstance(profiles.get(entry.model), Mapping) else {}
                        },
                    }
                    self._write_yaml(path, payload)
        self.capability_revision += 1
        if self.capability_change_handler is not None:
            await self.capability_change_handler()

    async def current_model(self) -> GlobalModelEntry | None:
        async with self._async_lock:
            with self._lock.shared():
                current = self._read_current_id_locked()
                return self._read_locked(current) if current else None

    async def create(
        self,
        *,
        provider_id: str,
        provider_label: str,
        base_url: str,
        api_key: str,
        model: str,
        protocol: str = "openai-compatible",
    ) -> GlobalModelEntry:
        entry = _entry(
            provider_id=provider_id,
            provider_label=provider_label,
            protocol=protocol,
            base_url=base_url,
            api_key=api_key,
            model=model,
        )
        async with self._async_lock:
            with self._lock.exclusive():
                if self._read_locked(entry.id) is not None:
                    raise ValueError(f"model already exists: {entry.id}")
                self._write_entry_locked(entry)
                if self._read_current_id_locked() is None:
                    self._write_current_locked(entry.id)
        self.capability_revision += 1
        if self.capability_change_handler is not None:
            await self.capability_change_handler()
        return entry

    async def activate(self, entry_id: str) -> GlobalModelEntry:
        normalized = _validate_entry_id(entry_id)
        async with self._async_lock:
            with self._lock.exclusive():
                entry = self._read_locked(normalized)
                if entry is None:
                    raise KeyError(normalized)
                self._write_current_locked(normalized)
        self.capability_revision += 1
        if self.capability_change_handler is not None:
            await self.capability_change_handler()
        return entry

    async def delete(self, entry_id: str) -> bool:
        """Delete one model, including the current one.

        Deleting the current model leaves the device without a selection, so
        every Expert reports ``global_model_required`` until the user picks
        another model. Refusing the delete instead would trap a device whose
        only model has a bad key.
        """
        normalized = _validate_entry_id(entry_id)
        async with self._async_lock:
            with self._lock.exclusive():
                path = self._entry_path(normalized)
                if not path.is_file() or path.is_symlink():
                    return False
                path.unlink()
                _fsync_directory(self.entries_dir)
                if self._read_current_id_locked() == normalized:
                    self._clear_current_locked()
        self.capability_revision += 1
        if self.capability_change_handler is not None:
            await self.capability_change_handler()
        return True

    def resolve_current(self) -> GlobalModelEntry:
        """Synchronous resolver entry point used from model clients."""

        with self._lock.shared():
            current = self._read_current_id_locked()
            entry = self._read_locked(current) if current else None
        if entry is None:
            raise ModelResolutionError("global_model_required")
        if not entry.configured:
            raise ModelResolutionError(f"global model is incomplete: {entry.id}")
        return entry

    def lookup(self, provider_id: str, model: str) -> GlobalModelEntry | None:
        """Return a model entry for a provider/model pair without taking locks."""

        selected_id = model_id(provider_id, model)
        path = self._entry_path(selected_id)
        if not path.is_file() or path.is_symlink():
            return None
        return self._read_path(path)

    def resolve_for(self, provider_id: str, model: str) -> GlobalModelEntry:
        """Resolve one provider/model pair from the global Model list."""

        if not provider_id or not model:
            return self.resolve_current()
        entry = self.lookup(provider_id, model)
        if entry is None or not entry.configured:
            raise ModelResolutionError(
                f"global model is unavailable: {provider_id}/{model}"
            )
        return entry

    def _list_locked(self) -> list[GlobalModelEntry]:
        if not self.entries_dir.is_dir():
            return []
        values = []
        for path in sorted(self.entries_dir.glob("*.yaml")):
            value = self._read_path(path)
            if value is not None and path.stem == value.id:
                values.append(value)
        return sorted(values, key=lambda item: item.id.casefold())

    def _read_locked(self, entry_id: str) -> GlobalModelEntry | None:
        path = self._entry_path(entry_id)
        if not path.is_file() or path.is_symlink():
            return None
        value = self._read_path(path)
        return value if value is not None and value.id == entry_id else None

    def _read_path(self, path: Path) -> GlobalModelEntry | None:
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
        except (FileNotFoundError, OSError):
            return None
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"unsafe model entry: {path}")
            with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
                descriptor = -1
                payload = yaml.safe_load(stream.read(256 * 1024 + 1))
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        required = _ENTRY_FIELDS - {"observed_model_profiles"}
        if not isinstance(payload, Mapping) or not required <= set(payload) or set(payload) - _ENTRY_FIELDS:
            raise ValueError(f"invalid model entry: {path}")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(f"unsupported model entry schema: {path}")
        return _entry(
            provider_id=payload["provider_id"],
            provider_label=payload["provider_label"],
            protocol=payload["protocol"],
            base_url=payload["base_url"],
            api_key=payload["api_key"],
            model=payload["model"],
            observed_model_profiles=payload.get("observed_model_profiles") or {},
            expected_id=payload["id"],
        )

    def _read_current_id_locked(self) -> str | None:
        if not self.index_path.is_file() or self.index_path.is_symlink():
            return None
        payload = yaml.safe_load(self.index_path.read_text(encoding="utf-8"))
        if not isinstance(payload, Mapping) or set(payload) != _INDEX_FIELDS:
            raise ValueError("invalid model index")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("unsupported model index schema")
        current = payload.get("current_model")
        return _validate_entry_id(current) if current is not None else None

    def _write_entry_locked(self, entry: GlobalModelEntry) -> None:
        self.entries_dir.mkdir(parents=True, exist_ok=True)
        path = self._entry_path(entry.id)
        if path.exists() or path.is_symlink():
            raise ValueError(f"model already exists: {entry.id}")
        self._write_yaml(path, {
            "schema_version": SCHEMA_VERSION,
            "id": entry.id,
            "provider_id": entry.provider_id,
            "provider_label": entry.provider_label,
            "protocol": entry.protocol,
            "base_url": entry.base_url,
            "api_key": entry.api_key,
            "model": entry.model,
            **({"observed_model_profiles": dict(entry.observed_model_profiles)}
               if entry.observed_model_profiles else {}),
        })

    def _clear_current_locked(self) -> None:
        """Drop the selection pointer; a missing index means "nothing chosen"."""

        if self.index_path.is_file() and not self.index_path.is_symlink():
            self.index_path.unlink()
            _fsync_directory(self.index_path.parent)

    def _write_current_locked(self, entry_id: str) -> None:
        self._write_yaml(self.index_path, {
            "schema_version": SCHEMA_VERSION,
            "current_model": entry_id,
        })

    def _write_yaml(self, path: Path, payload: Mapping[str, object]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent,
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                yaml.safe_dump(dict(payload), stream, allow_unicode=True, sort_keys=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
            _fsync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)

    def _entry_path(self, entry_id: str) -> Path:
        return self.entries_dir / f"{entry_id}.yaml"


def _entry(
    *,
    provider_id: str,
    provider_label: str,
    protocol: str,
    base_url: str,
    api_key: str,
    model: str,
    observed_model_profiles: Mapping[str, object] | None = None,
    expected_id: str | None = None,
) -> GlobalModelEntry:
    normalized_base, normalized_key = normalize_provider_configuration(base_url, api_key)
    entry = GlobalModelEntry(
        id=model_id(str(provider_id), str(model)),
        provider_id=str(provider_id).strip(),
        provider_label=str(provider_label).strip() or str(provider_id).strip(),
        protocol=str(protocol).strip() or "openai-compatible",
        base_url=normalized_base,
        api_key=normalized_key,
        model=str(model).strip(),
        observed_model_profiles=dict(observed_model_profiles or {}),
    )
    if expected_id is not None and expected_id != entry.id:
        raise ValueError("model entry id does not match provider_id and model")
    return entry


def _safe_token(value: object, field: str) -> str:
    raw = str(value).strip().lower()
    normalized = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-.")
    if not normalized or _SAFE_TOKEN.fullmatch(normalized) is None:
        raise ValueError(f"{field} cannot form a safe model id")
    return normalized


def _validate_entry_id(value: object) -> str:
    normalized = str(value or "").strip()
    if not normalized or "__" not in normalized or _SAFE_TOKEN.fullmatch(normalized) is None:
        raise ValueError(f"invalid model id: {value!r}")
    return normalized


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


__all__ = ["GlobalModelCatalog", "GlobalModelEntry", "model_id"]
