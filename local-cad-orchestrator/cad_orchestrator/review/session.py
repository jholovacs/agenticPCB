"""Persistent design-review session state under a workdir."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any


SESSION_FILENAME = "design_session.json"


def session_path(workdir: str | Path) -> Path:
    return Path(workdir).expanduser().resolve() / SESSION_FILENAME


def load_session(workdir: str | Path) -> dict[str, Any] | None:
    path = session_path(workdir)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_session(session: dict[str, Any]) -> Path:
    work = Path(session["workdir"])
    work.mkdir(parents=True, exist_ok=True)
    path = session_path(work)
    path.write_text(json.dumps(session, indent=2, default=str), encoding="utf-8")
    return path


def new_session(
    workdir: str,
    design_intent: str,
    *,
    artifact_path: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    work = Path(workdir).expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    session = {
        "id": str(uuid.uuid4()),
        "workdir": str(work),
        "design_intent": design_intent,
        "artifact_path": artifact_path,
        "metadata": metadata or {},
        "created_at": time.time(),
        "updated_at": time.time(),
        "iteration": 0,
        "status": "active",  # active | needs_feedback | refining | approved | blocked
        "history": [],
        "human_feedback": [],
        "pending_refinements": [],
        "latest_renders": {},
        "latest_critique": None,
    }
    save_session(session)
    return session


def append_history(session: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    entry = dict(entry)
    entry.setdefault("ts", time.time())
    entry.setdefault("iteration", session.get("iteration", 0))
    session.setdefault("history", []).append(entry)
    session["updated_at"] = time.time()
    save_session(session)
    return session


def bump_iteration(session: dict[str, Any]) -> dict[str, Any]:
    session["iteration"] = int(session.get("iteration") or 0) + 1
    session["updated_at"] = time.time()
    save_session(session)
    return session
