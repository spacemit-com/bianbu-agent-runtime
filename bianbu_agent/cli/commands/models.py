from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from bianbu_agent.cli.output import emit
from bianbu_agent.config import load_runtime_config
from bianbu_agent.home import AgentHome
from bianbu_agent.models.catalog import GlobalModelCatalog


def _public(entry: object) -> dict[str, object]:
    return {
        "id": entry.id,
        "provider_id": entry.provider_id,
        "provider_label": entry.provider_label,
        "model": entry.model,
        "configured": entry.configured,
    }


async def model_command(store: GlobalModelCatalog, args: argparse.Namespace) -> int:
    if args.action == "list":
        current = await store.current_model()
        value = [
            {**_public(item), "current": item.id == (current.id if current else None)}
            for item in await store.list()
        ]
    elif args.action == "create":
        value = _public(await store.create(
            provider_id=args.provider,
            provider_label=args.provider,
            base_url=args.base_url,
            api_key=args.api_key,
            model=args.model,
        ))
    elif args.action == "activate":
        value = _public(await store.activate(args.model_id))
    elif args.action == "bootstrap-chat":
        print(
            "bootstrap-chat must be invoked through the bianbu-agent command.",
            file=sys.stderr,
        )
        return 2
    elif args.action == "show":
        stored = await store.get(args.model_id)
        value = None if stored is None else _public(stored)
    else:
        value = {"deleted": await store.delete(args.model_id)}
    emit(value)
    return 0


async def chat_bootstrap_exists(store: GlobalModelCatalog) -> bool:
    return await store.current_model() is not None


def prompt_chat_bootstrap() -> tuple[str, str, str, str] | int:
    if not sys.stdin.isatty():
        print("Chat model bootstrap requires an interactive terminal.", file=sys.stderr)
        return 2
    try:
        provider_id = input("Provider ID: ").strip()
        base_url = input("OpenAI-compatible Base URL: ").strip()
        model = input("Model name: ").strip()
        api_key = getpass.getpass("API Key: ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nChat model bootstrap cancelled.", file=sys.stderr)
        return 130
    if not provider_id or not base_url or not model or not api_key:
        print("Provider ID, Base URL, model name and API Key are required.", file=sys.stderr)
        return 2
    return provider_id, base_url, model, api_key


async def inspect_chat_bootstrap(home: AgentHome) -> bool:
    store = GlobalModelCatalog(home.models_dir)
    await store.open()
    try:
        return await chat_bootstrap_exists(store)
    finally:
        await store.close()


async def persist_chat_bootstrap(
    home: AgentHome,
    values: tuple[str, str, str, str],
) -> int:
    store = GlobalModelCatalog(home.models_dir)
    await store.open()
    try:
        if await chat_bootstrap_exists(store):
            print(
                "Chat model is already configured; use the Web Console to change it.",
                file=sys.stderr,
            )
            return 1
        provider_id, base_url, model, api_key = values
        try:
            entry = await store.create(
                provider_id=provider_id,
                provider_label=provider_id,
                base_url=base_url,
                api_key=api_key,
                model=model,
            )
        except ValueError as exc:
            if "already exists" in str(exc):
                print(
                    "Chat model is already configured; use the Web Console to change it.",
                    file=sys.stderr,
                )
                return 1
            print(f"Chat model bootstrap failed: {exc}", file=sys.stderr)
            return 1
        except OSError as exc:
            print(f"Chat model bootstrap failed: {exc}", file=sys.stderr)
            return 1
    finally:
        await store.close()
    emit(_public(entry))
    return 0


def run_chat_bootstrap(args: argparse.Namespace) -> int:
    config = load_runtime_config(args.config)
    home = AgentHome(config.data_dir).prepare()
    if asyncio.run(inspect_chat_bootstrap(home)):
        print(
            "Chat model is already configured; use the Web Console to change it.",
            file=sys.stderr,
        )
        return 1
    values = prompt_chat_bootstrap()
    if isinstance(values, int):
        return values
    return asyncio.run(persist_chat_bootstrap(home, values))
