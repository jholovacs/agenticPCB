"""Project-scoped chat history + context compaction."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx

from cad_orchestrator.config import load_config
from cad_orchestrator.projects.manager import get_active_project, get_project

CHAT_JSON = "chat_history.json"
CHAT_JSONL = "chat.jsonl"
DEFAULT_CONTEXT_WINDOW = 32768
COMPACTION_THRESHOLD = 0.80


def _docs_dir(project_name: str | None = None) -> Path | None:
    if project_name:
        from cad_orchestrator.projects.manager import get_project

        info = get_project(project_name)
        if not info.get("ok"):
            return None
        d = Path(info["paths"]["docs"])
    else:
        active = get_active_project()
        if not active.get("ok"):
            return None
        d = Path(active["paths"]["docs"])
    d.mkdir(parents=True, exist_ok=True)
    return d


def chat_paths(project_name: str | None = None) -> dict[str, str] | None:
    docs = _docs_dir(project_name)
    if docs is None:
        return None
    return {
        "docs": str(docs),
        "history": str(docs / CHAT_JSON),
        "transcript": str(docs / CHAT_JSONL),
    }


def load_transcript_display(project_name: str | None = None) -> list[dict[str, Any]]:
    """User/assistant lines from chat.jsonl (fallback when chat_history is empty)."""
    docs = _docs_dir(project_name)
    if docs is None:
        return []
    path = docs / CHAT_JSONL
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            role = row.get("role")
            content = row.get("content")
            if role in {"user", "assistant"} and content:
                out.append({"role": role, "content": str(content)})
    except Exception:
        return out
    return out


def load_chat(project_name: str | None = None) -> dict[str, Any]:
    docs = _docs_dir(project_name)
    if docs is None:
        return {
            "ok": False,
            "messages": [],
            "summary": "",
            "display_history": [],
            "project": None,
            "errors": ["no active project"],
        }
    slug = None
    try:
        got = get_project(project_name) if project_name else get_active_project()
        if got.get("ok"):
            slug = got["project"]["slug"]
    except Exception:
        slug = project_name

    path = docs / CHAT_JSON
    if not path.exists():
        data = {
            "ok": True,
            "messages": [],
            "summary": "",
            "path": str(path),
            "updated_at": None,
            "project": slug,
        }
        data["display_history"] = load_transcript_display(project_name or slug)
        # Synthesize messages from transcript so the agent can also reload context
        if data["display_history"] and not data["messages"]:
            data["messages"] = list(data["display_history"])
        return data
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "messages": [],
            "summary": "",
            "display_history": load_transcript_display(project_name or slug),
            "errors": [f"corrupt chat history: {exc}"],
            "path": str(path),
            "project": slug,
        }
    messages = raw.get("messages") or []
    if not isinstance(messages, list):
        messages = []
    data = {
        "ok": True,
        "messages": messages,
        "summary": raw.get("summary") or "",
        "compacted_at": raw.get("compacted_at"),
        "updated_at": raw.get("updated_at"),
        "path": str(path),
        "project": slug,
    }
    display = [
        m
        for m in messages
        if m.get("role") in {"user", "assistant"} and m.get("content")
    ]
    if not display:
        display = load_transcript_display(project_name or slug)
        if display and not messages:
            data["messages"] = list(display)
    data["display_history"] = display
    return data


def save_chat(
    messages: list[dict[str, Any]],
    *,
    summary: str = "",
    compacted_at: float | None = None,
    project_name: str | None = None,
) -> dict[str, Any]:
    docs = _docs_dir(project_name)
    if docs is None:
        return {"ok": False, "errors": ["no active project"]}
    path = docs / CHAT_JSON
    # Preserve prior compacted_at if not updating
    prior = load_chat(project_name)
    if compacted_at is None and prior.get("ok"):
        compacted_at = prior.get("compacted_at")
    if not summary and prior.get("ok"):
        summary = prior.get("summary") or ""
    payload = {
        "messages": messages,
        "summary": summary or "",
        "updated_at": time.time(),
        "compacted_at": compacted_at,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return {"ok": True, "path": str(path), "message_count": len(messages)}


def append_transcript(
    role: str,
    content: str,
    *,
    meta: dict[str, Any] | None = None,
    project_name: str | None = None,
) -> None:
    """Append one line to docs/chat.jsonl (full audit; never compacted away)."""
    docs = _docs_dir(project_name)
    if docs is None:
        return
    line = {
        "ts": time.time(),
        "role": role,
        "content": content,
        "meta": meta or {},
    }
    with (docs / CHAT_JSONL).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")


def estimate_tokens(messages: list[dict[str, Any]], system: str = "") -> int:
    """Rough token estimate (~4 chars/token) including tool JSON."""
    total = len(system)
    for m in messages:
        total += len(str(m.get("content") or ""))
        for tc in m.get("tool_calls") or []:
            total += len(json.dumps(tc))
        if m.get("role") == "tool":
            total += len(str(m.get("tool_name") or m.get("name") or ""))
    return max(1, total // 4)


def get_context_window(model: str | None = None) -> int:
    cfg = load_config()
    name = model or ""
    try:
        with httpx.Client(timeout=10.0) as client:
            payload: dict[str, Any] = {"name": name} if name else {}
            if not name:
                return DEFAULT_CONTEXT_WINDOW
            r = client.post(f"{cfg.ollama_host.rstrip('/')}/api/show", json=payload)
            if r.status_code == 200:
                data = r.json()
                mi = data.get("model_info") or {}
                if isinstance(mi, dict):
                    for k, v in mi.items():
                        if "context_length" in str(k).lower() and isinstance(v, (int, float)):
                            return int(v)
                details = data.get("details") or {}
                if isinstance(details, dict):
                    for k, v in details.items():
                        if "context" in str(k).lower() and isinstance(v, (int, float)):
                            return int(v)
    except Exception:
        pass
    return DEFAULT_CONTEXT_WINDOW


def messages_for_llm(persisted: dict[str, Any]) -> list[dict[str, Any]]:
    """Build message list (no root system prompt) from saved history + summary."""
    out: list[dict[str, Any]] = []
    summary = (persisted.get("summary") or "").strip()
    if summary:
        out.append(
            {
                "role": "system",
                "content": (
                    "Earlier conversation summary (compacted; retain constraints and design decisions):\n"
                    + summary
                ),
            }
        )
    for m in persisted.get("messages") or []:
        role = m.get("role")
        if role not in {"user", "assistant", "system", "tool"}:
            continue
        content = m.get("content")
        tool_calls = m.get("tool_calls")
        if role == "assistant" and not content and not tool_calls:
            continue
        msg: dict[str, Any] = {"role": role}
        if content is not None:
            msg["content"] = content
        if tool_calls:
            msg["tool_calls"] = tool_calls
        if role == "tool":
            if m.get("tool_name"):
                msg["tool_name"] = m["tool_name"]
            elif m.get("name"):
                msg["tool_name"] = m["name"]
        out.append(msg)
    return out


def persistable_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip ephemeral fields; keep roles the LLM needs on reload."""
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role not in {"user", "assistant", "system", "tool"}:
            continue
        # Skip the compaction summary system msg — stored separately as summary
        content = m.get("content")
        if role == "system" and content and str(content).startswith("Earlier conversation summary"):
            continue
        entry: dict[str, Any] = {"role": role}
        if content is not None:
            entry["content"] = content
        if m.get("tool_calls"):
            entry["tool_calls"] = m["tool_calls"]
        if role == "tool":
            if m.get("tool_name"):
                entry["tool_name"] = m["tool_name"]
            elif m.get("name"):
                entry["tool_name"] = m["name"]
        out.append(entry)
    return out


