"""Orchestrator functions exposed as Ollama tool-calling schemas."""

from __future__ import annotations

import json
from typing import Any, Callable

from cad_orchestrator.deps import (
    diagnose_toolchain,
    ensure_ollama_model,
    ensure_required_models,
)
from cad_orchestrator.ecad.netlist import generate_netlist
from cad_orchestrator.ecad.pcb_layout import place_and_route
from cad_orchestrator.ecad.simulate import run_spice_sim
from cad_orchestrator.ecad.verify import run_drc_and_export
from cad_orchestrator.mcad.enclosure import generate_enclosure_from_pcb
from cad_orchestrator.mcad.engine import execute_build123d
from cad_orchestrator.projects.manager import (
    archive_project,
    create_project,
    delete_project,
    get_active_project,
    get_project,
    list_projects,
    project_paths,
    set_active_project,
    update_project,
)
from cad_orchestrator.review.loop import (
    append_human_feedback,
    review_cycle,
    session_status,
    start_session,
)
from cad_orchestrator.review.render_pack import render_review_pack
from cad_orchestrator.runtime.net import web_fetch, web_search
from cad_orchestrator.runtime.runner import (
    list_project_files,
    read_project_file,
    run_command,
    run_python,
    search_project_files,
    write_project_file,
)


def _schema(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str] | None = None,
) -> dict[str, Any]:
    desc = (
        f"{description} "
        "Runs headlessly on this machine via the orchestrator — "
        "call this tool yourself; never tell the user to open a CAD GUI."
    )
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


def _handlers() -> dict[str, Callable[..., Any]]:
    return {
        "diagnose_dependencies": lambda: diagnose_toolchain(),
        "ollama_ensure_model": lambda model, allow_pull=False: ensure_ollama_model(
            model, allow_pull=bool(allow_pull)
        ),
        "ollama_ensure_required_models": lambda allow_pull=False: ensure_required_models(
            allow_pull=bool(allow_pull)
        ),
        "project_create": lambda name, title=None, description="", design_intent="", set_active=True, tags=None: create_project(
            name,
            title=title,
            description=description or "",
            design_intent=design_intent or "",
            set_active=bool(set_active),
            tags=tags,
        ),
        "project_list": lambda include_archived=False: list_projects(
            include_archived=bool(include_archived)
        ),
        "project_get": lambda name_or_id=None: get_project(name_or_id),
        "project_set_active": lambda name_or_id: set_active_project(name_or_id),
        "project_paths": lambda name_or_id=None: project_paths(name_or_id),
        "project_update": lambda name_or_id=None, title=None, description=None, design_intent=None, status=None, tags=None, note=None: update_project(
            name_or_id,
            title=title,
            description=description,
            design_intent=design_intent,
            status=status,
            tags=tags,
            note=note,
        ),
        "project_archive": lambda name_or_id: archive_project(name_or_id),
        "project_delete": lambda name_or_id, confirm=False: delete_project(
            name_or_id, confirm=bool(confirm)
        ),
        "project_get_active": lambda: get_active_project(),
        "ecad_generate_netlist": lambda script_code, workdir, export_spice=True: generate_netlist(
            script_code, workdir, export_spice=bool(export_spice)
        ),
        "ecad_run_spice_sim": lambda netlist_or_asc_path, simulator="auto", analysis_directive="", assertions=None: run_spice_sim(
            netlist_or_asc_path,
            simulator=simulator or "auto",
            analysis_directive=analysis_directive or "",
            assertions=assertions,
        ),
        "ecad_place_and_route": lambda script_code, board_path, auto_route=True: place_and_route(
            script_code, board_path, auto_route=bool(auto_route)
        ),
        "ecad_run_drc_and_export": lambda sch_path, pcb_path, export_dir: run_drc_and_export(
            sch_path, pcb_path, export_dir
        ),
        "mcad_execute_build123d": lambda script_code, export_stem, audit_tolerance=True: execute_build123d(
            script_code, export_stem, audit_tolerance=bool(audit_tolerance)
        ),
        "mcad_generate_enclosure_from_pcb": lambda pcb_step_path, board_metadata_json, wall_thickness=2.4, clearance=0.5: generate_enclosure_from_pcb(
            pcb_step_path,
            board_metadata_json,
            wall_thickness=float(wall_thickness),
            clearance=float(clearance),
        ),
        "design_start_session": lambda workdir, design_intent, artifact_path=None, metadata_json=None: start_session(
            workdir, design_intent, artifact_path=artifact_path, metadata_json=metadata_json
        ),
        "design_session_status": lambda workdir: session_status(workdir),
        "design_record_feedback": lambda workdir, feedback: append_human_feedback(workdir, feedback),
        "design_render_review": lambda artifact_path, export_dir=None, styles=None, metadata_json=None: render_review_pack(
            artifact_path, export_dir=export_dir, styles=styles, metadata=metadata_json
        ),
        "design_review_cycle": lambda workdir, artifact_path=None, design_intent=None, human_feedback=None, focus=None, styles=None, metadata_json=None, vlm_model="qwen2.5vl:32b", planner_model="qwen2.5-coder:32b", skip_vlm=False: review_cycle(
            workdir,
            artifact_path=artifact_path,
            design_intent=design_intent,
            human_feedback=human_feedback,
            focus=focus,
            styles=styles,
            metadata_json=metadata_json,
            vlm_model=vlm_model,
            planner_model=planner_model,
            skip_vlm=bool(skip_vlm),
        ),
        "write_project_file": lambda path, content, workdir=None, mode="replace": write_project_file(
            path, content, workdir=workdir, mode=str(mode or "replace")
        ),
        "read_project_file": lambda path, workdir=None, max_chars=8000, start_line=1, max_lines=None, heading=None: read_project_file(
            path,
            workdir=workdir,
            max_chars=int(max_chars or 8000),
            start_line=int(start_line or 1),
            max_lines=None if max_lines in (None, "") else int(max_lines),
            heading=heading,
        ),
        "list_project_files": lambda path=".", workdir=None, glob="**/*", max_entries=80: list_project_files(
            path or ".",
            workdir=workdir,
            glob=glob or "**/*",
            max_entries=int(max_entries or 80),
        ),
        "search_project_files": lambda query, path="docs", workdir=None, glob="**/*", max_results=20, context_lines=1, case_sensitive=False: search_project_files(
            query,
            path or "docs",
            workdir=workdir,
            glob=glob or "**/*",
            max_results=int(max_results or 20),
            context_lines=int(context_lines or 1),
            case_sensitive=bool(case_sensitive),
        ),
        "run_python": lambda code=None, script_path=None, workdir=None, timeout_sec=180, save_as=None, args=None: run_python(
            code=code,
            script_path=script_path,
            workdir=workdir,
            timeout_sec=float(timeout_sec or 180),
            save_as=save_as,
            args=args,
        ),
        "run_command": lambda command, workdir=None, timeout_sec=180, shell=False: run_command(
            command,
            workdir=workdir,
            timeout_sec=float(timeout_sec or 180),
            shell=bool(shell),
        ),
        "web_search": lambda query, max_results=5: web_search(query, max_results=int(max_results or 5)),
        "web_fetch": lambda url, max_chars=20000, save=True: web_fetch(
            url, max_chars=int(max_chars or 20000), save=bool(save)
        ),
    }


