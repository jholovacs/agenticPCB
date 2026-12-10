"""Canonical on-disk layout for a CAD/ECAD project."""

from __future__ import annotations

from pathlib import Path

# Relative directories created under each project root.
PROJECT_SUBDIRS: tuple[str, ...] = (
    "ecad/netlists",
    "ecad/spice",
    "ecad/pcb",
    "ecad/export",
    "ecad/scripts",
    "mcad/scripts",
    "mcad/enclosure",
    "mcad/step",
    "mcad/stl",
    "review",
    "docs",
    "docs/research",
    "artifacts",
)

PROJECT_MANIFEST = "project.json"
REGISTRY_FILENAME = "registry.json"


def ensure_layout(root: Path) -> dict[str, str]:
    """Create the standard folder tree; return resolved path map."""
    root.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {"root": str(root.resolve())}
    for rel in PROJECT_SUBDIRS:
        p = root / rel
        p.mkdir(parents=True, exist_ok=True)
        key = rel.replace("/", "_")
        paths[key] = str(p.resolve())
    # Convenience aliases used by MCP / agents
    paths["ecad"] = str((root / "ecad").resolve())
    paths["mcad"] = str((root / "mcad").resolve())
    paths["review"] = str((root / "review").resolve())
    paths["docs"] = str((root / "docs").resolve())
    paths["docs_research"] = str((root / "docs" / "research").resolve())
    paths["artifacts"] = str((root / "artifacts").resolve())
    paths["netlists"] = paths["ecad_netlists"]
    paths["spice"] = paths["ecad_spice"]
    paths["pcb"] = paths["ecad_pcb"]
    paths["export"] = paths["ecad_export"]
    paths["enclosure"] = paths["mcad_enclosure"]
    return paths


def default_readme(name: str, title: str, design_intent: str) -> str:
    return (
        f"# {title}\n\n"
        f"Slug: `{name}`\n\n"
        f"## Intent\n\n{design_intent or '_TBD_'}\n\n"
        "## Layout\n\n"
        "- `ecad/` — netlists, SPICE decks, PCB, manufacturing export\n"
        "- `mcad/` — enclosure STEP/STL and build123d scripts\n"
        "- `review/` — shaded/wireframe review iterations\n"
        "- `docs/INDEX.md` — map of docs (read this first; keep it current)\n"
        "- `docs/requirements.md` — goals, constraints, interfaces\n"
        "- `docs/specs.md` — short overview; detail lives in `docs/research/<topic>.md`\n"
        "- `docs/decisions.md` — design decisions and rationale\n"
        "- `docs/fetch_blacklist.md` — hosts that failed scripted fetch (do not retry)\n"
        "- `docs/research/` — one topic per file (datasheets, trade studies)\n"
        "- `docs/chat_history.json` — compacted agent conversation\n"
        "- `docs/chat.jsonl` — full chat transcript\n"
        "- `artifacts/` — fetched datasheets and misc binaries\n"
        "- `project.json` — project metadata (managed by cad-orchestrator)\n"
    )


def seed_doc_templates(root: Path, *, title: str, design_intent: str) -> list[str]:
    """Create starter Markdown docs if missing; return paths written."""
    docs = root / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "research").mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    templates: dict[str, str] = {
        "INDEX.md": (
            f"# Docs index — {title}\n\n"
            "Agent: read this file first, then `read_project_file` only the paths needed "
            "for the next step (use `heading=` / `max_lines` when a file is long).\n\n"
            "| Path | Purpose |\n"
            "|------|--------|\n"
            "| `docs/requirements.md` | Goals, constraints, interfaces, success criteria |\n"
            "| `docs/specs.md` | Spec overview + pointers to research notes |\n"
            "| `docs/decisions.md` | Architecture / part-selection ADRs |\n"
            "| `docs/fetch_blacklist.md` | Hosts that failed web_fetch — do not retry |\n"
            "| `docs/research/<topic>.md` | One topic per file (datasheet summaries) |\n\n"
            "Use `search_project_files` before web research when looking up facts already written here.\n\n"
            "## Research notes\n\n"
            "_None yet — add a row here whenever you create `docs/research/<topic>.md`._\n"
        ),
        "fetch_blacklist.md": (
            "# Fetch blacklist\n\n"
            "Hosts that failed scripted `web_fetch` — **do not retry these**.\n\n"
            "Before fetching, check this file (or trust runtime enforcement). Prefer "
            "`search_project_files` / `read_project_file` under `docs/` for facts you already captured.\n\n"
            "| Host | Reason | Failures | Updated |\n"
            "|------|--------|----------|---------|\n"
        ),
        "requirements.md": (
            f"# Requirements — {title}\n\n"
            "## Goal\n\n"
            f"{design_intent or '_TBD_'}\n\n"
            "## Constraints\n\n"
            "- _TBD_\n\n"
            "## Interfaces\n\n"
            "- _TBD_\n\n"
            "## Success criteria\n\n"
            "- _TBD_\n\n"
            "## Open questions\n\n"
            "- _TBD_\n"
        ),
        "specs.md": (
            f"# Specifications — {title}\n\n"
            "Keep this file short. Put detailed datasheet notes in "
            "`docs/research/<topic>.md` and link them from here / `docs/INDEX.md`.\n\n"
            "## Electrical\n\n"
            "| Parameter | Value | Notes / research |\n"
            "|-----------|-------|------------------|\n"
            "| _TBD_ |  |  |\n\n"
            "## RF / connectors\n\n"
            "- _TBD_\n\n"
            "## Mechanical\n\n"
            "- _TBD_\n\n"
            "## Bill of materials (candidates)\n\n"
            "| Ref | Part | Key ratings | Research |\n"
            "|-----|------|-------------|----------|\n"
            "|  |  |  |  |\n\n"
            "## Pinouts / interfaces\n\n"
            "- _TBD_\n"
        ),
        "decisions.md": (
            f"# Design decisions — {title}\n\n"
            "Append one ADR section per decision. Prefer `write_project_file` with "
            "`mode=append` rather than rewriting this whole file.\n\n"
            "## Template\n\n"
            "### YYYY-MM-DD — Title\n\n"
            "- **Context:**\n"
            "- **Decision:**\n"
            "- **Rationale:**\n"
            "- **Consequences:**\n"
        ),
        "research/README.md": (
            "# Research notes\n\n"
            "One topic per file: `docs/research/<topic>.md`.\n"
            "Keep each note self-contained (part number, key ratings, source URL).\n"
            "Update `docs/INDEX.md` when you add a note. Raw PDFs go under `artifacts/`.\n"
        ),
    }
    for rel, body in templates.items():
        path = docs / rel
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        written.append(str(path.resolve()))
    return written
