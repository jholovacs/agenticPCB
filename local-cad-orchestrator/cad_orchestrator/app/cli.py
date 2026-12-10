"""CLI for the standalone local CAD orchestrator app."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from cad_orchestrator.app.agent import resolve_chat_model, run_agent_turn
from cad_orchestrator.app.memory import load_chat, save_chat
from cad_orchestrator.config import load_config
from cad_orchestrator.deps import diagnose_toolchain
from cad_orchestrator.projects.manager import list_projects, projects_root


def _cmd_status(_: argparse.Namespace) -> int:
    cfg = load_config()
    resolved = resolve_chat_model()
    diag = diagnose_toolchain()
    projects = list_projects()
    print("cad-orchestrator status")
    print(f"  OLLAMA_HOST      {cfg.ollama_host}")
    print(f"  chat model       {resolved.get('model') or '(none)'}  ok={resolved.get('ok')}")
    if resolved.get("error"):
        print(f"  ollama error     {resolved['error']}")
    print(f"  projects root    {projects_root()}")
    print(f"  active project   {projects.get('active_project') or '(none)'}")
    print(f"  project count    {projects.get('count')}")
    missing = [d["id"] for d in diag.get("missing_required") or []]
    optional = [d["id"] for d in diag.get("missing_optional") or []]
    print(f"  missing required {', '.join(missing) if missing else '(none)'}")
    if optional:
        print(f"  missing optional {', '.join(optional)}")
    need = diag.get("models_needing_install") or []
    if need:
        print(f"  models to pull   {', '.join(need)}")
        print("                   (ask the user before allow_pull=true)")
    ready = bool(resolved.get("ok") and diag.get("ok"))
    print(f"  ready            {'yes' if ready else 'no'}")
    if ready:
        print()
        print("Next:  uv run cad-app serve")
        print("   or:  uv run cad-app chat -v")
    return 0 if ready else 1


def _cmd_chat(args: argparse.Namespace) -> int:
    stored = load_chat()
    history: list[dict[str, Any]] = list(stored.get("messages") or []) if stored.get("ok") else []
    model = args.model
    print("cad-app chat — local Ollama agent. Commands: /quit /status /clear /model <name>")
    resolved = resolve_chat_model(model)
    if not resolved.get("ok"):
        print(f"Cannot reach Ollama: {resolved.get('error')}", file=sys.stderr)
        print("Set OLLAMA_HOST in .env and ensure a chat model is installed.", file=sys.stderr)
        return 1
    print(f"model={resolved['model']}  host={resolved['host']}")
    if stored.get("ok") and history:
        print(f"loaded {len(history)} messages from project docs/chat_history.json")
    if stored.get("summary"):
        print(f"compacted summary: {str(stored['summary'])[:160]}…")

    def on_event(evt: dict[str, Any]) -> None:
        if evt.get("type") == "compaction":
            print(f"  ▣ {evt.get('status')}")
        elif args.verbose and evt.get("type") == "tool_call":
            print(f"  → tool {evt.get('name')} {json.dumps(evt.get('arguments') or {}, default=str)[:200]}")
        elif args.verbose and evt.get("type") == "tool_result":
            ok = (evt.get("result") or {}).get("ok")
            print(f"  ← {evt.get('name')} ok={ok}")

    while True:
        try:
            line = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line in {"/quit", "/exit", ":q"}:
            break
        if line == "/status":
            _cmd_status(args)
            continue
        if line == "/clear":
            history = []
            cleared = save_chat([], summary="")
            print("(history cleared)" + (" + project docs/" if cleared.get("ok") else " in-memory only"))
            continue
        if line.startswith("/model "):
            model = line.split(None, 1)[1].strip()
            print(f"(model set to {model})")
            continue

        result = run_agent_turn(line, history, model=model, on_event=on_event, persist=True)
        if not result.get("ok"):
            print(f"error: {result.get('error')}", file=sys.stderr)
            continue
        history = result.get("history") or history
        reply = result.get("reply") or ""
        print(f"agent> {reply}")
        if args.verbose and result.get("tool_trace"):
            print(f"  ({len(result['tool_trace'])} tool calls)")
        ctx = result.get("context") or {}
        if ctx.get("context_window") and args.verbose:
            pct = 100 * (ctx.get("estimated_tokens") or 0) / ctx["context_window"]
            print(f"  context ~{pct:.0f}%")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    from cad_orchestrator.app.web import serve

    serve(host=args.host, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cad-app",
        description="Local CAD/ECAD orchestrator app (Ollama + KiCad/build123d). No Cursor required.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    st = sub.add_parser("status", help="Show Ollama, toolchain, and project status")
    st.set_defaults(func=_cmd_status)

    ch = sub.add_parser("chat", help="Interactive local agent chat with tool calling")
    ch.add_argument("--model", default=None, help="Override chat model (else OLLAMA_CHAT_MODEL / auto)")
    ch.add_argument("-v", "--verbose", action="store_true", help="Print tool calls")
    ch.set_defaults(func=_cmd_chat)

    sv = sub.add_parser("serve", help="Start local web UI")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.set_defaults(func=_cmd_serve)

    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
