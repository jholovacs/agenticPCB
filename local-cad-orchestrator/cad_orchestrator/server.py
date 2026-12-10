"""MCP server exposing ECAD, SPICE, MCAD, and remote Ollama VLM tools over stdio."""

from __future__ import annotations

import json
import sys
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCP
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCP

from cad_orchestrator.config import load_config
from cad_orchestrator.deps import (
    diagnose_toolchain,
    ensure_ollama_model,
    ensure_required_models,
    require_deps,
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
from cad_orchestrator.runtime.net import web_fetch as runtime_web_fetch
from cad_orchestrator.runtime.net import web_search as runtime_web_search
from cad_orchestrator.runtime.runner import (
    list_project_files as runtime_list_project_files,
    read_project_file as runtime_read_project_file,
    run_command as runtime_run_command,
    run_python as runtime_run_python,
    search_project_files as runtime_search_project_files,
    write_project_file as runtime_write_project_file,
)
from cad_orchestrator.vlm.inspector import visual_inspect

mcp = _MCP(
    name="cad-orchestrator",
    instructions=(
        "You EXECUTE CAD/ECAD work via these tools. Never tell the user to open "
        "KiCad, LTspice, or any GUI — call tools yourself. "
        "Never edit raw .kicad_sch/.kicad_pcb/.step text. "
        "Projects: project_create / project_set_active / project_paths. "
        "Pipeline: netlist → SPICE → place/route → DRC/export → enclosure → "
        "design_review_cycle. "
        "Only ask the user for design intent, review feedback, or model-pull permission."
    ),
)


def _jsonable(result: dict[str, Any]) -> dict[str, Any]:
    """Ensure tool payloads are JSON-serializable."""
    return json.loads(json.dumps(result, default=str))


@mcp.tool()
def toolchain_status() -> dict:
    """Report detected KiCad/ngspice/LTspice/Freerouting paths and Ollama status."""
    return _jsonable(diagnose_toolchain())


@mcp.tool()
def project_create(
    name: str,
    title: str | None = None,
    description: str = "",
    design_intent: str = "",
    set_active: bool = True,
    tags: list[str] | None = None,
) -> dict:
    """Create a structured project folder under CAD_PROJECTS_ROOT and register it.

    Layout includes ecad/, mcad/, review/, docs/, artifacts/, and project.json.
    """
    return _jsonable(
        create_project(
            name,
            title=title,
            description=description,
            design_intent=design_intent,
            set_active=set_active,
            tags=tags,
        )
    )


@mcp.tool()
def project_list(include_archived: bool = False) -> dict:
    """List remembered projects and the active project slug."""
    return _jsonable(list_projects(include_archived=include_archived))


@mcp.tool()
def project_get(name_or_id: str | None = None) -> dict:
    """Load project metadata + path map (active project if name_or_id omitted)."""
    return _jsonable(get_project(name_or_id))


@mcp.tool()
def project_set_active(name_or_id: str) -> dict:
    """Remember the given project as the active working project."""
    return _jsonable(set_active_project(name_or_id))


@mcp.tool(name="project_paths")
def project_get_paths(name_or_id: str | None = None) -> dict:
    """Return structured folder paths and suggested file locations for a project."""
    return _jsonable(project_paths(name_or_id))


@mcp.tool()
def project_update(
    name_or_id: str | None = None,
    title: str | None = None,
    description: str | None = None,
    design_intent: str | None = None,
    status: str | None = None,
    tags: list[str] | None = None,
    artifacts_json: str | None = None,
    note: str | None = None,
) -> dict:
    """Update project metadata, artifact pointers, or append a note."""
    artifacts = None
    if artifacts_json:
        artifacts = json.loads(artifacts_json)
    return _jsonable(
        update_project(
            name_or_id,
            title=title,
            description=description,
            design_intent=design_intent,
            status=status,
            tags=tags,
            artifacts=artifacts,
            note=note,
        )
    )


@mcp.tool()
def project_archive(name_or_id: str) -> dict:
    """Mark a project archived (removed from active list; files kept on disk)."""
    return _jsonable(archive_project(name_or_id))


@mcp.tool()
def project_delete(name_or_id: str, confirm: bool = False) -> dict:
    """Permanently delete a project folder. Requires confirm=true after explicit user OK."""
    return _jsonable(delete_project(name_or_id, confirm=confirm))


@mcp.tool()
def project_start_review(
    name_or_id: str | None = None,
    design_intent: str | None = None,
    artifact_path: str | None = None,
) -> dict:
    """Open/create a design-review session inside the project's review/ folder."""
    got = get_project(name_or_id)
    if not got.get("ok"):
        return _jsonable(got)
    intent = design_intent or got["project"].get("design_intent") or got["project"].get("title")
    review_dir = got["paths"]["review"]
    art = artifact_path or (got["project"].get("artifacts") or {}).get("step")
    meta = json.dumps(
        {
            "slug": got["project"]["slug"],
            "title": got["project"].get("title"),
            **{k: v for k, v in (got["project"].get("paths") or {}).items() if k in ("root",)},
        }
    )
    started = start_session(
        review_dir,
        intent,
        artifact_path=art,
        metadata_json=meta,
    )
    started["project_slug"] = got["project"]["slug"]
    started["project_path"] = got["project"]["path"]
    started["paths"] = got["paths"]
    return _jsonable(started)


@mcp.tool()
def write_project_file(
    path: str,
    content: str,
    workdir: str | None = None,
    mode: str = "replace",
) -> dict:
    """Write or append a focused text/Markdown file under the projects workspace."""
    return _jsonable(
        runtime_write_project_file(path, content, workdir=workdir, mode=mode)
    )


@mcp.tool()
def read_project_file(
    path: str,
    workdir: str | None = None,
    max_chars: int = 8000,
    start_line: int = 1,
    max_lines: int | None = None,
    heading: str | None = None,
) -> dict:
    """Read a project file; use heading/max_lines to load only what the next step needs."""
    return _jsonable(
        runtime_read_project_file(
            path,
            workdir=workdir,
            max_chars=max_chars,
            start_line=start_line,
            max_lines=max_lines,
            heading=heading,
        )
    )


@mcp.tool()
def list_project_files(
    path: str = ".",
    workdir: str | None = None,
    glob: str = "**/*",
    max_entries: int = 80,
) -> dict:
    """List project files (path, size, first Markdown heading)."""
    return _jsonable(
        runtime_list_project_files(
            path, workdir=workdir, glob=glob, max_entries=max_entries
        )
    )


@mcp.tool()
def search_project_files(
    query: str,
    path: str = "docs",
    workdir: str | None = None,
    glob: str = "**/*",
    max_results: int = 20,
    context_lines: int = 1,
    case_sensitive: bool = False,
) -> dict:
    """Search project docs/text for a query; use before web_fetch when facts may already be local."""
    return _jsonable(
        runtime_search_project_files(
            query,
            path,
            workdir=workdir,
            glob=glob,
            max_results=max_results,
            context_lines=context_lines,
            case_sensitive=case_sensitive,
        )
    )


@mcp.tool()
def run_python(
    code: str | None = None,
    script_path: str | None = None,
    workdir: str | None = None,
    timeout_sec: float = 180,
    save_as: str | None = None,
    args: list[str] | None = None,
) -> dict:
    """Execute Python code or a project .py file (headless; do not ask user to run it)."""
    return _jsonable(
        runtime_run_python(
            code=code,
            script_path=script_path,
            workdir=workdir,
            timeout_sec=timeout_sec,
            save_as=save_as,
            args=args,
        )
    )


@mcp.tool()
def run_command(
    command: str | list[str],
    workdir: str | None = None,
    timeout_sec: float = 180,
    shell: bool = False,
) -> dict:
    """Run a CLI command with cwd under projects (kicad-cli, etc.)."""
    return _jsonable(
        runtime_run_command(command, workdir=workdir, timeout_sec=timeout_sec, shell=shell)
    )


@mcp.tool()
def web_search(query: str, max_results: int = 5) -> dict:
    """Search the internet for datasheets and component specifications."""
    return _jsonable(runtime_web_search(query, max_results=max_results))


@mcp.tool()
def web_fetch(url: str, max_chars: int = 20000, save: bool = True) -> dict:
    """Fetch a datasheet/spec URL; extract text or save PDF under project artifacts/."""
    return _jsonable(runtime_web_fetch(url, max_chars=max_chars, save=save))


@mcp.tool()
def diagnose_dependencies() -> dict:
    """Detect missing support software (KiCad, SPICE, build123d, Ollama) and missing models.

    Returns missing_required / missing_optional with install hints, plus
    models_needing_install when Ollama is reachable but tags are absent.
    """
    return _jsonable(diagnose_toolchain())


@mcp.tool()
def ollama_ensure_model(model: str, allow_pull: bool = False) -> dict:
    """Check that an Ollama model exists on OLLAMA_HOST; pull only when allow_pull=true.

    If the model is missing and allow_pull is false, returns needs_permission=true
    and a permission_prompt. Ask the user, then call again with allow_pull=true.
    """
    return _jsonable(ensure_ollama_model(model, allow_pull=allow_pull))


@mcp.tool()
def ollama_ensure_required_models(allow_pull: bool = False) -> dict:
    """Ensure default models (qwen2.5vl:32b, qwen2.5-coder:32b). Never pulls without allow_pull=true."""
    return _jsonable(ensure_required_models(allow_pull=allow_pull))


@mcp.tool()
def ecad_generate_netlist(script_code: str, workdir: str, export_spice: bool = True) -> dict:
    """Execute a SKiDL Python script; export KiCad netlist and optional SPICE .cir.

    Returns ok, net_count, component_count, spice_netlist_path, errors.
    """
    missing = require_deps("skidl")
    if missing:
        return _jsonable(missing)
    return _jsonable(generate_netlist(script_code, workdir, export_spice=export_spice))


@mcp.tool()
def ecad_run_spice_sim(
    netlist_or_asc_path: str,
    simulator: str = "auto",
    analysis_directive: str = "",
    assertions: list[dict] | None = None,
) -> dict:
    """Headless ngspice or LTspice batch sim with spicelib .raw metrics and assertions.

    simulator: 'ngspice' | 'ltspice' | 'auto'
    assertions example: [{"signal":"V(vout)","metric":"dc_steady","min":3.23,"max":3.37}]
    """
    missing = require_deps("spice", "spicelib")
    if missing:
        return _jsonable(missing)
    return _jsonable(
        run_spice_sim(
            netlist_or_asc_path,
            simulator=simulator,
            analysis_directive=analysis_directive,
            assertions=assertions,
        )
    )


@mcp.tool()
def ecad_place_and_route(script_code: str, board_path: str, auto_route: bool = True) -> dict:
    """Run pcbnew placement via KiCad bundled Python; optional Freerouting + zone pour."""
    missing = require_deps("kicad")
    if missing:
        return _jsonable(missing)
    return _jsonable(place_and_route(script_code, board_path, auto_route=auto_route))


@mcp.tool()
def ecad_run_drc_and_export(sch_path: str, pcb_path: str, export_dir: str) -> dict:
    """kicad-cli ERC+DRC (JSON). On zero violations export STEP, Gerbers, drill, BOM, CPL."""
    missing = require_deps("kicad_cli")
    if missing:
        return _jsonable(missing)
    return _jsonable(run_drc_and_export(sch_path, pcb_path, export_dir))


@mcp.tool()
def mcad_execute_build123d(
    script_code: str,
    export_stem: str,
    audit_tolerance: bool = True,
) -> dict:
    """Execute build123d algebra script expecting `result`; export STEP/STL; validity audit."""
    missing = require_deps("build123d")
    if missing:
        return _jsonable(missing)
    return _jsonable(execute_build123d(script_code, export_stem, audit_tolerance=audit_tolerance))


@mcp.tool()
def mcad_generate_enclosure_from_pcb(
    pcb_step_path: str,
    board_metadata_json: str,
    wall_thickness: float = 2.4,
    clearance: float = 0.5,
) -> dict:
    """Generate two-piece enclosure from PCB STEP + mounting/connector metadata JSON."""
    missing = require_deps("build123d")
    if missing:
        return _jsonable(missing)
    return _jsonable(
        generate_enclosure_from_pcb(
            pcb_step_path,
            board_metadata_json,
            wall_thickness=wall_thickness,
            clearance=clearance,
        )
    )


@mcp.tool()
def vlm_visual_inspect(
    step_or_pcb_path: str,
    design_intent: str,
    ollama_model: str = "qwen2.5vl:32b",
) -> dict:
    """Render iso/top/front/side PNGs and query Ollama VLM for assembly defects.

    Prefer design_review_cycle for the full prompt→feedback→refine loop.
    If the model is missing, returns needs_permission=true — ask the user, then
    ollama_ensure_model(model, allow_pull=true) before retrying.
    """
    missing = require_deps("ollama")
    if missing:
        return _jsonable(missing)
    return _jsonable(
        visual_inspect(step_or_pcb_path, design_intent, ollama_model=ollama_model)
    )


@mcp.tool()
def design_start_session(
    workdir: str,
    design_intent: str,
    artifact_path: str | None = None,
    metadata_json: str | None = None,
) -> dict:
    """Start a design-review session (intent, optional artifact/metadata)."""
    return _jsonable(
        start_session(
            workdir,
            design_intent,
            artifact_path=artifact_path,
            metadata_json=metadata_json,
        )
    )


@mcp.tool()
def design_session_status(workdir: str) -> dict:
    """Return iteration, status, pending refinements, and latest renders/critique."""
    return _jsonable(session_status(workdir))


@mcp.tool()
def design_record_feedback(workdir: str, feedback: str) -> dict:
    """Record human feedback to steer the next review/refine cycle."""
    return _jsonable(append_human_feedback(workdir, feedback))


@mcp.tool()
def design_render_review(
    artifact_path: str,
    export_dir: str | None = None,
    styles: list[str] | None = None,
    metadata_json: str | None = None,
) -> dict:
    """Render shaded, wireframe, and hidden-line multi-view PNGs plus SVG wireframe."""
    return _jsonable(
        render_review_pack(
            artifact_path,
            export_dir=export_dir,
            styles=styles,
            metadata=metadata_json,
        )
    )


@mcp.tool()
def design_review_cycle(
    workdir: str,
    artifact_path: str | None = None,
    design_intent: str | None = None,
    human_feedback: str | None = None,
    focus: str | None = None,
    styles: list[str] | None = None,
    metadata_json: str | None = None,
    vlm_model: str = "qwen2.5vl:32b",
    planner_model: str = "qwen2.5-coder:32b",
    skip_vlm: bool = False,
) -> dict:
    """One review iteration: render pack → VLM critique → refinement plan.

    Show renders + questions_for_user to the human. Apply `plan` with ECAD/MCAD
    tools, then call again until status is `approved`. Use skip_vlm=true to
    only render and wait for design_record_feedback.
    """
    return _jsonable(
        review_cycle(
            workdir,
            artifact_path=artifact_path,
            design_intent=design_intent,
            human_feedback=human_feedback,
            focus=focus,
            styles=styles,
            metadata_json=metadata_json,
            vlm_model=vlm_model,
            planner_model=planner_model,
            skip_vlm=skip_vlm,
        )
    )


def main() -> None:
    # Unbuffered stdio for MCP.
    try:
        sys.stdout.reconfigure(write_through=True)  # type: ignore[attr-defined]
        sys.stderr.reconfigure(write_through=True)  # type: ignore[attr-defined]
    except Exception:
        pass
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
