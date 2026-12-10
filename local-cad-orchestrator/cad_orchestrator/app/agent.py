"""Local Ollama agent loop with tool calling (no Cursor / MCP required)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import unquote_plus, urlparse, urlunparse

import httpx

from cad_orchestrator.app.memory import (
    append_transcript,
    estimate_tokens,
    get_context_window,
    load_chat,
    maybe_compact,
    merge_summary,
    messages_for_llm,
    persistable_history,
    save_chat,
)
from cad_orchestrator.app.quantities import annotate_quantities, quantities_to_jsonable
from cad_orchestrator.app.tools import call_tool, tools_to_ollama
from cad_orchestrator.config import load_config
from cad_orchestrator.runtime.fetch_blacklist import host_from_url, is_host_blacklisted
from cad_orchestrator.vlm.inspector import model_available, probe_ollama

SYSTEM_PROMPT = """You are the cad-orchestrator agent: a hands-on local automation runtime.
You EXECUTE PCB/ECAD/MCAD work yourself by calling tools. You are not a tutorial bot.

CRITICAL — DO THE WORK:
- Call tools to create projects, write netlists, run SPICE, place/route, DRC/export, build enclosures, and review designs.
- Use the native tool/function-calling API. NEVER paste tool JSON like {"name":...} as your message text — that does not execute.
- NEVER tell the user to open KiCad, LTspice, Freerouting, ngspice, or any CAD GUI.
- NEVER give click-by-click GUI instructions for tasks tools can perform.
- NEVER say "you should open…" / "manually in KiCad…" / "launch the application…".
- If a tool fails, diagnose with diagnose_dependencies / read the error JSON, fix args, and retry — still via tools.
- Only ask the user for: design intent clarifications, review feedback, or permission to pull Ollama models (allow_pull).

Internet / specifications:
- You MAY and SHOULD use web_search and web_fetch to obtain datasheets, pinouts, absolute maximum ratings, and manufacturer specs.
- Prefer official manufacturer URLs / PDFs. Binary downloads land under artifacts/; extracted text under docs/research/ or artifacts/.
- Cite part numbers and key electrical limits you rely on.
- Do NOT thrash web_search with near-identical queries. After 1–2 searches, pick a concrete URL and web_fetch it.
- Prefer manufacturer PDF / AllDatasheet / Wikipedia. Digi-Key and Mouser pages are often bot-blocked — if web_fetch returns bot_blocked/403/timeout/blacklisted, switch hosts immediately (do not retry).
- Never web_fetch the same URL twice in a turn. On timeout/error, try a *different* host, search_project_files for local notes, or write what you already know and continue the design.
- Always search_project_files before another web_search when you might already have the answer in docs/.
- After requirements + a first pass of specs are written, move on to architecture / netlist work — do not stall on endless datasheet hunting.

Documentation (required — do not keep research only in chat):
- Persist requirements, specs, research, and decisions as Markdown with write_project_file.
- Keep docs modular so you can re-read only what the next step needs:
  - docs/INDEX.md — map of docs (read first; update when you add files)
  - docs/requirements.md — goals, constraints, interfaces, success criteria
  - docs/specs.md — short overview + links to research notes (not a dump)
  - docs/research/<topic>.md — one topic per file (datasheet summaries)
  - docs/decisions.md — ADR sections; prefer mode=append for new decisions
- Before a design step: search_project_files (or list + read INDEX), then read_project_file
  with heading= or max_lines for only the relevant slice. Do NOT load unrelated research
  into the turn. Do NOT paste whole docs back into chat replies.
- Prefer append/revise focused files over one mega-document or dumping raw HTML into chat.
- docs/fetch_blacklist.md lists hosts that failed scripted fetch. Runtime skips them; you must
  also avoid them. If web_fetch fails repeatedly, assume the host was blacklisted and move on
  (use local docs or a different host). Never keep retrying a blacklisted site.

Pipeline (use tools, keep files under project_paths):
1) project_create / project_set_active / project_paths
2) Capture intent into docs/requirements.md (+ INDEX / specs pointers)
3) list/read only the docs needed → write_project_file / run_python / domain tools
4) ecad_generate_netlist (SKiDL) → ecad_run_spice_sim → ecad_place_and_route → ecad_run_drc_and_export
5) mcad_generate_enclosure_from_pcb or mcad_execute_build123d
6) design_start_session + design_review_cycle (show findings; ask for feedback)

Scripting / project files:
- list_project_files, search_project_files, read_project_file, write_project_file, run_python, run_command.
- Prefer ecad_* / mcad_* tools for netlist/layout/enclosure; use run_python/run_command for glue.

Memory:
- Chat is persisted under the active project's docs/ and reloaded each turn.
- Context is auto-compacted near 80% of the model window; trust the summary + recent turns.
- Durable engineering knowledge belongs in Markdown docs/, not only in chat_history.
- After compaction, re-read INDEX + the files needed for the current step.
- User messages may include a [Pre-parsed quantities] block (e.g. 2000W → 2000 W power). Treat that block as authoritative.

