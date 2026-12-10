#!/usr/bin/env python3
"""Pull required/optional Ollama models onto OLLAMA_HOST (from .env)."""

from __future__ import annotations

import argparse
import sys

from cad_orchestrator.config import load_config
from cad_orchestrator.deps import (
    OPTIONAL_OLLAMA_MODELS,
    REQUIRED_OLLAMA_MODELS,
    ensure_ollama_model,
)
from cad_orchestrator.vlm.inspector import model_available, probe_ollama


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--optional",
        action="store_true",
        help="Also pull optional models (e.g. qwen2.5:72b)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip interactive confirmation",
    )
    parser.add_argument(
        "models",
        nargs="*",
        help="Explicit model tags (default: required set)",
    )
    args = parser.parse_args()

    cfg = load_config()
    host = cfg.ollama_host
    probe = probe_ollama(host)
    if not probe.get("ok"):
        print(f"Ollama unreachable at {host}: {probe.get('error')}", file=sys.stderr)
        print("Fix OLLAMA_HOST in .env and retry.", file=sys.stderr)
        return 1

    installed = list(probe.get("models") or [])
    wanted = list(args.models) if args.models else list(REQUIRED_OLLAMA_MODELS)
    if args.optional and not args.models:
        wanted.extend(OPTIONAL_OLLAMA_MODELS)

    missing = [m for m in wanted if not model_available(m, installed)]
    present = [m for m in wanted if model_available(m, installed)]

    print(f"OLLAMA_HOST  {host}")
    print(f"installed    {len(installed)} model(s)")
    if present:
        print(f"already have {', '.join(present)}")
    if not missing:
        print("Nothing to pull.")
        return 0

    print("will pull:")
    for m in missing:
        print(f"  - {m}")

    if not args.yes:
        try:
            reply = input("Download/install these models on the Ollama host? [y/N] ").strip().lower()
        except EOFError:
            reply = ""
        if reply not in {"y", "yes"}:
            print("Aborted (no models pulled).")
            return 2

    failed = 0
    for model in missing:
        print(f"\n=== pulling {model} ===")
        result = ensure_ollama_model(model, allow_pull=True, cfg=cfg)
        if result.get("ok"):
            print(f"OK  {model}")
        else:
            failed += 1
            print(f"FAIL {model}: {result.get('errors') or result.get('message')}", file=sys.stderr)

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
