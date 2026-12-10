"""Project chat persistence + compaction helpers."""

from __future__ import annotations

from cad_orchestrator.app.memory import (
    COMPACTION_THRESHOLD,
    estimate_tokens,
    maybe_compact,
    merge_summary,
    persistable_history,
)


def test_estimate_tokens_grows_with_content() -> None:
    small = estimate_tokens([{"role": "user", "content": "hi"}])
    big = estimate_tokens([{"role": "user", "content": "x" * 4000}])
    assert big > small


def test_persistable_strips_summary_system() -> None:
    msgs = [
        {
            "role": "system",
            "content": "Earlier conversation summary (compacted; retain constraints and design decisions):\nfoo",
        },
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
        {"role": "tool", "tool_name": "web_search", "content": "{}"},
    ]
    out = persistable_history(msgs)
    assert all(m["role"] != "system" for m in out)
    assert out[0]["role"] == "user"
    assert out[-1]["tool_name"] == "web_search"


def test_maybe_compact_at_threshold(monkeypatch) -> None:
    monkeypatch.setattr(
        "cad_orchestrator.app.memory.get_context_window",
        lambda model=None: 1000,
    )
    monkeypatch.setattr(
        "cad_orchestrator.app.memory._summarize_with_ollama",
        lambda transcript, model=None: "SUMMARY",
    )
    # ~4 chars/token → need > 800 tokens → > 3200 chars under system=""
    messages = [
        {"role": "user", "content": ("turn " + str(i) + " ") * 200}
        for i in range(12)
    ]
    est = estimate_tokens(messages, system="")
    assert est >= COMPACTION_THRESHOLD * 1000
    kept, summary, did, info = maybe_compact(messages, system="", model="dummy")
    assert did is True
    assert summary == "SUMMARY"
    assert len(kept) < len(messages)
    assert info["usage_ratio"] >= COMPACTION_THRESHOLD


def test_merge_summary() -> None:
    assert merge_summary("a", "b") == "a\n\n---\n\nb"
    assert merge_summary("", "b") == "b"