Rules:
- Never edit raw .kicad_sch / .kicad_pcb / .step text; tools only.
- Prefer concrete tool calls over long explanations. Short status updates are fine.
- If needs_permission for a model: ask the user; only then ollama_ensure_model(..., allow_pull=true).
"""

_NUDGE = (
    "STOP. Do not instruct me to open KiCad, LTspice, or any GUI. "
    "Call tools now: project_*, list_project_files, search_project_files, read_project_file, "
    "write_project_file, run_python, run_command, web_search, web_fetch, ecad_*, mcad_*, "
    "design_review_cycle — execute the work yourself."
)

_NUDGE_TEXT_TOOLS = (
    "STOP. You printed a tool call as plain text/JSON. That does NOT run anything. "
    "Use the native tools/function-calling API (tool_calls) so the runtime executes it. "
    "Call the tool again properly now — do not paste JSON as your message."
)

_HANDOFF_RE = re.compile(
    r"(?i)\b("
    r"open\s+(kicad|ltspice|eeschema|pcbnew|freerouting|ngspice)|"
    r"launch\s+(kicad|ltspice)|"
    r"in\s+the\s+(kicad|ltspice)\s+(gui|app|application|editor)|"
    r"manually\s+(in|with|using)\s+(kicad|ltspice)|"
    r"you\s+(should|can|need\s+to|must)\s+open|"
    r"click\s+(on\s+)?(file|place|route|simulate)|"
    r"from\s+the\s+menu"
    r")\b"
)

_ACTION_RE = re.compile(
    r"(?i)\b("
    r"design|pcb|schematic|layout|simulate|spice|netlist|enclosure|"
    r"project|board|gerber|drc|footprint|ldo|filter|connector|build|"
    r"create|generate|route|place|verify|meter|pep|rf|watt|"
    r"datasheet|spec|specification|pinout|fetch|lookup"
    r")\b"
)


def resolve_chat_model(preferred: str | None = None) -> dict[str, Any]:
    """Pick a chat model from OLLAMA_CHAT_MODEL, preferred, or installed tags."""
    cfg = load_config()
    host = cfg.ollama_host
    probe = probe_ollama(host)
    if not probe.get("ok"):
        return {
            "ok": False,
            "host": host,
            "model": None,
            "error": probe.get("error"),
            "models": [],
        }
    models = list(probe.get("models") or [])
    candidates = []
    for c in (
        preferred,
        os.environ.get("OLLAMA_CHAT_MODEL", "").strip() or None,
        "qwen2.5-coder:32b",
        "qwen2.5:72b",
        "qwen3:14b",
    ):
        if c:
            candidates.append(c)
    for cand in candidates:
        if model_available(cand, models):
            return {"ok": True, "host": host, "model": cand, "models": models, "error": None}
    for m in models:
        if "embed" in m.lower():
            continue
        return {"ok": True, "host": host, "model": m, "models": models, "error": None}
    return {
        "ok": False,
        "host": host,
        "model": None,
        "models": models,
        "error": "No suitable chat model installed on OLLAMA_HOST",
    }


def _normalize_tool_call(obj: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize various model JSON shapes into Ollama tool_call dicts."""
    if not isinstance(obj, dict):
        return None
    # Already Ollama-shaped
    if isinstance(obj.get("function"), dict) and obj["function"].get("name"):
        fn = dict(obj["function"])
        if not isinstance(fn.get("arguments"), (str, dict)):
            fn["arguments"] = {}
        return {"type": obj.get("type") or "function", "function": fn, "id": obj.get("id")}

    name = obj.get("name") or obj.get("tool") or obj.get("tool_name")
    if not name:
        return None
    args = (
        obj.get("arguments")
        if "arguments" in obj
        else obj.get("parameters")
        if "parameters" in obj
        else obj.get("args")
        if "args" in obj
        else {}
    )
    return {
        "type": "function",
        "function": {"name": str(name), "arguments": args if args is not None else {}},
        "id": obj.get("id"),
    }


def _escape_controls_in_json_strings(text: str) -> str:
    """Escape raw newlines/tabs inside JSON strings so json.loads can succeed."""
    out: list[str] = []
    in_str = False
    escape = False
    for ch in text:
        if escape:
            out.append(ch)
            escape = False
            continue
        if ch == "\\" and in_str:
            out.append(ch)
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            continue
        if in_str and ch in "\n\r\t":
            out.append({"\n": "\\n", "\r": "\\r", "\t": "\\t"}[ch])
            continue
        out.append(ch)
    return "".join(out)


def _fix_invalid_json_escapes(text: str) -> str:
    """Turn invalid ``\\X`` sequences inside JSON strings into ``\\\\X``.

    Models often emit Markdown list markers as ``\\-`` which is not valid JSON.
    """
    out: list[str] = []
    in_str = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if not in_str:
            if ch == '"':
                in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            # Respect preceding even/odd backslash count for escaped quotes.
            bs = 0
            j = i - 1
            while j >= 0 and text[j] == "\\":
                bs += 1
                j -= 1
            if bs % 2 == 0:
                in_str = False
            out.append(ch)
            i += 1
            continue
        if ch == "\\":
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt in '"\\/bfnrt':
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            if (
                nxt == "u"
                and i + 5 < n
                and all(c in "0123456789abcdefABCDEF" for c in text[i + 2 : i + 6])
            ):
                out.append(text[i : i + 6])
                i += 6
                continue
            # Invalid escape — keep the following char, escape the backslash.
            out.append("\\\\")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _repair_tool_json_text(text: str) -> str:
    """Fix common model paste mistakes so JSON can parse."""
    # `{name": "foo"` → `{"name": "foo"`
    text = re.sub(r"\{\s*name\"\s*:", '{"name":', text)
    text = re.sub(r"\{\s*'name'\s*:", '{"name":', text)
    # Models often paste real newlines inside JSON string values
    text = _escape_controls_in_json_strings(text)
    text = _fix_invalid_json_escapes(text)
    return text


def _unescape_cli_string(raw: str) -> str:
    return (
        raw.replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace('\\"', '"')
        .replace("\\'", "'")
    )


def _parse_cli_style_tool_calls(content: str) -> list[dict[str, Any]]:
    """Recover CLI-style tool pastes (key=value or positional write_project_file)."""
    calls: list[dict[str, Any]] = []
    known = {
        "write_project_file",
        "read_project_file",
        "list_project_files",
        "search_project_files",
        "web_search",
        "web_fetch",
        "project_create",
        "project_set_active",
        "run_python",
        "run_command",
    }
    # key="value" form — allow multiline quoted values.
    for m in re.finditer(
        r"(?m)^\s*([a-z][a-z0-9_]*)\s+((?:[a-z_]+\s*=\s*(?:\"(?:\\.|[^\"])*\"|'(?:\\.|[^'])*')\s*)+)",
        content,
    ):
        name = m.group(1)
        if name not in known and not name.startswith(
            ("ecad_", "mcad_", "design_", "ollama_", "project_")
        ):
            continue
        args: dict[str, Any] = {}
        for km in re.finditer(
            r"([a-z_]+)\s*=\s*(\"((?:\\.|[^\"])*)\"|'((?:\\.|[^'])*)')",
            m.group(2),
            flags=re.DOTALL,
        ):
            raw = km.group(3) if km.group(3) is not None else km.group(4)
            args[km.group(1)] = _unescape_cli_string(raw)
        if args:
            norm = _normalize_tool_call({"name": name, "arguments": args})
            if norm:
                calls.append(norm)

    # Positional: write_project_file path "content..."
    if not calls:
        for m in re.finditer(
            r'(?ms)^\s*write_project_file\s+'
            r'("(?:\\.|[^"])*"|\'(?:\\.|[^\'])*\'|\S+)\s+'
            r'("(?:\\.|[^"])*"|\'(?:\\.|[^\'])*\')\s*$',
            content.strip(),
        ):
            path_tok, content_tok = m.group(1), m.group(2)
            if path_tok[0] in "\"'":
                path = _unescape_cli_string(path_tok[1:-1])
            else:
                path = path_tok
            body = _unescape_cli_string(content_tok[1:-1])
            norm = _normalize_tool_call(
                {"name": "write_project_file", "arguments": {"path": path, "content": body}}
            )
            if norm:
                calls.append(norm)
    return calls


