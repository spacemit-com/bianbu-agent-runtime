from types import SimpleNamespace

import pytest

from bianbu_agent.runs.manager import _missing_document_source


class Store:
    def __init__(self, events=()):
        self.events = events

    async def read_session_events(self, session_id):
        assert session_id == "current"
        return self.events


@pytest.mark.asyncio
async def test_worker_store_without_history_requests_source():
    from bianbu_agent.security.runtime_process.worker import MemoryRunStore
    assert await _missing_document_source("总结这份文档的三个重点。", session_id="current", run_id="run", store=MemoryRunStore())


@pytest.mark.asyncio
async def test_new_session_does_not_invent_document_source():
    event = SimpleNamespace(type="user/message", run_id="run", data={"attachments": []})
    assert await _missing_document_source("总结这份文档的三个重点。", session_id="current", run_id="run", store=Store([event]))


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["总结 /tmp/report.txt", "总结这份文档：这是正文", "查找上次会话的截图", "查看当前音量。"])
async def test_explicit_sources_and_other_tasks_are_not_blocked(text):
    assert not await _missing_document_source(text, session_id="current", run_id="run", store=Store())


@pytest.mark.asyncio
async def test_current_attachments_and_existing_session_are_preserved():
    prompt = [SimpleNamespace(content="总结这份文档的三个重点。", attachments=["attachment"])]
    assert not await _missing_document_source(prompt, session_id="current", run_id="run", store=Store())
    previous = SimpleNamespace(type="user/message", run_id="previous", data={"attachments": ["attachment"]})
    assert not await _missing_document_source("总结这份文档。", session_id="current", run_id="run", store=Store([previous]))


@pytest.mark.asyncio
@pytest.mark.parametrize("content,missing", [
    ("你好", True),
    ("总结这份文档的三个重点。", True),
    ("文档路径 /tmp/report.pdf", False),
    ("文档正文：这里是需要总结的材料。", False),
])
async def test_prior_request_is_not_automatically_a_document(content, missing):
    previous = SimpleNamespace(type="user/message", run_id="previous", data={"content": content})
    assert await _missing_document_source("总结这份文档。", session_id="current", run_id="run", store=Store([previous])) is missing
