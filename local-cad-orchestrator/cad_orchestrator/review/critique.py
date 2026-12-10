"""Structured design critique via Ollama VLM (+ optional text refinement planner)."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx

from cad_orchestrator.config import ToolchainConfig, load_config
from cad_orchestrator.vlm.inspector import model_available, probe_ollama


def _encode(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _parse_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if "```" in text:
        for part in text.split("```"):
            part = part.strip()
            if part.startswith("json"):
                part = part[4:].strip()
            if part.startswith("{"):
                text = part
                break
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                pass
    return {
        "pass": False,
        "findings": [{"severity": "parse_error", "detail": text[:2000]}],
        "refinements": [],
        "summary": text[:1000],
        "raw": text[:4000],
    }


def critique_renders(
    image_paths: dict[str, str],
    design_intent: str,
    *,
    human_feedback: str | None = None,
    focus: str | None = None,
    ollama_model: str = "qwen2.5vl:32b",
    cfg: ToolchainConfig | None = None,
) -> dict[str, Any]:
    """Ask the VLM to critique multi-view renders and propose refinements."""
    cfg = cfg or load_config()
    host = cfg.ollama_host.rstrip("/")
    probe = probe_ollama(host)
    if not probe.get("ok"):
        return {
            "ok": False,
            "pass": False,
            "needs_permission": False,
            "findings": [],
            "refinements": [],
            "errors": [f"Ollama unreachable at {host}: {probe.get('error')}"],
            "ollama_host": host,
            "model": ollama_model,
        }

    installed = list(probe.get("models") or [])
    if not model_available(ollama_model, installed):
        return {
            "ok": False,
            "pass": False,
            "needs_permission": True,
            "permission_prompt": f"May I pull/install Ollama model '{ollama_model}' onto {host}?",
            "findings": [],
            "refinements": [],
            "errors": [f"Model '{ollama_model}' missing on {host}"],
            "ollama_host": host,
            "model": ollama_model,
            "models": installed,
        }

    # Prefer a mix of shaded + wireframe if available.
    preferred_keys = [
        "shaded_iso",
        "wireframe_iso",
        "hidden_line_iso",
        "shaded_top",
        "wireframe_top",
        "iso",
        "top",
        "front",
        "side",
    ]
    ordered: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for key in preferred_keys:
        p = image_paths.get(key)
        if p and p not in seen and Path(p).exists():
            ordered.append((key, Path(p)))
            seen.add(p)
    for key, p in image_paths.items():
        if p not in seen and Path(p).exists() and str(p).lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            ordered.append((key, Path(p)))
            seen.add(p)
            if len(ordered) >= 8:
                break

    if not ordered:
        return {
            "ok": False,
            "pass": False,
            "findings": [{"severity": "no_images", "detail": "No review images available"}],
            "refinements": [],
            "errors": ["No images to critique"],
            "ollama_host": host,
            "model": ollama_model,
        }

    feedback_block = f"\nHuman feedback to honor:\n{human_feedback}\n" if human_feedback else ""
    focus_block = f"\nFocus areas: {focus}\n" if focus else ""
    prompt = (
        "You are a senior PCB + enclosure design reviewer.\n"
        f"Design intent:\n{design_intent}\n"
        f"{feedback_block}{focus_block}\n"
        "Images include shaded 3D views and/or wireframes. "
        "Critique manufacturability, clearances, connector access, mounting bosses, "
        "lid fit, silkscreen collisions, floating geometry, and intent mismatch.\n"
        "Respond with ONLY JSON:\n"
        "{\n"
        '  "pass": bool,\n'
        '  "summary": str,\n'
        '  "findings": [{"severity": str, "view": str, "detail": str, "severity": "low|med|high"}],\n'
        '  "refinements": [{"id": str, "domain": "ecad|mcad|mechanical|cosmetic|docs", '
        '"action": str, "detail": str, "priority": "low|med|high"}],\n'
        '  "questions_for_user": [str]\n'
        "}\n"
        "Views attached in order: " + ", ".join(k for k, _ in ordered)
    )

    payload = {
        "model": ollama_model,
        "stream": False,
        "format": "json",
        "messages": [
            {
                "role": "user",
                "content": prompt,
                "images": [_encode(p) for _, p in ordered],
            }
        ],
    }

    try:
        with httpx.Client(timeout=240.0) as client:
            resp = client.post(f"{host}/api/chat", json=payload)
            if resp.status_code != 200:
                return {
                    "ok": False,
                    "pass": False,
                    "findings": [],
                    "refinements": [],
                    "errors": [f"Ollama chat HTTP {resp.status_code}: {resp.text[:1000]}"],
                    "ollama_host": host,
                    "model": ollama_model,
                }
            content = (resp.json().get("message") or {}).get("content") or ""
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "pass": False,
            "findings": [],
            "refinements": [],
            "errors": [f"critique failed: {exc}"],
            "ollama_host": host,
            "model": ollama_model,
        }

    parsed = _parse_json(content)
    findings = list(parsed.get("findings") or [])
    refinements = list(parsed.get("refinements") or [])
    passed = bool(parsed.get("pass")) and not any(
        (f.get("severity") or "").lower() == "high" for f in findings
    )
    return {
        "ok": True,
        "pass": passed,
        "summary": parsed.get("summary"),
        "findings": findings,
        "refinements": refinements,
        "questions_for_user": list(parsed.get("questions_for_user") or []),
        "images_used": [k for k, _ in ordered],
        "errors": [],
        "ollama_host": host,
        "model": ollama_model,
        "raw": parsed.get("raw"),
    }


def plan_refinements_from_text(
    design_intent: str,
    critique: dict[str, Any],
    human_feedback: str | None = None,
    *,
    ollama_model: str = "qwen2.5-coder:32b",
    cfg: ToolchainConfig | None = None,
) -> dict[str, Any]:
    """Turn critique + human notes into an ordered actionable refinement plan via text LLM."""
    cfg = cfg or load_config()
    host = cfg.ollama_host.rstrip("/")
    probe = probe_ollama(host)
    if not probe.get("ok"):
        return {
            "ok": False,
            "needs_permission": False,
            "plan": [],
            "errors": [f"Ollama unreachable: {probe.get('error')}"],
        }

    installed = list(probe.get("models") or [])
    # Fall back to any installed large text model if coder tag missing.
    model = ollama_model
    if not model_available(model, installed):
        for cand in ("qwen2.5:72b", "qwen3:14b"):
            if model_available(cand, installed):
                model = cand
                break
        else:
            return {
                "ok": False,
                "needs_permission": True,
                "permission_prompt": f"May I pull/install Ollama model '{ollama_model}' onto {host}?",
                "plan": [],
                "errors": [f"Model '{ollama_model}' missing"],
                "model": ollama_model,
            }

    prompt = (
        "You convert design critique into a concrete refinement plan for a CAD/ECAD agent.\n"
        f"Design intent:\n{design_intent}\n\n"
        f"Critique JSON:\n{json.dumps({k: critique.get(k) for k in ('summary', 'findings', 'refinements')}, indent=2)}\n\n"
        f"Human feedback:\n{human_feedback or '(none)'}\n\n"
        "Return ONLY JSON:\n"
        "{\n"
        '  "status": "needs_user_input" | "ready_to_refine" | "approved",\n'
        '  "next_prompt": str,\n'
        '  "plan": [{"id": str, "domain": "ecad|mcad|mechanical|cosmetic", '
        '"tool_hint": str, "action": str, "detail": str, "priority": "low|med|high"}],\n'
        '  "questions_for_user": [str]\n'
        "}"
    )
    payload = {
        "model": model,
        "stream": False,
        "format": "json",
        "messages": [{"role": "user", "content": prompt}],
    }
    try:
        with httpx.Client(timeout=180.0) as client:
            resp = client.post(f"{host}/api/chat", json=payload)
            if resp.status_code != 200:
                return {
                    "ok": False,
                    "plan": [],
                    "errors": [f"HTTP {resp.status_code}: {resp.text[:800]}"],
                    "model": model,
                }
            content = (resp.json().get("message") or {}).get("content") or ""
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "plan": [], "errors": [str(exc)], "model": model}

    parsed = _parse_json(content)
    return {
        "ok": True,
        "status": parsed.get("status") or "ready_to_refine",
        "next_prompt": parsed.get("next_prompt") or "",
        "plan": list(parsed.get("plan") or parsed.get("refinements") or []),
        "questions_for_user": list(parsed.get("questions_for_user") or []),
        "model": model,
        "errors": [],
    }