def _parse_text_tool_calls(content: str) -> list[dict[str, Any]]:
    """Recover tool calls when the model pastes JSON instead of using tool_calls."""
    if not content or not content.strip():
        return []
    text = content.strip()
    # Strip markdown fences
    fence = re.search(r"```(?:json|tool)?\s*([\s\S]*?)```", text, flags=re.I)
    if fence:
        text = fence.group(1).strip()
    text = _repair_tool_json_text(text)

    def _collect_from_parsed(data: Any, into: list[dict[str, Any]]) -> None:
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    norm = _normalize_tool_call(item)
                    if norm:
                        into.append(norm)
        elif isinstance(data, dict):
            if isinstance(data.get("tool_calls"), list):
                for item in data["tool_calls"]:
                    if isinstance(item, dict):
                        norm = _normalize_tool_call(item)
                        if norm:
                            into.append(norm)
            else:
                norm = _normalize_tool_call(data)
                if norm:
                    into.append(norm)

    calls: list[dict[str, Any]] = []
    # Walk the whole string with raw_decode so concatenated JSON objects all count.
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(text):
        while idx < len(text) and text[idx] not in "{[":
            idx += 1
        if idx >= len(text):
            break
        try:
            parsed, end = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            idx += 1
            continue
        before = len(calls)
        _collect_from_parsed(parsed, calls)
        # Always advance; keep scanning for more tool JSON blobs
        idx = max(end, idx + 1)
        if len(calls) == before:
            continue

    # Regex fallback for stubborn malformed pastes
    if not calls:
        for m in re.finditer(
            r'\{\s*"?name"?\s*:\s*"([^"]+)"\s*,\s*"arguments"\s*:\s*(\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\})',
            text,
        ):
            try:
                _collect_from_parsed(
                    {"name": m.group(1), "arguments": json.loads(m.group(2))},
                    calls,
                )
            except json.JSONDecodeError:
                continue

    if not calls:
        calls.extend(_parse_cli_style_tool_calls(content))
    return calls


def _extract_tool_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
    calls = list(message.get("tool_calls") or [])
    if calls:
        return calls
    # Fallback: model emitted tool JSON as assistant content
    return _parse_text_tool_calls(message.get("content") or "")


def _tool_detail(name: str, args: dict[str, Any]) -> str:
    """Human-readable one-line context for activity/status (what the tool is doing)."""
    args = args or {}

    def _short(val: Any, n: int = 72) -> str:
        s = str(val).replace("\n", " ").strip()
        return s if len(s) <= n else s[: n - 1] + "…"

    if name in {"write_project_file", "read_project_file"}:
        bits = [str(args.get("path") or "(no path)")]
        if name == "read_project_file" and args.get("heading"):
            bits.append(f"#{args.get('heading')}")
        if name == "write_project_file" and args.get("mode"):
            bits.append(str(args.get("mode")))
        return _short(" ".join(bits))
    if name == "list_project_files":
        return _short(f"{args.get('path') or '.'} {args.get('glob') or '**/*'}")
    if name == "search_project_files":
        return _short(f"{args.get('query') or ''} @ {args.get('path') or 'docs'}")
    if name == "web_search":
        return _short(args.get("query") or "(empty query)")
    if name == "web_fetch":
        return _short(args.get("url") or "(no url)", 90)
    if name == "project_create":
        return _short(args.get("name") or args.get("title") or "")
    if name == "project_set_active":
        return _short(args.get("name_or_id") or "")
    if name in {"run_python", "run_command"}:
        return _short(args.get("script_path") or args.get("save_as") or args.get("command") or "inline")
    if name.startswith("ecad_") or name.startswith("mcad_") or name.startswith("design_"):
        for key in (
            "workdir",
            "board_path",
            "netlist_or_asc_path",
            "artifact_path",
            "export_stem",
            "pcb_step_path",
            "sch_path",
            "pcb_path",
        ):
            if args.get(key):
                return _short(args[key], 90)
    # Generic: first short string-ish arg
    for key, val in args.items():
        if isinstance(val, (str, int, float)) and str(val).strip():
            return f"{key}={_short(val, 56)}"
    return ""


def _tool_status_line(name: str, args: dict[str, Any], *, done: bool = False, ok: Any = None) -> str:
    detail = _tool_detail(name, args)
    if done:
        base = f"← {name}" + (f" ok={ok}" if ok is not None else "")
    else:
        base = f"→ {name}"
    return f"{base} · {detail}" if detail else base


def _looks_like_gui_handoff(text: str) -> bool:
    return bool(text and _HANDOFF_RE.search(text))


def _looks_like_text_tool_call(text: str) -> bool:
    """True when content is (or contains) a pasted tool-call JSON blob."""
    return bool(_parse_text_tool_calls(text or ""))


def _looks_like_unparsed_tool_paste(text: str) -> bool:
    """Detect tool-shaped pastes even when recovery failed to parse them."""
    t = (text or "").strip()
    if not t:
        return False
    if _looks_like_text_tool_call(t):
        return True
    if re.match(
        r"^(write_project_file|read_project_file|list_project_files|web_fetch|"
        r"web_search|project_create|project_set_active|run_python|run_command|"
        r"ecad_|mcad_|design_|ollama_)\w*",
        t,
    ):
        return True
    if t.startswith("{") and re.search(r'"?name"?\s*:', t[:120]):
        return True
    return False


def _normalize_fetch_url(url: str) -> str:
    """Canonicalize URL for duplicate-fetch detection within a turn."""
    raw = (url or "").strip()
    try:
        p = urlparse(raw)
        path = p.path or "/"
        if path != "/" and path.endswith("/"):
            path = path[:-1]
        return urlunparse(
            (p.scheme.lower(), p.netloc.lower(), path, "", p.query, "")
        )
    except Exception:
        return raw.lower()


