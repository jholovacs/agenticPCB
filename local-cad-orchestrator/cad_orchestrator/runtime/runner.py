"""Run Python / shell scripts with cwd confined to CAD_PROJECTS_ROOT."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from cad_orchestrator.projects.manager import get_active_project, projects_root

_SKIP_DIR_NAMES = {
    ".git",
    "__pycache__",
    ".venv",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
}
_TEXT_SUFFIXES = {
    ".md",
    ".txt",
    ".json",
    ".jsonl",
    ".py",
    ".toml",
    ".yaml",
    ".yml",
    ".ini",
    ".cfg",
    ".csv",
    ".tsv",
    ".asc",
    ".cir",
    ".net",
    ".sch",
    ".kicad_sch",
    ".kicad_pcb",
    ".kicad_pro",
    ".lib",
    ".mod",
    ".ulp",
    ".scr",
    ".bat",
    ".ps1",
    ".sh",
    ".css",
    ".html",
    ".js",
    ".ts",
    ".svg",
}


def _projects_root() -> Path:
    return projects_root().resolve()


def _resolve_under_projects(path: str | Path, *, cwd: Path | None = None) -> Path:
    """Resolve path; must stay inside projects root (or be created there)."""
    root = _projects_root()
    raw = Path(path).expanduser()
    if not raw.is_absolute():
        base = cwd or root
        raw = (base / raw).resolve()
    else:
        raw = raw.resolve()
    try:
        raw.relative_to(root)
    except ValueError as exc:
        raise PermissionError(f"Path escapes projects root ({root}): {path}") from exc
    return raw


def _default_cwd(workdir: str | None) -> Path:
    if workdir:
        return _resolve_under_projects(workdir)
    active = get_active_project()
    if active.get("ok"):
        return Path(active["project"]["path"])
    root = _projects_root()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _rel_to_cwd(path: Path, cwd: Path) -> str:
    try:
        return str(path.relative_to(cwd)).replace("\\", "/")
    except ValueError:
        try:
            return str(path.relative_to(_projects_root())).replace("\\", "/")
        except ValueError:
            return str(path)


def _extract_markdown_section(text: str, heading: str) -> tuple[str | None, str | None]:
    """Return (matched_heading_line, section_body) for the first matching AT heading."""
    needle = heading.strip().lstrip("#").strip().lower()
    if not needle:
        return None, None
    lines = text.splitlines(keepends=True)
    start: int | None = None
    start_level = 0
    matched: str | None = None
    for i, line in enumerate(lines):
        m = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if not m:
            continue
        title = m.group(2).strip().lower()
        if start is None and (title == needle or needle in title):
            start = i
            start_level = len(m.group(1))
            matched = line.rstrip("\n")
            continue
        if start is not None and len(m.group(1)) <= start_level:
            body = "".join(lines[start:i])
            return matched, body
    if start is not None:
        return matched, "".join(lines[start:])
    return None, None


def write_project_file(
    path: str,
    content: str,
    *,
    workdir: str | None = None,
    mode: str = "replace",
) -> dict[str, Any]:
    """Write a text file under the projects workspace (creates parents).

    mode: ``replace`` (default) or ``append``.
    Prefer small focused Markdown files and keep ``docs/INDEX.md`` current.
    """
    try:
        cwd = _default_cwd(workdir)
        target = _resolve_under_projects(path, cwd=cwd)
        target.parent.mkdir(parents=True, exist_ok=True)
        write_mode = "a" if str(mode).lower().strip() == "append" else "w"
        with target.open(write_mode, encoding="utf-8") as fh:
            fh.write(content)
        return {
            "ok": True,
            "path": str(target),
            "rel_path": _rel_to_cwd(target, cwd),
            "bytes": target.stat().st_size,
            "mode": "append" if write_mode == "a" else "replace",
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"]}


def list_project_files(
    path: str = ".",
    *,
    workdir: str | None = None,
    glob: str = "**/*",
    max_entries: int = 80,
) -> dict[str, Any]:
    """List files under a project path (sizes + optional first Markdown heading)."""
    try:
        cwd = _default_cwd(workdir)
        base = _resolve_under_projects(path, cwd=cwd)
        if not base.exists():
            return {"ok": False, "errors": [f"Path not found: {path}"], "files": []}
        pattern = (glob or "**/*").strip() or "**/*"
        if base.is_file():
            entries = [base]
        else:
            entries = [
                p
                for p in sorted(base.glob(pattern))
                if p.is_file() and not any(part in _SKIP_DIR_NAMES for part in p.parts)
            ]

        limit = max(1, min(int(max_entries or 80), 500))
        files: list[dict[str, Any]] = []
        truncated = len(entries) > limit
        for p in entries[:limit]:
            rel = _rel_to_cwd(p, cwd)
            item: dict[str, Any] = {
                "path": rel,
                "bytes": p.stat().st_size,
                "suffix": p.suffix.lower(),
            }
            if p.suffix.lower() == ".md" and p.stat().st_size < 200_000:
                try:
                    head = p.read_text(encoding="utf-8", errors="replace")[:2000]
                    for line in head.splitlines():
                        if line.startswith("#"):
                            item["heading"] = line.lstrip("#").strip()
                            break
                except OSError:
                    pass
            files.append(item)
        return {
            "ok": True,
            "cwd": str(cwd),
            "base": _rel_to_cwd(base, cwd) if base != cwd else ".",
            "glob": pattern,
            "count": len(files),
            "truncated": truncated,
            "files": files,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"], "files": []}


def read_project_file(
    path: str,
    *,
    workdir: str | None = None,
    max_chars: int = 8000,
    start_line: int = 1,
    max_lines: int | None = None,
    heading: str | None = None,
) -> dict[str, Any]:
    """Read a project text file with optional section/line windowing.

    Prefer ``heading`` or a small ``max_lines`` window over loading whole files.
    """
    try:
        cwd = _default_cwd(workdir)
        target = _resolve_under_projects(path, cwd=cwd)
        if not target.exists():
            return {"ok": False, "errors": [f"File not found: {path}"]}
        if not target.is_file():
            return {"ok": False, "errors": [f"Not a file: {path}"]}

        size = target.stat().st_size
        suffix = target.suffix.lower()
        # Allow extensionless Markdown-ish text; block huge/unknown binaries.
        if suffix and suffix not in _TEXT_SUFFIXES and size > 256_000:
            return {
                "ok": False,
                "errors": [
                    f"Refusing to read likely-binary/large file ({suffix or 'no suffix'}, {size} bytes). "
                    "Use list_project_files / a more specific path."
                ],
            }

        raw = target.read_text(encoding="utf-8", errors="replace")
        matched_heading: str | None = None
        body = raw
        if heading:
            matched_heading, section = _extract_markdown_section(raw, heading)
            if section is None:
                return {
                    "ok": False,
                    "errors": [f"Heading not found: {heading}"],
                    "path": str(target),
                    "rel_path": _rel_to_cwd(target, cwd),
                    "hint": "Use list_project_files or read without heading to see structure.",
                }
            body = section

        lines = body.splitlines(keepends=True)
        total_lines = len(lines)
        start = max(1, int(start_line or 1))
        if start > total_lines and total_lines > 0:
            return {
                "ok": False,
                "errors": [f"start_line {start} beyond end ({total_lines} lines)"],
                "path": str(target),
                "rel_path": _rel_to_cwd(target, cwd),
                "total_lines": total_lines,
            }
        end = total_lines + 1
        if max_lines is not None:
            end = min(total_lines + 1, start + max(1, int(max_lines)))
        window = "".join(lines[start - 1 : end - 1]) if total_lines else ""

        limit = max(500, min(int(max_chars or 8000), 60_000))
        truncated = False
        if len(window) > limit:
            window = window[:limit]
            truncated = True

        return {
            "ok": True,
            "path": str(target),
            "rel_path": _rel_to_cwd(target, cwd),
            "bytes": size,
            "total_lines": total_lines,
            "start_line": start,
            "end_line": min(total_lines, end - 1) if total_lines else 0,
            "heading": matched_heading,
            "truncated": truncated,
            "content": window,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"]}


def search_project_files(
    query: str,
    path: str = "docs",
    *,
    workdir: str | None = None,
    glob: str = "**/*",
    max_results: int = 20,
    context_lines: int = 1,
    case_sensitive: bool = False,
) -> dict[str, Any]:
    """Search project text files for a query; return path/line/snippet hits.

    Prefer this over re-fetching the web when looking for requirements, specs,
    or prior research notes under ``docs/``.
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "errors": ["query is empty"], "matches": []}

    try:
        cwd = _default_cwd(workdir)
        base = _resolve_under_projects(path, cwd=cwd)
        if not base.exists():
            return {
                "ok": False,
                "errors": [f"Path not found: {path}"],
                "matches": [],
                "hint": "Create docs or pass an existing path.",
            }

        pattern = (glob or "**/*").strip() or "**/*"
        if base.is_file():
            candidates = [base]
        else:
            candidates = [
                p
                for p in sorted(base.glob(pattern))
                if p.is_file()
                and not any(part in _SKIP_DIR_NAMES for part in p.parts)
                and (
                    p.suffix.lower() in _TEXT_SUFFIXES
                    or p.suffix.lower() in {".md", ".txt", ".json", ".jsonl", ".csv"}
                    or not p.suffix
                )
            ]

        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            cre = re.compile(re.escape(q) if q.isalnum() else q, flags)
        except re.error:
            cre = re.compile(re.escape(q), flags)

        limit = max(1, min(int(max_results or 20), 100))
        ctx = max(0, min(int(context_lines or 1), 5))
        matches: list[dict[str, Any]] = []
        files_scanned = 0
        truncated = False

        for fp in candidates:
            if len(matches) >= limit:
                truncated = True
                break
            if fp.stat().st_size > 2_000_000:
                continue
            try:
                text = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            files_scanned += 1
            lines = text.splitlines()
            for i, line in enumerate(lines):
                if not cre.search(line):
                    continue
                start = max(0, i - ctx)
                end = min(len(lines), i + ctx + 1)
                snippet = "\n".join(lines[start:end])
                if len(snippet) > 600:
                    snippet = snippet[:599] + "…"
                matches.append(
                    {
                        "path": _rel_to_cwd(fp, cwd),
                        "line": i + 1,
                        "snippet": snippet,
                    }
                )
                if len(matches) >= limit:
                    truncated = True
                    break

        return {
            "ok": True,
            "query": q,
            "base": _rel_to_cwd(base, cwd) if base != cwd else ".",
            "files_scanned": files_scanned,
            "count": len(matches),
            "truncated": truncated,
            "matches": matches,
            "message": (
                "Use read_project_file on a hit path (optionally heading=/start_line=) "
                "instead of re-fetching the web for the same facts."
                if matches
                else "No matches — try a broader query, or list_project_files under docs/."
            ),
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"], "matches": []}


def run_python(
    code: str | None = None,
    script_path: str | None = None,
    *,
    workdir: str | None = None,
    timeout_sec: float = 180,
    save_as: str | None = None,
    args: list[str] | None = None,
) -> dict[str, Any]:
    """Execute Python in this project's interpreter.

    Provide ``code`` and/or ``script_path`` (under projects root). If ``code``
    and ``save_as`` are set, the script is written then executed.
    """
    if not code and not script_path:
        return {"ok": False, "errors": ["Provide code and/or script_path"]}

    try:
        cwd = _default_cwd(workdir)
        cwd.mkdir(parents=True, exist_ok=True)

        ephemeral = False
        if code and save_as:
            written = write_project_file(save_as, code, workdir=str(cwd))
            if not written.get("ok"):
                return written
            script_path = written["path"]
        elif code and not script_path:
            # Ephemeral script in cwd
            stamp = int(time.time() * 1000)
            script_path = str(cwd / f"_run_{stamp}.py")
            Path(script_path).write_text(code, encoding="utf-8")
            ephemeral = True

        assert script_path is not None
        script = _resolve_under_projects(script_path, cwd=cwd)
        if not script.exists():
            return {"ok": False, "errors": [f"Script not found: {script}"]}

        cmd = [sys.executable, str(script), *(args or [])]
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        # Ensure project package imports work when scripts need cad_orchestrator
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=float(timeout_sec),
            env=env,
            check=False,
        )
        result = {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "")[-20000:],
            "stderr": (proc.stderr or "")[-20000:],
            "cwd": str(cwd),
            "script_path": str(script),
            "command": cmd,
        }
        if ephemeral and script.exists():
            # Keep ephemeral scripts for debugging unless empty failure
            result["ephemeral"] = True
        return result
    except subprocess.TimeoutExpired:
        return {"ok": False, "errors": [f"Python script timed out after {timeout_sec}s"]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"]}


def run_command(
    command: str | list[str],
    *,
    workdir: str | None = None,
    timeout_sec: float = 180,
    shell: bool = False,
) -> dict[str, Any]:
    """Run a process with cwd under projects root.

    Prefer a list argv (shell=False). shell=True is allowed for simple pipelines
    but still confined to the projects workspace as cwd.
    """
    try:
        cwd = _default_cwd(workdir)
        cwd.mkdir(parents=True, exist_ok=True)

        if isinstance(command, str) and not shell:
            # Split lightly for convenience; complex quoting → pass shell=True
            import shlex

            argv: str | list[str] = shlex.split(command, posix=os.name != "nt")
        else:
            argv = command

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=float(timeout_sec),
            env=env,
            check=False,
            shell=shell,
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "")[-20000:],
            "stderr": (proc.stderr or "")[-20000:],
            "cwd": str(cwd),
            "command": argv if not shell else command,
            "shell": shell,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "errors": [f"Command timed out after {timeout_sec}s"]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"]}
