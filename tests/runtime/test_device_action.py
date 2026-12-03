from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bianbu_agent.runs.device_action import REBOOT_TOOL, accepted_reboot_message


def accepted_payload():
    return json.dumps({
        "ok": True,
        "message": "accepted",
        "detail": json.dumps({
            "device_action": "reboot", "status": "accepted", "expected_disconnect": True,
        }),
    })


@pytest.mark.parametrize("content", ["EOFError", "{}", "null", '{"ok":true}',
                                      '{"ok":false,"detail":{}}'])
def test_acceptance_requires_structured_success(content):
    assert accepted_reboot_message(REBOOT_TOOL, content) is None


def test_acceptance_requires_exact_tool_and_receipt():
    assert accepted_reboot_message(REBOOT_TOOL, accepted_payload())
    assert accepted_reboot_message("other/reboot", accepted_payload()) is None
    assert accepted_reboot_message(REBOOT_TOOL, json.dumps({"result": accepted_payload()}))
    payload = json.loads(accepted_payload())
    payload["ok"] = False
    assert accepted_reboot_message(REBOOT_TOOL, json.dumps(payload)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_reboot_receipt_survives_worker_eof(monkeypatch, accepted):
    from bianbu_agent.security.runtime_process.supervisor import ControlRunManager
    from bianbu_agent.server import maintenance

    monkeypatch.setattr(maintenance, "upgrade_snapshot", AsyncMock(return_value={"maintenance": False}))
    store = SimpleNamespace(start=AsyncMock(), append=AsyncMock(), finish=AsyncMock(),
                            flush_session=AsyncMock(), get=AsyncMock(return_value=None),
                            list=AsyncMock(return_value=[]))
    finished = asyncio.Event()

    async def run_start(payload, on_event):
        await on_event({"type": "run.event", "event": {
            "kind": "tool_end", "payload": {
                "name": REBOOT_TOOL, "status": "success" if accepted else "error",
                "result": accepted_payload() if accepted else '{"ok":false}',
            },
        }})
        finished.set()
        raise EOFError

    supervisor = SimpleNamespace(ready=True, start=AsyncMock(), memory_limit_reason=lambda: None,
                                 client=SimpleNamespace(run_start=run_start))
    manager = ControlRunManager(store, supervisor)
    handle = await manager.run("session", "重启电脑", request_id="reboot-run")
    result = await handle.wait()
    await finished.wait()
    await asyncio.sleep(0)
    assert result.status == ("completed" if accepted else "failed")
    if accepted:
        assert result.error is None
        assert "重启指令已发送" in result.content
        assert result.metadata["action_status"] == "accepted"
        store.finish.assert_awaited_once()
        store.flush_session.assert_awaited()
    else:
        assert result.error.code == "worker_rpc_error"
    await manager.close()


def test_previous_reboot_receipt_recovers_as_terminal():
    from bianbu_agent.runs.contracts import decode_result
    from bianbu_agent.sessions.input import _TERMINAL

    result = decode_result({
        "request_id": "reboot-run", "status": "succeeded",
        "metadata": {"device_action": "reboot", "action_status": "accepted"},
    })
    assert result.status == "completed"
    assert result.status in _TERMINAL