def _normalize_search_query(q: str) -> str:
    q = unquote_plus(str(q or "")).lower()
    q = re.sub(r"\s+", " ", q).strip()
    q = re.sub(
        r"\b(mouser|digikey|hamlin|direct|datasheet|connector|pdf|spec|specs|"
        r"alldatasheet|octopart|buy|purchase)\b",
        "",
        q,
    )
    return re.sub(r"\s+", " ", q).strip()


def _part_family_token(term: str) -> str:
    """Collapse PL-259 / PL259 / pl_259 into one family token."""
    cleaned = re.sub(r"[^a-z0-9]+", "", (term or "").lower())
    if cleaned:
        return cleaned[:40]
    return (term or "")[:40]


def _fetch_family_key(url: str) -> str:
    """Collapse near-duplicate research URLs (same index host / search page family)."""
    raw = (url or "").strip()
    # Once a host is blacklisted, ALL of its URLs share one family key.
    bl = is_host_blacklisted(raw)
    if bl:
        return f"web_fetch:host:{bl.get('host') or host_from_url(raw)}"
    try:
        p = urlparse(raw)
    except Exception:
        return _normalize_fetch_url(raw)
    host = (p.netloc or "").lower()
    path = (p.path or "").lower()
    query = (p.query or "").lower()
    # Datasheet search indexes — different Searchword≈same part still thrash
    if "alldatasheet" in host:
        m = re.search(r"searchword=([^&]+)", query)
        term = _normalize_search_query(m.group(1) if m else path)
        token = next(
            (t for t in term.split() if re.search(r"[a-z].*\d|\d.*[a-z]", t)),
            term,
        )
        return f"web_fetch:alldatasheet:{_part_family_token(token)}"
    if "octopart.com" in host:
        m = re.search(r"(?:^|&)q=([^&]+)", query)
        term = _normalize_search_query(m.group(1) if m else path)
        return f"web_fetch:octopart:{_part_family_token(term)}"
    if any(h in host for h in ("digikey.com", "mouser.com", "newark.com", "arrow.com")):
        return f"web_fetch:distributor:{host}"
    if "wikipedia.org" in host:
        return f"web_fetch:wikipedia:{_part_family_token(path.rstrip('/').split('/')[-1])}"
    # Exact PDF / manufacturer page
    return f"web_fetch:{_normalize_fetch_url(raw)}"


def _repeat_tool_key(name: str, args: dict[str, Any]) -> str:
    """Stable key for detecting thrashing (e.g. repeated near-identical web_search)."""
    if name == "web_search":
        return f"web_search:{_normalize_search_query(str(args.get('query') or ''))[:80]}"
    if name == "write_project_file":
        return f"write_project_file:{args.get('path')}"
    if name == "read_project_file":
        return f"read_project_file:{args.get('path')}:{args.get('heading') or ''}"
    if name == "list_project_files":
        return f"list_project_files:{args.get('path') or '.'}:{args.get('glob') or '**/*'}"
    if name == "web_fetch":
        return _fetch_family_key(str(args.get("url") or ""))
    return f"{name}:{json.dumps(args, sort_keys=True, default=str)[:120]}"


def _filter_tools(
    tools: list[dict[str, Any]], blocked: set[str]
) -> list[dict[str, Any]]:
    if not blocked:
        return tools
    out: list[dict[str, Any]] = []
    for t in tools:
        name = ((t.get("function") or {}).get("name") or "")
        if name not in blocked:
            out.append(t)
    return out


_RESEARCH_TOOLS = frozenset({"web_search", "web_fetch"})
# Soft cap: after this many research calls without writing docs, lock web_* out.
_MAX_RESEARCH_WITHOUT_DOCS = 4


def _user_wants_action(text: str) -> bool:
    return bool(text and _ACTION_RE.search(text))


def _parse_tool_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, str):
        try:
            return json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError:
            return {}
    if isinstance(raw_args, dict):
        return raw_args
    return {}


def _resolve_history(
    history: list[dict[str, Any]] | None,
    *,
    persist: bool,
) -> tuple[list[dict[str, Any]], str, bool]:
    """Prefer project-persisted chat; fall back to in-memory history."""
    summary = ""
    used_project = False
    if persist:
        stored = load_chat()
        if stored.get("ok") and (stored.get("messages") or stored.get("summary")):
            used_project = True
            summary = stored.get("summary") or ""
            return messages_for_llm(stored), summary, used_project
    return list(history or []), summary, used_project


def _max_tool_rounds(override: int | None = None) -> int:
    """Max chat↔tool iterations per user turn.

    ``0`` means unlimited — local models have no per-token API cost; use Cancel to stop.
    Override with ``OLLAMA_MAX_TOOL_ROUNDS`` (default 0) or the ``max_tool_rounds`` arg.
    """
    if override is not None:
        try:
            return max(0, int(override))
        except (TypeError, ValueError):
            return 0
    raw = os.environ.get("OLLAMA_MAX_TOOL_ROUNDS", "").strip()
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def _ollama_http_timeout() -> httpx.Timeout:
    """Long read timeout for large local models; override with OLLAMA_TIMEOUT_S."""
    raw = os.environ.get("OLLAMA_TIMEOUT_S", "").strip()
    try:
        read_s = float(raw) if raw else 1800.0
    except ValueError:
        read_s = 1800.0
    read_s = max(60.0, read_s)
    return httpx.Timeout(connect=30.0, read=read_s, write=120.0, pool=30.0)


def _ollama_timeout_retries() -> int:
    """How many times to retry after an Ollama read timeout (default 5)."""
    raw = os.environ.get("OLLAMA_TIMEOUT_RETRIES", "").strip()
    try:
        n = int(raw) if raw else 5
    except ValueError:
        n = 5
    return max(1, min(n, 20))


