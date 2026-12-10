"""Project-local fetch blacklist (docs/fetch_blacklist.md).

Hosts that repeatedly fail web_fetch (bot walls, timeouts) are recorded here so
the agent and runtime skip them and use local docs / other sources instead.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from cad_orchestrator.projects.manager import get_active_project, projects_root

BLACKLIST_REL = "docs/fetch_blacklist.md"
# Immediate blacklist reasons (don't wait for a second failure).
_INSTANT_REASONS = ("bot", "403", "401", "429", "cloudflare", "captcha")
# Persist after this many soft failures (timeout / disconnect) per host.
_SOFT_FAIL_THRESHOLD = 2

_HEADER = """# Fetch blacklist

Hosts that failed scripted `web_fetch` — **do not retry these**.

Before fetching, check this file (or trust runtime enforcement). Prefer
`search_project_files` / `read_project_file` under `docs/` for facts you already captured.

| Host | Reason | Failures | Updated |
|------|--------|----------|---------|
"""

_ROW_RE = re.compile(
    r"^\|\s*(?P<host>[^|]+?)\s*\|\s*(?P<reason>[^|]+?)\s*\|\s*(?P<failures>\d+)\s*\|\s*(?P<updated>[^|]+?)\s*\|\s*$"
)

# In-process soft-failure counts (also mirrored into the doc when threshold hits).
_soft_fails: dict[str, int] = {}


def _project_docs_dir() -> Path | None:
    active = get_active_project()
    if active.get("ok"):
        return Path(active["paths"]["docs"])
    # Fallback via registry so blacklist still works if active lookup is flaky.
    try:
        from cad_orchestrator.projects.manager import _load_registry  # noqa: PLC0415

        reg = _load_registry()
        slug = reg.get("active_project")
        meta = (reg.get("projects") or {}).get(slug or "")
        if meta and meta.get("path"):
            return Path(meta["path"]) / "docs"
    except Exception:
        pass
    return None


def blacklist_path() -> Path | None:
    docs = _project_docs_dir()
    if docs is None:
        # No active project — keep a workspace-level fallback under projects/_downloads
        root = projects_root() / "_downloads" / "docs"
        root.mkdir(parents=True, exist_ok=True)
        return root / "fetch_blacklist.md"
    return docs / "fetch_blacklist.md"


def ensure_blacklist_file() -> Path:
    path = blacklist_path()
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(_HEADER + "\n", encoding="utf-8")
    return path


def _normalize_host(host: str) -> str:
    h = (host or "").strip().lower()
    if h.startswith("www."):
        h = h[4:]
    return h


def host_from_url(url: str) -> str:
    try:
        return _normalize_host(urlparse(url).hostname or "")
    except Exception:
        return ""


def load_blacklist() -> dict[str, dict[str, Any]]:
    """Return {host: {reason, failures, updated}} from the project doc."""
    path = ensure_blacklist_file()
    entries: dict[str, dict[str, Any]] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return entries
    for line in text.splitlines():
        m = _ROW_RE.match(line.strip())
        if not m:
            continue
        host = _normalize_host(m.group("host"))
        if not host or host.lower() == "host":
            continue
        try:
            failures = int(m.group("failures"))
        except ValueError:
            failures = 1
        entries[host] = {
            "host": host,
            "reason": m.group("reason").strip(),
            "failures": failures,
            "updated": m.group("updated").strip(),
        }
    return entries


def is_host_blacklisted(host_or_url: str) -> dict[str, Any] | None:
    host = host_from_url(host_or_url) if "://" in host_or_url else _normalize_host(host_or_url)
    if not host:
        return None
    entries = load_blacklist()
    if host in entries:
        return entries[host]
    # Also match parent domain (foo.amphenolrf.com → amphenolrf.com)
    parts = host.split(".")
    for i in range(1, max(1, len(parts) - 1)):
        parent = ".".join(parts[i:])
        if parent in entries:
            return entries[parent]
    return None


def _render(entries: dict[str, dict[str, Any]]) -> str:
    lines = [_HEADER.rstrip("\n")]
    for host in sorted(entries):
        e = entries[host]
        lines.append(
            f"| {host} | {e.get('reason') or 'failed'} | {int(e.get('failures') or 1)} | "
            f"{e.get('updated') or ''} |"
        )
    lines.append("")
    return "\n".join(lines)


def add_to_blacklist(host: str, reason: str, *, failures: int | None = None) -> dict[str, Any]:
    """Upsert a host into docs/fetch_blacklist.md."""
    host_n = _normalize_host(host)
    if not host_n:
        return {"ok": False, "errors": ["empty host"]}
    path = ensure_blacklist_file()
    entries = load_blacklist()
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    prior = entries.get(host_n) or {}
    count = failures if failures is not None else int(prior.get("failures") or 0) + 1
    entries[host_n] = {
        "host": host_n,
        "reason": (reason or prior.get("reason") or "fetch failed")[:120],
        "failures": count,
        "updated": now,
    }
    path.write_text(_render(entries), encoding="utf-8")
    return {
        "ok": True,
        "host": host_n,
        "path": str(path),
        "rel_path": BLACKLIST_REL,
        "entry": entries[host_n],
        "blacklisted": True,
    }


def record_fetch_failure(url: str, *, errors: list[str] | None = None, bot_blocked: bool = False) -> dict[str, Any]:
    """Record a failed fetch; blacklist immediately on bot walls, or after soft-fail threshold."""
    host = host_from_url(url)
    if not host:
        return {"ok": False, "errors": ["no host"], "blacklisted": False}

    err_text = " ".join(errors or []).lower()
    instant = bot_blocked or any(tok in err_text for tok in _INSTANT_REASONS)
    reason = (errors or ["fetch failed"])[0][:120]

    if instant:
        result = add_to_blacklist(host, reason)
        result["blacklisted"] = True
        result["policy"] = "instant"
        return result

    _soft_fails[host] = _soft_fails.get(host, 0) + 1
    if _soft_fails[host] >= _SOFT_FAIL_THRESHOLD:
        result = add_to_blacklist(host, reason, failures=_soft_fails[host])
        result["blacklisted"] = True
        result["policy"] = "threshold"
        return result

    return {
        "ok": True,
        "host": host,
        "blacklisted": False,
        "soft_failures": _soft_fails[host],
        "threshold": _SOFT_FAIL_THRESHOLD,
        "message": (
            f"Soft failure {_soft_fails[host]}/{_SOFT_FAIL_THRESHOLD} for {host}; "
            "will blacklist if it keeps failing."
        ),
    }