def list_tool_specs() -> list[dict[str, Any]]:
    return [
        _schema("diagnose_dependencies", "Detect missing KiCad/SPICE/Ollama tools and models.", {}),
        _schema(
            "ollama_ensure_model",
            "Check/install an Ollama model. Only pull when allow_pull=true after user permission.",
            {
                "model": {"type": "string"},
                "allow_pull": {"type": "boolean", "default": False},
            },
            ["model"],
        ),
        _schema(
            "ollama_ensure_required_models",
            "Ensure default CAD models exist; pull only with allow_pull=true after permission.",
            {"allow_pull": {"type": "boolean", "default": False}},
        ),
        _schema(
            "project_create",
            "Create a structured CAD project folder and register it.",
            {
                "name": {"type": "string"},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "design_intent": {"type": "string"},
                "set_active": {"type": "boolean", "default": True},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            ["name"],
        ),
        _schema(
            "project_list",
            "List remembered projects.",
            {"include_archived": {"type": "boolean", "default": False}},
        ),
        _schema(
            "project_get",
            "Get project metadata (active if name_or_id omitted).",
            {"name_or_id": {"type": "string"}},
        ),
        _schema(
            "project_get_active",
            "Get the currently active project.",
            {},
        ),
        _schema(
            "project_set_active",
            "Set the active project.",
            {"name_or_id": {"type": "string"}},
            ["name_or_id"],
        ),
        _schema(
            "project_paths",
            "Get structured folder paths for a project.",
            {"name_or_id": {"type": "string"}},
        ),
        _schema(
            "project_update",
            "Update project metadata or append a note.",
            {
                "name_or_id": {"type": "string"},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "design_intent": {"type": "string"},
                "status": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "note": {"type": "string"},
            },
        ),
        _schema(
            "project_archive",
            "Archive a project (keeps files).",
            {"name_or_id": {"type": "string"}},
            ["name_or_id"],
        ),
        _schema(
            "project_delete",
            "Permanently delete a project folder. Only call with confirm=true after the user explicitly confirms.",
            {
                "name_or_id": {"type": "string"},
                "confirm": {"type": "boolean", "default": False},
            },
            ["name_or_id"],
        ),
        _schema(
            "ecad_generate_netlist",
            "Run a SKiDL script; export KiCad/SPICE netlists into workdir.",
            {
                "script_code": {"type": "string"},
                "workdir": {"type": "string"},
                "export_spice": {"type": "boolean", "default": True},
            },
            ["script_code", "workdir"],
        ),
        _schema(
            "ecad_run_spice_sim",
            "Headless ngspice/LTspice sim with assertions.",
            {
                "netlist_or_asc_path": {"type": "string"},
                "simulator": {"type": "string", "default": "auto"},
                "analysis_directive": {"type": "string"},
                "assertions": {"type": "array", "items": {"type": "object"}},
            },
            ["netlist_or_asc_path"],
        ),
        _schema(
            "ecad_place_and_route",
            "pcbnew placement via KiCad Python; optional auto-route.",
            {
                "script_code": {"type": "string"},
                "board_path": {"type": "string"},
                "auto_route": {"type": "boolean", "default": True},
            },
            ["script_code", "board_path"],
        ),
        _schema(
            "ecad_run_drc_and_export",
            "kicad-cli ERC/DRC and manufacturing exports.",
            {
                "sch_path": {"type": "string"},
                "pcb_path": {"type": "string"},
                "export_dir": {"type": "string"},
            },
            ["sch_path", "pcb_path", "export_dir"],
        ),
        _schema(
            "mcad_execute_build123d",
            "Execute build123d script; export STEP/STL.",
            {
                "script_code": {"type": "string"},
                "export_stem": {"type": "string"},
                "audit_tolerance": {"type": "boolean", "default": True},
            },
            ["script_code", "export_stem"],
        ),
        _schema(
            "mcad_generate_enclosure_from_pcb",
            "Generate two-piece enclosure from PCB STEP + metadata JSON.",
            {
                "pcb_step_path": {"type": "string"},
                "board_metadata_json": {"type": "string"},
                "wall_thickness": {"type": "number", "default": 2.4},
                "clearance": {"type": "number", "default": 0.5},
            },
            ["pcb_step_path", "board_metadata_json"],
        ),
        _schema(
            "design_start_session",
            "Start a design-review session under workdir.",
            {
                "workdir": {"type": "string"},
                "design_intent": {"type": "string"},
                "artifact_path": {"type": "string"},
                "metadata_json": {"type": "string"},
            },
            ["workdir", "design_intent"],
        ),
        _schema(
            "design_session_status",
            "Status of a design-review session.",
            {"workdir": {"type": "string"}},
            ["workdir"],
        ),
        _schema(
            "design_record_feedback",
            "Record human feedback for the next refine cycle.",
            {"workdir": {"type": "string"}, "feedback": {"type": "string"}},
            ["workdir", "feedback"],
        ),
        _schema(
            "design_render_review",
            "Render shaded/wireframe/hidden-line review images.",
            {
                "artifact_path": {"type": "string"},
                "export_dir": {"type": "string"},
                "styles": {"type": "array", "items": {"type": "string"}},
                "metadata_json": {"type": "string"},
            },
            ["artifact_path"],
        ),
        _schema(
            "design_review_cycle",
            "Render + VLM critique + refinement plan. Use skip_vlm for human-only review.",
            {
                "workdir": {"type": "string"},
                "artifact_path": {"type": "string"},
                "design_intent": {"type": "string"},
                "human_feedback": {"type": "string"},
                "focus": {"type": "string"},
                "styles": {"type": "array", "items": {"type": "string"}},
                "metadata_json": {"type": "string"},
                "vlm_model": {"type": "string"},
                "planner_model": {"type": "string"},
                "skip_vlm": {"type": "boolean", "default": False},
            },
            ["workdir"],
        ),
        _schema(
            "write_project_file",
            (
                "Write/append a focused text or Markdown file under the active project. "
                "Keep docs small and topic-scoped; update docs/INDEX.md when you add files. "
                "Prefer docs/research/<topic>.md over stuffing everything into one mega-file."
            ),
            {
                "path": {
                    "type": "string",
                    "description": (
                        "Relative to workdir/active project "
                        "(e.g. docs/INDEX.md, docs/requirements.md, docs/research/pl259.md)"
                    ),
                },
                "content": {"type": "string"},
                "mode": {
                    "type": "string",
                    "description": "replace (default) or append",
                    "default": "replace",
                },
                "workdir": {"type": "string"},
            },
            ["path", "content"],
        ),
        _schema(
            "read_project_file",
            (
                "Read a project text/Markdown file with optional section or line window. "
                "Use heading= or max_lines to load only what the next step needs — "
                "do not pull whole unrelated docs into context."
            ),
            {
                "path": {
                    "type": "string",
                    "description": "File path under active project (e.g. docs/requirements.md)",
                },
                "heading": {
                    "type": "string",
                    "description": "Optional Markdown heading to extract (e.g. Constraints, Electrical)",
                },
                "start_line": {"type": "integer", "default": 1},
                "max_lines": {"type": "integer", "description": "Optional line window size"},
                "max_chars": {
                    "type": "integer",
                    "default": 8000,
                    "description": "Hard cap on returned content (default 8000)",
                },
                "workdir": {"type": "string"},
            },
            ["path"],
        ),
        _schema(
            "list_project_files",
            (
                "List project files (path, size, first Markdown heading). "
                "Start with docs/ or docs/INDEX.md before reading bodies."
            ),
            {
                "path": {
                    "type": "string",
                    "default": ".",
                    "description": "Directory or file under active project (e.g. docs)",
                },
                "glob": {
                    "type": "string",
                    "default": "**/*",
                    "description": "Glob relative to path (e.g. **/*.md)",
                },
                "max_entries": {"type": "integer", "default": 80},
                "workdir": {"type": "string"},
            },
        ),
        _schema(
            "search_project_files",
            (
                "Search project docs/text for a query (path, line, snippet). "
                "Use this BEFORE web_search/web_fetch when looking for requirements, "
                "specs, prior research, or docs/fetch_blacklist.md entries."
            ),
            {
                "query": {"type": "string", "description": "Text or regex to find"},
                "path": {
                    "type": "string",
                    "default": "docs",
                    "description": "Directory to search (default docs)",
                },
                "glob": {"type": "string", "default": "**/*"},
                "max_results": {"type": "integer", "default": 20},
                "context_lines": {"type": "integer", "default": 1},
                "case_sensitive": {"type": "boolean", "default": False},
                "workdir": {"type": "string"},
            },
            ["query"],
        ),
        _schema(
            "run_python",
            "Execute Python code or a .py file with this app's interpreter (cwd under projects).",
            {
                "code": {"type": "string", "description": "Python source to run"},
                "script_path": {"type": "string", "description": "Existing .py under projects"},
                "save_as": {"type": "string", "description": "If set with code, write then execute"},
                "workdir": {"type": "string"},
                "timeout_sec": {"type": "number", "default": 180},
                "args": {"type": "array", "items": {"type": "string"}},
            },
        ),
        _schema(
            "run_command",
            "Run a CLI command with cwd under projects (kicad-cli, simulators, etc.).",
            {
                "command": {
                    "description": "Argv list (preferred) or string",
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}},
                    ],
                },
                "workdir": {"type": "string"},
                "timeout_sec": {"type": "number", "default": 180},
                "shell": {"type": "boolean", "default": False},
            },
            ["command"],
        ),
        _schema(
            "web_search",
            "Search the internet for datasheets, pinouts, and component specifications.",
            {
                "query": {"type": "string"},
                "max_results": {"type": "integer", "default": 5},
            },
            ["query"],
        ),
        _schema(
            "web_fetch",
            "Fetch a datasheet/spec URL; extract text or save PDF under project artifacts/.",
            {
                "url": {"type": "string"},
                "max_chars": {"type": "integer", "default": 20000},
                "save": {"type": "boolean", "default": True},
            },
            ["url"],
        ),
    ]


def call_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    handlers = _handlers()
    if name not in handlers:
        return {"ok": False, "errors": [f"Unknown tool: {name}"]}
    args = arguments or {}
    try:
        result = handlers[name](**args)
    except TypeError as exc:
        return {"ok": False, "errors": [f"Bad arguments for {name}: {exc}"], "arguments": args}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"]}
    if isinstance(result, dict):
        return result
    return {"ok": True, "result": result}


def tools_to_ollama() -> list[dict[str, Any]]:
    return list_tool_specs()


def dump_tools_json() -> str:
    return json.dumps(list_tool_specs(), indent=2)
