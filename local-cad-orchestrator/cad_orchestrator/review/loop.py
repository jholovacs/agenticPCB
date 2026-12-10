"""Prompt → render → feedback → refine loop for CAD/ECAD work."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cad_orchestrator.config import ToolchainConfig, load_config
from cad_orchestrator.review.critique import critique_renders, plan_refinements_from_text
from cad_orchestrator.review.render_pack import render_review_pack
from cad_orchestrator.review.session import (
    append_history,
    bump_iteration,
    load_session,
    new_session,
    save_session,
)


def start_session(
    workdir: str,
    design_intent: str,
    artifact_path: str | None = None,
    metadata_json: str | None = None,
) -> dict[str, Any]:
    """Create a design-review session under workdir."""
    meta = None
    if metadata_json:
        raw = metadata_json.strip()
        if raw.startswith("{"):
            meta = json.loads(raw)
        elif Path(raw).exists():
            meta = json.loads(Path(raw).read_text(encoding="utf-8"))
    session = new_session(
        workdir,
        design_intent,
        artifact_path=artifact_path,
        metadata=meta,
    )
    return {
        "ok": True,
        "session_id": session["id"],
        "workdir": session["workdir"],
        "iteration": session["iteration"],
        "status": session["status"],
        "design_intent": session["design_intent"],
        "message": "Session started. Call design_review_cycle after producing an artifact.",
    }


def session_status(workdir: str) -> dict[str, Any]:
    session = load_session(workdir)
    if not session:
        return {"ok": False, "errors": [f"No design_session.json in {workdir}"]}
    return {
        "ok": True,
        "session_id": session["id"],
        "workdir": session["workdir"],
        "iteration": session["iteration"],
        "status": session["status"],
        "design_intent": session["design_intent"],
        "artifact_path": session.get("artifact_path"),
        "pending_refinements": session.get("pending_refinements") or [],
        "human_feedback": session.get("human_feedback") or [],
        "latest_critique": session.get("latest_critique"),
        "latest_renders": session.get("latest_renders") or {},
        "history_len": len(session.get("history") or []),
    }


def append_human_feedback(workdir: str, feedback: str) -> dict[str, Any]:
    """Record user feedback for the next review/refine cycle."""
    session = load_session(workdir)
    if not session:
        return {"ok": False, "errors": [f"No session in {workdir} — call design_start_session first"]}
    note = feedback.strip()
    if not note:
        return {"ok": False, "errors": ["feedback is empty"]}
    session.setdefault("human_feedback", []).append({"text": note})
    session["status"] = "needs_feedback"
    append_history(session, {"event": "human_feedback", "text": note})
    save_session(session)
    return {
        "ok": True,
        "session_id": session["id"],
        "iteration": session["iteration"],
        "human_feedback": session["human_feedback"],
        "message": "Feedback recorded. Run design_review_cycle to critique and propose refinements.",
    }


def review_cycle(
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
    *,
    cfg: ToolchainConfig | None = None,
) -> dict[str, Any]:
    """One iteration: render review pack → VLM critique → refinement plan.

    Returns structured feedback the calling agent should show the user, then
    apply via ECAD/MCAD tools before the next cycle.
    """
    cfg = cfg or load_config()
    session = load_session(workdir)
    if not session:
        if not design_intent:
            return {
                "ok": False,
                "errors": ["No session and no design_intent — call design_start_session first"],
            }
        session = new_session(workdir, design_intent, artifact_path=artifact_path)

    if design_intent:
        session["design_intent"] = design_intent
    if artifact_path:
        session["artifact_path"] = artifact_path
    if metadata_json:
        raw = metadata_json.strip()
        if raw.startswith("{"):
            session["metadata"] = json.loads(raw)
        elif Path(raw).exists():
            session["metadata"] = json.loads(Path(raw).read_text(encoding="utf-8"))

    art = session.get("artifact_path")
    if not art or not Path(art).exists():
        return {
            "ok": False,
            "session_id": session["id"],
            "errors": [
                f"Artifact missing ({art}). Produce STEP/STL via mcad_* or ecad_run_drc_and_export first."
            ],
            "status": "blocked",
        }

    if human_feedback and human_feedback.strip():
        session.setdefault("human_feedback", []).append({"text": human_feedback.strip()})

    bump_iteration(session)
    render_dir = Path(session["workdir"]) / f"review_iter_{session['iteration']:03d}"
    pack = render_review_pack(
        art,
        export_dir=str(render_dir),
        styles=styles or ["shaded", "wireframe", "hidden_line"],
        metadata=session.get("metadata"),
    )
    session["latest_renders"] = {
        "styles": pack.get("styles") or {},
        "views_flat": pack.get("views_flat") or {},
        "svg_wireframe": pack.get("svg_wireframe"),
        "export_dir": pack.get("export_dir") or str(render_dir),
        "renderer": pack.get("renderer"),
    }
    append_history(
        session,
        {
            "event": "render",
            "export_dir": str(render_dir),
            "renderer": pack.get("renderer"),
            "svg_wireframe": pack.get("svg_wireframe"),
        },
    )

    latest_human = None
    if session.get("human_feedback"):
        latest_human = session["human_feedback"][-1].get("text")

    critique: dict[str, Any]
    plan: dict[str, Any]

    if skip_vlm:
        critique = {
            "ok": True,
            "pass": False,
            "summary": "VLM skipped — awaiting human feedback only.",
            "findings": [],
            "refinements": [],
            "questions_for_user": [
                "Review the shaded/wireframe images in the export_dir and reply with feedback."
            ],
            "skipped": True,
        }
        plan = {
            "ok": True,
            "status": "needs_user_input",
            "next_prompt": (
                "Show the user the review images (shaded + wireframe). "
                "Collect feedback, then call design_record_feedback and design_review_cycle again."
            ),
            "plan": [],
            "questions_for_user": critique["questions_for_user"],
        }
    else:
        critique = critique_renders(
            pack.get("views_flat") or pack.get("views") or {},
            session["design_intent"],
            human_feedback=latest_human,
            focus=focus,
            ollama_model=vlm_model,
            cfg=cfg,
        )
        if critique.get("needs_permission"):
            session["status"] = "blocked"
            save_session(session)
            return {
                "ok": False,
                "session_id": session["id"],
                "iteration": session["iteration"],
                "renders": session["latest_renders"],
                "critique": critique,
                "needs_permission": True,
                "permission_prompt": critique.get("permission_prompt"),
                "status": "blocked",
                "errors": critique.get("errors") or [],
            }

        plan = plan_refinements_from_text(
            session["design_intent"],
            critique,
            human_feedback=latest_human,
            ollama_model=planner_model,
            cfg=cfg,
        )
        if plan.get("needs_permission"):
            # Still return critique; planner model missing is non-fatal if critique has refinements.
            plan = {
                "ok": True,
                "status": "ready_to_refine" if critique.get("refinements") else "needs_user_input",
                "next_prompt": (
                    "Planner model missing; use critique.refinements directly. "
                    + (plan.get("permission_prompt") or "")
                ),
                "plan": list(critique.get("refinements") or []),
                "questions_for_user": list(critique.get("questions_for_user") or []),
                "warnings": plan.get("errors") or [],
            }

    session["latest_critique"] = {
        "pass": critique.get("pass"),
        "summary": critique.get("summary"),
        "findings": critique.get("findings"),
        "refinements": critique.get("refinements"),
    }
    merged_plan = list(plan.get("plan") or []) or list(critique.get("refinements") or [])
    session["pending_refinements"] = merged_plan

    if critique.get("pass") and not merged_plan and (plan.get("status") == "approved" or not latest_human):
        session["status"] = "approved"
    elif plan.get("status") == "needs_user_input" or critique.get("questions_for_user"):
        session["status"] = "needs_feedback"
    else:
        session["status"] = "refining"

    append_history(
        session,
        {
            "event": "critique",
            "pass": critique.get("pass"),
            "summary": critique.get("summary"),
            "finding_count": len(critique.get("findings") or []),
            "plan_count": len(merged_plan),
            "status": session["status"],
        },
    )
    save_session(session)

    # Human-facing next step for the MCP agent.
    next_prompt = plan.get("next_prompt") or ""
    if not next_prompt:
        if session["status"] == "approved":
            next_prompt = "Design review passed. Summarize for the user; no further refine cycle needed."
        elif session["status"] == "needs_feedback":
            next_prompt = (
                "Present the render paths and critique to the user. "
                "Ask the questions_for_user, then call design_record_feedback with their reply."
            )
        else:
            next_prompt = (
                "Apply pending_refinements using the appropriate ECAD/MCAD tools, "
                "update the artifact, then call design_review_cycle again."
            )

    return {
        "ok": bool(pack.get("ok")) and (bool(critique.get("ok")) or skip_vlm),
        "session_id": session["id"],
        "iteration": session["iteration"],
        "status": session["status"],
        "design_intent": session["design_intent"],
        "artifact_path": session.get("artifact_path"),
        "renders": session["latest_renders"],
        "critique": critique,
        "plan": merged_plan,
        "questions_for_user": list(
            dict.fromkeys(
                list(plan.get("questions_for_user") or [])
                + list(critique.get("questions_for_user") or [])
            )
        ),
        "next_prompt": next_prompt,
        "errors": list(pack.get("errors") or []) + list(critique.get("errors") or []),
        "warnings": list(pack.get("warnings") or []) + list(plan.get("warnings") or []),
    }