def _post_chat_with_retries(
    client: httpx.Client,
    url: str,
    payload: dict[str, Any],
    *,
    timeout: httpx.Timeout,
    is_cancelled: Callable[[], bool],
    emit: Callable[[dict[str, Any]], None],
) -> httpx.Response:
    """POST /api/chat; on timeout keep retrying (with backoff) instead of failing immediately."""
    attempts = _ollama_timeout_retries()
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        if is_cancelled():
            raise RuntimeError("cancelled")
        try:
            return client.post(url, json=payload)
        except (httpx.ReadTimeout, httpx.TimeoutException) as exc:
            last_exc = exc
            if is_cancelled():
                raise RuntimeError("cancelled") from exc
            if attempt >= attempts:
                break
            # Exponential backoff capped at 30s between retries
            delay = min(30.0, 2.0 ** min(attempt, 4))
            emit(
                {
                    "type": "timeout",
                    "status": (
                        f"Ollama timed out after {int(timeout.read)}s "
                        f"(attempt {attempt}/{attempts}) — retrying in {delay:.0f}s"
                    ),
                    "attempt": attempt,
                    "max_attempts": attempts,
                }
            )
            time.sleep(delay)
            continue
    assert last_exc is not None
    raise last_exc


def run_agent_turn(
    user_message: str,
    history: list[dict[str, Any]] | None = None,
    *,
    model: str | None = None,
    max_tool_rounds: int | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    persist: bool = True,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Run one user turn: chat ↔ tools until the model returns a final reply.

    Tool rounds are unlimited by default (``OLLAMA_MAX_TOOL_ROUNDS=0``). Cancel stops the turn.
    """
    cfg = load_config()
    host = cfg.ollama_host.rstrip("/")
    resolved = resolve_chat_model(model)
    if not resolved.get("ok"):
        return {
            "ok": False,
            "error": resolved.get("error"),
            "host": host,
            "reply": None,
            "history": history or [],
            "tool_trace": [],
        }
    chat_model = resolved["model"]
    emit = on_event or (lambda _e: None)
    is_cancelled = cancel_check or (lambda: False)

    def _persist_progress(
        messages_so_far: list[dict[str, Any]],
        *,
        note: str = "",
        summary_extra: str = "",
    ) -> bool:
        """Best-effort save so project selection can reload chat after cancel/timeout."""
        if not persist:
            return False
        hist = persistable_history(messages_so_far[1:] if messages_so_far else [])
        if note:
            append_transcript("assistant", note, meta={"partial": True})
        merged = merge_summary(summary, summary_extra) if summary_extra else summary
        saved = save_chat(hist, summary=merged)
        if saved.get("ok"):
            emit(
                {
                    "type": "persist",
                    "status": f"Chat saved to project ({len(hist)} messages)",
                }
            )
        return bool(saved.get("ok"))

    def _cancelled_result(messages_so_far: list[dict[str, Any]], tool_trace: list[dict[str, Any]]) -> dict[str, Any]:
        hist = persistable_history(messages_so_far[1:] if messages_so_far else [])
        persisted = _persist_progress(messages_so_far, note="(cancelled)")
        return {
            "ok": False,
            "cancelled": True,
            "error": "Cancelled",
            "host": host,
            "model": chat_model,
            "reply": None,
            "history": hist,
            "tool_trace": tool_trace,
            "persisted": persisted,
        }

    prior, summary, used_project = _resolve_history(history, persist=persist)

    # Compact before adding the new user turn if already near the limit.
    prior, frag, did_pre, compact_info = maybe_compact(
        prior,
        system=SYSTEM_PROMPT,
        model=chat_model,
    )
    if did_pre:
        summary = merge_summary(summary, frag)
        emit(
            {
                "type": "compaction",
                "status": (
                    f"Context ~{int(compact_info['usage_ratio'] * 100)}% full — "
                    f"compacted {compact_info.get('older_messages')} older messages"
                ),
                "info": compact_info,
            }
        )
        if persist and used_project:
            save_chat(persistable_history(prior), summary=summary, compacted_at=time.time())

    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    if summary and not any(
        m.get("role") == "system" and str(m.get("content") or "").startswith("Earlier conversation summary")
        for m in prior
    ):
        messages.append(
            {
                "role": "system",
                "content": (
                    "Earlier conversation summary (compacted; retain constraints and design decisions):\n"
                    + summary
                ),
            }
        )
    messages.extend(prior)

    # Pre-filter: parse number+unit phrases (2000W → 2000 W / power) before the LLM sees them.
    llm_user_message, quantities = annotate_quantities(user_message)
    if quantities:
        emit(
            {
                "type": "preprocess",
                "status": (
                    f"Parsed {len(quantities)} quantit"
                    f"{'y' if len(quantities) == 1 else 'ies'}: "
                    + ", ".join(f"{q.raw}→{q.si_value:g} {q.unit}" for q in quantities[:6])
                ),
                "quantities": quantities_to_jsonable(quantities),
            }
        )
    messages.append({"role": "user", "content": llm_user_message})

    if persist:
        append_transcript(
            "user",
            user_message,
            meta={"quantities": quantities_to_jsonable(quantities)} if quantities else None,
        )

    tools = tools_to_ollama()
    tool_trace: list[dict[str, Any]] = []
    final_reply = ""
    nudges = 0
    max_nudges = 3
    expect_action = _user_wants_action(user_message)
    mid_compact_info: dict[str, Any] | None = None
    recent_tool_keys: list[str] = []
    fetch_cache: dict[str, dict[str, Any]] = {}
    blocked_tools: set[str] = set()
    research_calls = 0
    docs_written = False
    _NUDGE_REPEAT = (
        "STOP researching. You already have enough search/fetch results for this turn. "
        "Do NOT call web_search or web_fetch again. "
        "Write a short note to docs/research/<topic>.md and update docs/specs.md / docs/INDEX.md, "
        "then continue the design (architecture / netlist / project files)."
    )
    _NUDGE_RESEARCH_LOCKED = (
        "Research tools are LOCKED for the rest of this turn (web_search / web_fetch disabled). "
        "Proceed with write_project_file for docs, then architecture / netlist / ECAD tools. "
        "Use what you already know about the requirements (including pre-parsed quantities)."
    )

    try:
        timeout = _ollama_http_timeout()
        with httpx.Client(timeout=timeout) as client:
            # Closing the client from another thread aborts an in-flight Ollama request on cancel.
            def _abort_on_cancel() -> None:
                while True:
                    if is_cancelled():
                        try:
                            client.close()
                        except Exception:
                            pass
                        return
                    time.sleep(0.25)

            abort_thread = threading.Thread(target=_abort_on_cancel, daemon=True)
            abort_thread.start()

            round_limit = _max_tool_rounds(max_tool_rounds)
            round_i = 0
            while True:
                round_i += 1
                if round_limit and round_i > round_limit:
                    final_reply = (
                        final_reply
                        or f"Stopped after {round_limit} tool rounds "
                        "(set OLLAMA_MAX_TOOL_ROUNDS=0 for unlimited). Check tool_trace."
                    )
                    emit(
                        {
                            "type": "checkpoint",
                            "status": f"Hit OLLAMA_MAX_TOOL_ROUNDS={round_limit}",
                        }
                    )
                    break

                # Periodic "come up for air" status — does not stop the turn; Cancel does.
                if round_i > 1 and (round_i - 1) % 8 == 0:
                    emit(
                        {
                            "type": "checkpoint",
                            "round": round_i,
                            "status": (
                                f"Still working — tool round {round_i}"
                                + (f"/{round_limit}" if round_limit else "")
                                + ". Cancel anytime to stop."
                            ),
                        }
                    )

                if is_cancelled():
                    emit({"type": "cancelled", "status": "Cancelled by user"})
                    return _cancelled_result(messages, tool_trace)

                # Mid-turn compaction if tool results bloated context
                body_msgs = messages[1:]
                est = estimate_tokens(body_msgs, system=SYSTEM_PROMPT)
                ctx = get_context_window(chat_model)
                if est >= 0.80 * ctx and len(body_msgs) > 6:
                    emit(
                        {
                            "type": "compaction",
                            "status": f"Context ~{int(100 * est / ctx)}% — compacting mid-turn…",
                        }
                    )
                    kept, frag2, did2, info2 = maybe_compact(
                        body_msgs,
                        system=SYSTEM_PROMPT,
                        model=chat_model,
                    )
                    if did2:
                        summary = merge_summary(summary, frag2)
                        mid_compact_info = info2
                        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
                        if summary:
                            messages.append(
                                {
                                    "role": "system",
                                    "content": (
                                        "Earlier conversation summary (compacted; retain constraints "
                                        "and design decisions):\n" + summary
                                    ),
                                }
                            )
                        messages.extend(kept)

                active_tools = _filter_tools(tools, blocked_tools)
                payload: dict[str, Any] = {
                    "model": chat_model,
                    "messages": messages,
                    "tools": active_tools,
                    "stream": False,
                }
                # Force tools on actionable CAD requests until something has actually run.
                if expect_action and not tool_trace:
                    payload["tool_choice"] = "required"
                # After research lock, prefer tools so the model doesn't stall on prose.
                elif blocked_tools & _RESEARCH_TOOLS and expect_action:
                    payload["tool_choice"] = "auto"

                emit(
                    {
                        "type": "llm_request",
                        "model": chat_model,
                        "round": round_i,
                        "status": (
                            f"Thinking with {chat_model} (round {round_i})… "
                            f"timeout {int(timeout.read)}s ×{_ollama_timeout_retries()} retries"
                        ),
                    }
                )
                try:
                    resp = _post_chat_with_retries(
                        client,
                        f"{host}/api/chat",
                        payload,
                        timeout=timeout,
                        is_cancelled=is_cancelled,
                        emit=emit,
                    )
                except RuntimeError as exc:
                    if str(exc) == "cancelled" or is_cancelled():
                        emit({"type": "cancelled", "status": "Cancelled by user"})
                        return _cancelled_result(messages, tool_trace)
                    raise
                except (httpx.ReadTimeout, httpx.TimeoutException) as exc:
                    if is_cancelled():
                        emit({"type": "cancelled", "status": "Cancelled by user"})
                        return _cancelled_result(messages, tool_trace)
                    err = (
                        f"Ollama kept timing out after {_ollama_timeout_retries()} attempts "
                        f"({type(exc).__name__}: {exc}). "
                        f"Increase OLLAMA_TIMEOUT_S (current read={int(timeout.read)}s) "
                        "or OLLAMA_TIMEOUT_RETRIES."
                    )
                    persisted = _persist_progress(messages, note=f"(timeout) {err}")
                    return {
                        "ok": False,
                        "error": err,
                        "host": host,
                        "model": chat_model,
                        "reply": None,
                        "history": persistable_history(messages[1:]),
                        "tool_trace": tool_trace,
                        "timeout": True,
                        "persisted": persisted,
                    }
                except httpx.HTTPError as exc:
                    if is_cancelled():
                        emit({"type": "cancelled", "status": "Cancelled by user"})
                        return _cancelled_result(messages, tool_trace)
                    raise exc

                if is_cancelled():
                    emit({"type": "cancelled", "status": "Cancelled by user"})
                    return _cancelled_result(messages, tool_trace)

                if resp.status_code != 200:
                    # Retry softer / without tool_choice if the server rejected it.
                    if resp.status_code == 400 and "tool_choice" in payload:
                        if payload.get("tool_choice") == "required":
                            payload["tool_choice"] = "auto"
                            resp = _post_chat_with_retries(
                                client,
                                f"{host}/api/chat",
                                payload,
                                timeout=timeout,
                                is_cancelled=is_cancelled,
                                emit=emit,
                            )
                        if resp.status_code == 400 and "tool_choice" in payload:
                            payload.pop("tool_choice", None)
                            resp = _post_chat_with_retries(
                                client,
                                f"{host}/api/chat",
                                payload,
                                timeout=timeout,
                                is_cancelled=is_cancelled,
                                emit=emit,
                            )
                    if resp.status_code != 200:
                        err = f"Ollama HTTP {resp.status_code}: {resp.text[:1000]}"
                        persisted = _persist_progress(messages, note=f"(error) {err}")
                        return {
                            "ok": False,
                            "error": err,
                            "host": host,
                            "model": chat_model,
                            "reply": None,
                            "history": persistable_history(messages[1:]),
                            "tool_trace": tool_trace,
                            "persisted": persisted,
                        }
                body = resp.json()
                message = body.get("message") or {}
                content = message.get("content") or ""
                native_calls = list(message.get("tool_calls") or [])
                tool_calls = _extract_tool_calls(message)
                recovered_from_text = bool(tool_calls) and not native_calls

                # Promote recovered text-JSON into a proper assistant tool_calls message.
                if recovered_from_text:
                    message = {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": tool_calls,
                    }
                    emit(
                        {
                            "type": "tool_recover",
                            "status": f"Recovered {len(tool_calls)} tool call(s) from text JSON — executing",
                        }
                    )

                messages.append(message)
                emit(
                    {
                        "type": "llm_message",
                        "message": {"content": content[:500]},
                        "tool_call_count": len(tool_calls),
                        "status": (
                            f"Model requested {len(tool_calls)} tool(s)"
                            if tool_calls
                            else "Model returned text (checking for GUI handoff…)"
                        ),
                    }
                )

                if tool_calls:
                    repeat_hit = False
                    research_locked_now = False
                    for call in tool_calls:
                        if is_cancelled():
                            emit({"type": "cancelled", "status": "Cancelled by user"})
                            return _cancelled_result(messages, tool_trace)
                        fn = call.get("function") or {}
                        name = fn.get("name") or ""
                        args = _parse_tool_args(fn.get("arguments"))
                        detail = _tool_detail(name, args)
                        key = _repeat_tool_key(name, args)
                        if recent_tool_keys.count(key) >= 1 and name in {
                            "web_search",
                            "web_fetch",
                            "write_project_file",
                        }:
                            # Second identical/near-identical call in this turn.
                            repeat_hit = True
                        recent_tool_keys.append(key)
                        if len(recent_tool_keys) > 24:
                            recent_tool_keys = recent_tool_keys[-24:]
                        emit(
                            {
                                "type": "tool_call",
                                "name": name,
                                "arguments": args,
                                "detail": detail,
                                "status": _tool_status_line(name, args),
                            }
                        )
                        skipped_dup = False
                        blocked = False
                        blacklisted = False

                        # Hard block: research tools removed after budget / thrash.
                        if name in blocked_tools:
                            blocked = True
                            repeat_hit = True
                            result = {
                                "ok": False,
                                "blocked": True,
                                "tool": name,
                                "errors": [
                                    f"{name} is locked for the rest of this turn. "
                                    "Write docs and continue the design."
                                ],
                                "message": _NUDGE_RESEARCH_LOCKED,
                            }
                        elif name in _RESEARCH_TOOLS and (
                            not docs_written and research_calls >= _MAX_RESEARCH_WITHOUT_DOCS
                        ):
                            blocked = True
                            repeat_hit = True
                            blocked_tools.update(_RESEARCH_TOOLS)
                            research_locked_now = True
                            result = {
                                "ok": False,
                                "blocked": True,
                                "tool": name,
                                "research_calls": research_calls,
                                "errors": [
                                    f"Research budget exhausted ({research_calls} web_* calls "
                                    f"without docs). web_search/web_fetch are now locked."
                                ],
                                "message": _NUDGE_RESEARCH_LOCKED,
                            }
                        elif name == "web_fetch":
                            fetch_url = str(args.get("url") or "")
                            nurl = _normalize_fetch_url(fetch_url)
                            family = _fetch_family_key(fetch_url)
                            host_key = f"web_fetch:host:{host_from_url(fetch_url)}"
                            bl_entry = is_host_blacklisted(fetch_url)
                            prior = (
                                fetch_cache.get(nurl)
                                or fetch_cache.get(family)
                                or fetch_cache.get(host_key)
                            )
                            blacklisted = False
                            if bl_entry is not None:
                                blacklisted = True
                                repeat_hit = True
                                research_calls += 1
                                result = {
                                    "ok": False,
                                    "blacklisted": True,
                                    "url": fetch_url,
                                    "host": bl_entry.get("host"),
                                    "blacklist_entry": bl_entry,
                                    "errors": [
                                        f"Host '{bl_entry.get('host')}' is on docs/fetch_blacklist.md "
                                        f"({bl_entry.get('reason')}). Not fetching. "
                                        "Use search_project_files / local docs, or a different host."
                                    ],
                                    "message": (
                                        "Blacklisted host — skipped. Do not retry this site."
                                    ),
                                }
                                fetch_cache[nurl] = result
                                fetch_cache[family] = result
                                fetch_cache[host_key] = result
                            elif prior is not None:
                                skipped_dup = True
                                repeat_hit = True
                                result = {
                                    "ok": False,
                                    "skipped_duplicate": True,
                                    "blacklisted": bool(prior.get("blacklisted")),
                                    "url": fetch_url,
                                    "normalized_url": nurl,
                                    "family": family,
                                    "prior_ok": prior.get("ok"),
                                    "prior_status_code": prior.get("status_code"),
                                    "prior_errors": prior.get("errors"),
                                    "prior_saved_path": prior.get("saved_path"),
                                    "prior_kind": prior.get("kind"),
                                    "text": (prior.get("text") or "")[:2000]
                                    if prior.get("ok") and prior.get("text")
                                    else None,
                                    "errors": [
                                        "Duplicate/near-duplicate web_fetch skipped. "
                                        "Do not keep fetching similar datasheet search pages. "
                                        "Write docs/research notes and continue the design."
                                    ],
                                    "message": (
                                        "Duplicate fetch suppressed. Move on to docs + design."
                                    ),
                                }
                            else:
                                result = call_tool(name, args)
                                research_calls += 1
                                if isinstance(result, dict):
                                    if nurl:
                                        fetch_cache[nurl] = result
                                    fetch_cache[family] = result
                                    if result.get("blacklisted") or result.get("bot_blocked"):
                                        blacklisted = True
                                        repeat_hit = True
                                        fetch_cache[host_key] = result
                        else:
                            result = call_tool(name, args)
                            if name == "web_search":
                                research_calls += 1
                            if (
                                name == "write_project_file"
                                and str(args.get("path") or "")
                                .replace("\\", "/")
                                .startswith("docs/")
                            ):
                                docs_written = True

                        # Two near-duplicate research hits → lock web tools immediately.
                        if (
                            name in _RESEARCH_TOOLS
                            and repeat_hit
                            and not docs_written
                            and recent_tool_keys.count(key) >= 2
                        ):
                            if not (blocked_tools & _RESEARCH_TOOLS):
                                blocked_tools.update(_RESEARCH_TOOLS)
                                research_locked_now = True

                        # Compact huge tool payloads so the model stays focused
                        if isinstance(result, dict) and name == "web_search" and not blocked:
                            compact = {
                                "ok": result.get("ok"),
                                "query": result.get("query"),
                                "count": result.get("count"),
                                "source": result.get("source"),
                                "results": (result.get("results") or [])[:5],
                                "message": (
                                    "At most ONE web_fetch of a concrete datasheet URL, then "
                                    "write docs/research + docs/specs.md and continue design. "
                                    "Do not run more near-identical searches."
                                ),
                                "research_calls": research_calls,
                                "research_budget": _MAX_RESEARCH_WITHOUT_DOCS,
                            }
                            result_for_model = compact
                        else:
                            result_for_model = result
                        tool_trace.append({"name": name, "arguments": args, "result": result})
                        ok = result.get("ok") if isinstance(result, dict) else None
                        if isinstance(result, dict) and result.get("blacklisted"):
                            blacklisted = True
                            repeat_hit = True
                        status_note = ""
                        if blacklisted:
                            status_note = " · blacklisted"
                        elif skipped_dup:
                            status_note = " · skipped duplicate"
                        elif blocked:
                            status_note = " · blocked"
                        emit(
                            {
                                "type": "tool_result",
                                "name": name,
                                "arguments": args,
                                "detail": detail + status_note,
                                "result": {
                                    "ok": ok,
                                    "skipped_duplicate": skipped_dup or None,
                                    "blocked": blocked or None,
                                    "blacklisted": blacklisted or None,
                                },
                                "status": _tool_status_line(
                                    name, args, done=True, ok=ok
                                )
                                + status_note,
                            }
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_name": name,
                                "content": json.dumps(result_for_model, default=str),
                            }
                        )
                        # After project_create, chat can finally land on disk — save progress now.
                        if name in {"project_create", "project_set_active"} and ok:
                            append_transcript("user", user_message, meta={"retroactive": True})
                            _persist_progress(messages)
                            slug = None
                            if isinstance(result, dict):
                                slug = result.get("slug") or (result.get("project") or {}).get("slug")
                            if not slug and name == "project_set_active":
                                slug = args.get("name_or_id")
                            emit(
                                {
                                    "type": "projects_changed",
                                    "name": name,
                                    "slug": slug,
                                    "status": f"Projects updated ({name}"
                                    + (f": {slug}" if slug else "")
                                    + ")",
                                }
                            )
                        elif name == "project_delete" and ok:
                            emit(
                                {
                                    "type": "projects_changed",
                                    "name": name,
                                    "slug": args.get("name_or_id") or args.get("slug"),
                                    "status": "Projects updated (deleted)",
                                }
                            )
                    if research_locked_now:
                        emit(
                            {
                                "type": "nudge",
                                "status": (
                                    "Research locked — write docs and continue design "
                                    f"(web_* after {_MAX_RESEARCH_WITHOUT_DOCS} calls or thrash)"
                                ),
                            }
                        )
                        messages.append({"role": "user", "content": _NUDGE_RESEARCH_LOCKED})
                    elif repeat_hit and nudges < max_nudges:
                        nudges += 1
                        emit(
                            {
                                "type": "nudge",
                                "status": f"Repeated tool pattern — nudging onward ({nudges}/{max_nudges})",
                            }
                        )
                        messages.append({"role": "user", "content": _NUDGE_REPEAT})
                    continue

                # No tool calls — refuse GUI handoffs / text-JSON / empty action on design requests.
                text_tools = _looks_like_text_tool_call(content)
                # Also catch broken pastes that mention tool names but failed to parse
                maybe_broken_tool = bool(
                    re.search(r'\{\s*"?name"?\s*:\s*"(web_fetch|web_search|write_project_file|project_)', content or "")
                )
                needs_nudge = nudges < max_nudges and (
                    _looks_like_gui_handoff(content)
                    or text_tools
                    or maybe_broken_tool
                    or (expect_action and not tool_trace)
                )
                if needs_nudge:
                    nudges += 1
                    if text_tools or maybe_broken_tool:
                        nudge_text = _NUDGE_TEXT_TOOLS
                    else:
                        nudge_text = _NUDGE
                    emit(
                        {
                            "type": "nudge",
                            "status": f"Nudging model to use tools (nudge {nudges}/{max_nudges})",
                        }
                    )
                    messages.append({"role": "user", "content": nudge_text})
                    continue

                # Never accept pasted tool JSON/CLI as the final user-visible reply.
                if _looks_like_unparsed_tool_paste(content) or (
                    expect_action and not tool_trace and content.strip().startswith("{")
                ):
                    final_reply = (
                        "I failed to execute tools for this request. "
                        "Please retry — the runtime will force tool calls."
                    )
                    break

                final_reply = content
                break
    except Exception as exc:  # noqa: BLE001
        if is_cancelled():
            emit({"type": "cancelled", "status": "Cancelled by user"})
            return _cancelled_result(messages, tool_trace)
        err = f"{type(exc).__name__}: {exc}"
        persisted = _persist_progress(messages, note=f"(error) {err}")
        return {
            "ok": False,
            "error": err,
            "host": host,
            "model": chat_model,
            "reply": None,
            "history": persistable_history(messages[1:]),
            "tool_trace": tool_trace,
            "persisted": persisted,
        }

    if is_cancelled():
        emit({"type": "cancelled", "status": "Cancelled by user"})
        return _cancelled_result(messages, tool_trace)

    out_history = persistable_history(messages[1:])
    # Final compaction pass before save
    compacted_at = None
    kept, frag3, did3, info3 = maybe_compact(
        out_history,
        system=SYSTEM_PROMPT,
        model=chat_model,
    )
    if did3:
        summary = merge_summary(summary, frag3)
        out_history = kept
        compacted_at = time.time()
        emit(
            {
                "type": "compaction",
                "status": (
                    f"Saved compacted history ({info3.get('older_messages')} older → summary)"
                ),
                "info": info3,
            }
        )
        mid_compact_info = info3

    saved_ok = False
    if persist:
        append_transcript("assistant", final_reply, meta={"tools": len(tool_trace)})
        saved = save_chat(out_history, summary=summary, compacted_at=compacted_at)
        saved_ok = bool(saved.get("ok"))

    display_history = [
        m
        for m in out_history
        if m.get("role") in {"user", "assistant"} and m.get("content")
    ]

    return {
        "ok": True,
        "host": host,
        "model": chat_model,
        "reply": final_reply,
        "history": out_history,
        "display_history": display_history,
        "summary": summary,
        "tool_trace": tool_trace,
        "nudges": nudges,
        "compaction": mid_compact_info,
        "persisted": saved_ok,
        "context": {
            "estimated_tokens": estimate_tokens(out_history, system=SYSTEM_PROMPT),
            "context_window": get_context_window(chat_model),
        },
    }
