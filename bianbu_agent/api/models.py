"""Global model list API backed by one immutable YAML file per model."""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from bianbu_agent.api.contracts import (
    GlobalModelCreateRequest,
    GlobalModelView,
    SuccessEnvelope,
)
from bianbu_agent.api.errors import success
from bianbu_agent.errors import ResourceNotFoundError
from bianbu_agent.models.catalog import GlobalModelCatalog, GlobalModelEntry
from bianbu_agent.models.context_profiles import discovered_profiles, is_llama_server
from bianbu_agent.models.providers import normalize_provider_configuration
from bianbu_agent.security.security_errors import classify_run_exception
from bianbu_agent.security.security_provider_policy import enforce_provider_host


router = APIRouter()


def _catalog(request: Request) -> GlobalModelCatalog:
    return request.app.state.runtime.model_configs


def _view(entry: GlobalModelEntry, current_id: str | None) -> dict[str, object]:
    return GlobalModelView(
        id=entry.id,
        provider_id=entry.provider_id,
        provider_label=entry.provider_label,
        name=entry.model,
        enabled=True,
        current=entry.id == current_id,
        configured=entry.configured,
        context_length=(
            entry.observed_model_profiles.get("max_input_tokens")
            if isinstance(entry.observed_model_profiles.get("max_input_tokens"), int)
            else None
        ),
    ).model_dump()


@router.get("/models", response_model=SuccessEnvelope)
async def model_collection(request: Request) -> JSONResponse:
    catalog = _catalog(request)
    entries = await catalog.list()
    current = await catalog.current_model()
    return success([_view(item, current.id if current else None) for item in entries])


@router.post("/models", status_code=201, response_model=SuccessEnvelope)
async def create_model(payload: GlobalModelCreateRequest, request: Request) -> JSONResponse:
    catalog = _catalog(request)
    base_url, api_key = normalize_provider_configuration(
        payload.base_url, payload.api_key
    )
    provider_label = payload.provider_label.strip() or payload.provider_id.strip()
    if not base_url or not api_key or not provider_label:
        raise HTTPException(422, detail={
            "code": "model_credentials_required",
            "message": "新增模型需要服务商名称、Base URL 和 API Key。",
        })
    enforce_provider_host(base_url)
    try:
        entry = await catalog.create(
            provider_id=payload.provider_id,
            provider_label=provider_label,
            protocol=payload.protocol,
            base_url=base_url,
            api_key=api_key,
            model=payload.name,
        )
    except ValueError as exc:
        raise HTTPException(409, detail={
            "code": "model_conflict",
            "message": str(exc),
        }) from exc
    current = await catalog.current_model()
    return success(_view(entry, current.id if current else None), status_code=201)


@router.post("/models/{model_id}/activate", response_model=SuccessEnvelope)
async def activate_model(model_id: str, request: Request) -> JSONResponse:
    try:
        entry = await _catalog(request).activate(model_id)
    except KeyError as exc:
        raise ResourceNotFoundError("model", model_id) from exc
    return success(_view(entry, entry.id))


@router.delete("/models/{model_id}", status_code=204)
async def delete_model(model_id: str, request: Request) -> Response:
    try:
        deleted = await _catalog(request).delete(model_id)
    except KeyError as exc:
        raise ResourceNotFoundError("model", model_id) from exc
    if not deleted:
        raise ResourceNotFoundError("model", model_id)
    return Response(status_code=204)


@router.get("/providers/{provider_id}/models", response_model=SuccessEnvelope)
async def discover_provider_models(provider_id: str, request: Request) -> JSONResponse:
    """List remote model names using the credentials in the add-model form."""

    base_url = request.query_params.get("base_url", "").strip()
    api_key = request.query_params.get("api_key", "").strip()
    if not base_url or not api_key:
        raise HTTPException(422, detail={
            "code": "model_credentials_required",
            "message": "发现模型需要 Base URL 和 API Key。",
        })
    enforce_provider_host(base_url)
    transport = getattr(request.app.state.runtime, "provider_model_transport", None)
    try:
        async with httpx.AsyncClient(transport=transport, timeout=5.0) as client:
            response = await client.get(
                base_url.rstrip("/") + "/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            response.raise_for_status()
            document = response.json()
            data = document.get("data") if isinstance(document, Mapping) else None
            props = None
            if isinstance(data, list) and is_llama_server(data):
                try:
                    props_response = await client.get(
                        base_url.rstrip("/").removesuffix("/v1") + "/props",
                        headers={"Authorization": f"Bearer {api_key}"},
                        timeout=1.0,
                    )
                    props_response.raise_for_status()
                    props = props_response.json()
                except (httpx.HTTPError, ValueError):
                    props = None
    except httpx.TimeoutException as exc:
        raise _discovery_error(exc, base_url, provider_id, 504) from exc
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in {401, 403}:
            raise HTTPException(502, detail={
                "code": "provider_auth_failed",
                "message": "无法获取模型列表：服务商拒绝了凭据。",
                "details": {"provider_id": provider_id, "http_status": status},
            }) from exc
        raise HTTPException(502, detail={
            "code": "provider_discovery_failed",
            "message": f"无法获取模型列表：服务商返回 HTTP {status}。",
            "details": {"provider_id": provider_id, "http_status": status},
        }) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise _discovery_error(exc, base_url, provider_id, 502) from exc
    data = document.get("data") if isinstance(document, Mapping) else None
    if not isinstance(data, list):
        hint = ""
        host = urlsplit(base_url).hostname or ""
        if host:
            hint = f"（{host}）"
        raise HTTPException(502, detail={
            "code": "provider_discovery_failed",
            "message": f"无法获取模型列表：服务商{hint}返回的不是 OpenAI 兼容响应。",
            "details": {"provider_id": provider_id},
        })
    names = sorted({
        str(item.get("id") or "").strip()
        for item in data
        if isinstance(item, Mapping) and str(item.get("id") or "").strip()
    }, key=str.casefold)
    await request.app.state.runtime.model_configs.cache_provider_model_profiles(
        provider_id, discovered_profiles(data, props), base_url=base_url,
    )
    return success([{"id": name, "name": name} for name in names])


def _discovery_error(
    exc: BaseException, base_url: str, provider_id: str, status_code: int
) -> HTTPException:
    payload = classify_run_exception(
        exc, provider_base_url=base_url, network_policy=None
    )
    return HTTPException(status_code=status_code, detail={
        "code": payload["code"],
        "message": payload["message"],
        "details": {
            **(payload.get("details") or {}),
            "provider_id": provider_id,
        },
    })


__all__ = ["router"]
