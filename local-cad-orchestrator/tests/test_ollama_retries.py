"""Ollama timeout retry helper."""

from __future__ import annotations

import httpx

from cad_orchestrator.app.agent import _max_tool_rounds, _post_chat_with_retries


class _FakeClient:
    def __init__(self, outcomes: list[Exception | httpx.Response]) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    def post(self, url: str, json=None):  # noqa: A003
        self.calls += 1
        item = self.outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_post_chat_retries_on_timeout_then_succeeds(monkeypatch):
    monkeypatch.setenv("OLLAMA_TIMEOUT_RETRIES", "4")
    monkeypatch.setattr("cad_orchestrator.app.agent.time.sleep", lambda _s: None)
    ok = httpx.Response(200, json={"message": {"role": "assistant", "content": "hi"}})
    client = _FakeClient([httpx.ReadTimeout("t1"), httpx.ReadTimeout("t2"), ok])
    events: list[dict] = []
    resp = _post_chat_with_retries(
        client,  # type: ignore[arg-type]
        "http://example/api/chat",
        {"model": "x"},
        timeout=httpx.Timeout(1.0),
        is_cancelled=lambda: False,
        emit=events.append,
    )
    assert resp.status_code == 200
    assert client.calls == 3
    assert sum(1 for e in events if e.get("type") == "timeout") == 2


def test_post_chat_exhausted_retries_raises(monkeypatch):
    monkeypatch.setenv("OLLAMA_TIMEOUT_RETRIES", "2")
    monkeypatch.setattr("cad_orchestrator.app.agent.time.sleep", lambda _s: None)
    client = _FakeClient([httpx.ReadTimeout("t1"), httpx.ReadTimeout("t2")])
    try:
        _post_chat_with_retries(
            client,  # type: ignore[arg-type]
            "http://example/api/chat",
            {"model": "x"},
            timeout=httpx.Timeout(1.0),
            is_cancelled=lambda: False,
            emit=lambda _e: None,
        )
        raised = False
    except httpx.ReadTimeout:
        raised = True
    assert raised
    assert client.calls == 2


def test_max_tool_rounds_unlimited_by_default(monkeypatch):
    monkeypatch.delenv("OLLAMA_MAX_TOOL_ROUNDS", raising=False)
    assert _max_tool_rounds() == 0
    assert _max_tool_rounds(None) == 0
    monkeypatch.setenv("OLLAMA_MAX_TOOL_ROUNDS", "24")
    assert _max_tool_rounds() == 24
    assert _max_tool_rounds(0) == 0
    assert _max_tool_rounds(12) == 12