def maybe_compact(
    messages: list[dict[str, Any]],
    *,
    system: str,
    model: str | None = None,
    threshold: float = COMPACTION_THRESHOLD,
    keep_recent: int = 8,
) -> tuple[list[dict[str, Any]], str, bool, dict[str, Any]]:
    """
    If estimated tokens >= threshold * context_window, summarize older turns.

    Returns (new_messages, new_or_merged_summary_fragment, did_compact, info).
    """
    ctx = get_context_window(model)
    est = estimate_tokens(messages, system=system)
    info: dict[str, Any] = {
        "estimated_tokens": est,
        "context_window": ctx,
        "threshold": threshold,
        "usage_ratio": round(est / max(ctx, 1), 4),
    }
    if est < threshold * ctx:
        return messages, "", False, info

    if len(messages) <= 2:
        return messages, "", False, info

    keep_n = min(keep_recent, max(2, len(messages) - 2))
    older = messages[:-keep_n]
    keep = messages[-keep_n:]
    if not older:
        return messages, "", False, info

    transcript = _messages_to_transcript(older)
    summary = _summarize_with_ollama(transcript, model=model)
    info["compacted"] = True
    info["older_messages"] = len(older)
    info["kept_messages"] = len(keep)
    info["summary_chars"] = len(summary)
    return keep, summary, True, info


def merge_summary(existing: str, fragment: str) -> str:
    existing = (existing or "").strip()
    fragment = (fragment or "").strip()
    if not existing:
        return fragment
    if not fragment:
        return existing
    return existing + "\n\n---\n\n" + fragment


def _messages_to_transcript(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for m in messages:
        role = m.get("role", "?")
        content = m.get("content") or ""
        if m.get("tool_calls"):
            names = []
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                names.append(fn.get("name") or "?")
            content = (content or "") + f" [tools: {', '.join(names)}]"
        if role == "tool":
            tname = m.get("tool_name") or m.get("name") or "?"
            content = f"({tname}) {str(content)[:2000]}"
        parts.append(f"{role.upper()}: {str(content)[:4000]}")
    return "\n\n".join(parts)[:60000]


def _summarize_with_ollama(transcript: str, *, model: str | None = None) -> str:
    cfg = load_config()
    chat_model = model
    if not chat_model:
        chat_model = "qwen2.5:72b"
    prompt = (
        "Summarize this CAD/ECAD agent conversation for future context. Preserve:\n"
        "- Active project name and goals\n"
        "- Design decisions, part numbers, pinouts, electrical limits\n"
        "- Files created/modified and their paths\n"
        "- Specs fetched from the internet (part numbers, key ratings)\n"
        "- Open issues / next steps\n"
        "- Failed approaches to avoid repeating\n"
        "Be dense and factual. No fluff.\n\n"
        f"TRANSCRIPT:\n{transcript}"
    )
    try:
        with httpx.Client(timeout=300.0) as client:
            r = client.post(
                f"{cfg.ollama_host.rstrip('/')}/api/chat",
                json={
                    "model": chat_model,
                    "stream": False,
                    "messages": [
                        {
                            "role": "system",
                            "content": "You compress engineering chat history into durable project memory.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    "options": {"temperature": 0.2},
                },
            )
            r.raise_for_status()
            data = r.json()
            return (data.get("message") or {}).get("content") or transcript[:2000]
    except Exception as exc:  # noqa: BLE001
        return f"(compaction fallback) Earlier work truncated. Error: {exc}\n\n" + transcript[:3000]
