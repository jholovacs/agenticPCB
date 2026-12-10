"""Ollama VLM (qwen2.5vl) visual audit client.

Host comes from OLLAMA_HOST (env or project `.env`). Missing models are not
auto-pulled; callers must obtain permission then call ensure_ollama_model(..., allow_pull=True).
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Iterable

import httpx

from cad_orchestrator.config import ToolchainConfig, load_config
from cad_orchestrator.mcad.render import render_views


def probe_ollama(host: str, timeout: float = 3.0) -> dict[str, Any]:
    """Return reachability + model tags for an Ollama HTTP endpoint."""
    base = host.rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = f"http://{base}"
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(f"{base}/api/tags")
            if r.status_code != 200:
                return {"ok": False, "error": f"HTTP {r.status_code}", "models": [], "host": base}
            data = r.json()
            models = [m.get("name") for m in data.get("models", []) if m.get("name")]
            return {"ok": True, "models": models, "error": None, "host": base}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "models": [], "host": base}


def model_available(model: str, installed: Iterable[str]) -> bool:
    """True if model name matches an installed tag (exact or prefix before digest)."""
    model = model.strip()
    installed_list = list(installed)
    if model in installed_list:
        return True
    # Ollama tags sometimes appear as name:tag or name:tag-digest
    for tag in installed_list:
        if tag == model or tag.startswith(model + "-") or tag.startswith(model + "@"):
            return True
        # Allow requesting "qwen2.5vl:32b" when server lists "qwen2.5vl:32b-q4_K_M" etc.
        if tag.startswith(model):
            return True
        # Allow short name match when only one tag family exists
        if model.split(":")[0] and tag.split(":")[0] == model.split(":")[0] and ":" in model:
            if tag.split(":")[1].startswith(model.split(":")[1]):
                return True
    return False


def _encode_image(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _parse_vlm_json(text: str) -> dict[str, Any]:
    text = text.strip()
    # Strip markdown fences if present.
    if "```" in text:
        parts = text.split("```")
        for part in parts:
            part = part.strip()
            if part.startswith("json"):
                part = part[4:].strip()
            if part.startswith("{"):
                text = part
                break
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Attempt to extract first {...} block
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                pass
    return {
        "pass": False,
        "findings": [{"severity": "parse_error", "detail": text[:2000]}],
        "raw": text[:4000],
    }


def visual_inspect(
    step_or_pcb_path: str,
    design_intent: str,
    ollama_model: str = "qwen2.5vl:32b",
    *,
    cfg: ToolchainConfig | None = None,
    render_dir: str | None = None,
) -> dict[str, Any]:
    """Render multi-view PNGs and query remote/local Ollama VLM for defects."""
    cfg = cfg or load_config()
    host = cfg.ollama_host
    errors: list[str] = []
    warnings: list[str] = list(cfg.warnings)

    render = render_views(step_or_pcb_path, export_dir=render_dir)
    if not render.get("ok"):
        return {
            "ok": False,
            "pass": False,
            "views": render.get("views") or {},
            "findings": [],
            "errors": render.get("errors") or ["render failed"],
            "warnings": warnings + list(render.get("warnings") or []),
            "ollama_host": host,
            "model": ollama_model,
        }
    warnings.extend(render.get("warnings") or [])
    views: dict[str, str] = render["views"]

    probe = probe_ollama(host)
    if not probe["ok"]:
        return {
            "ok": False,
            "pass": False,
            "views": views,
            "findings": [
                {
                    "severity": "ollama_unreachable",
                    "detail": (
                        f"OLLAMA_HOST={host} not reachable ({probe.get('error')}). "
                        "Set OLLAMA_HOST in .env and ensure Ollama is running."
                    ),
                }
            ],
            "errors": [f"Ollama unreachable at {host}: {probe.get('error')}"],
            "warnings": warnings,
            "ollama_host": host,
            "model": ollama_model,
            "reachable": False,
        }

    installed = list(probe.get("models") or [])
    if not model_available(ollama_model, installed):
        return {
            "ok": False,
            "pass": False,
            "views": views,
            "findings": [
                {
                    "severity": "model_missing",
                    "detail": (
                        f"Model '{ollama_model}' is not installed on {host}. "
                        "Ask the user for permission, then call ollama_ensure_model "
                        f"with model='{ollama_model}' and allow_pull=true."
                    ),
                }
            ],
            "errors": [f"Model '{ollama_model}' missing on {host}"],
            "warnings": warnings,
            "ollama_host": host,
            "model": ollama_model,
            "reachable": True,
            "needs_permission": True,
            "permission_prompt": (
                f"May I pull/install Ollama model '{ollama_model}' onto {host}?"
            ),
            "models": installed,
        }

    prompt = (
        "You are a manufacturing QA inspector for PCB assemblies and 3D-printed enclosures. "
        "Inspect the attached multi-view images. Design intent:\n"
        f"{design_intent}\n\n"
        "Detect: floating/detached parts, inverted connectors, blocked ports/cutouts, "
        "silkscreen collisions, enclosure interference, missing mounting bosses, "
        "or obvious geometric absurdities.\n"
        "Respond with ONLY JSON of the form:\n"
        '{"pass": bool, "findings": [{"severity": str, "view": str, "detail": str}], '
        '"summary": str}'
    )

    # Ollama /api/chat supports multiple images on a single user message.
    images_b64 = []
    view_order = []
    for name, path in views.items():
        p = Path(path)
        if p.exists():
            images_b64.append(_encode_image(p))
            view_order.append(name)

    payload = {
        "model": ollama_model,
        "stream": False,
        "format": "json",
        "messages": [
            {
                "role": "user",
                "content": prompt + "\nViews in order: " + ", ".join(view_order),
                "images": images_b64,
            }
        ],
    }

    try:
        with httpx.Client(timeout=180.0) as client:
            resp = client.post(f"{host.rstrip('/')}/api/chat", json=payload)
            if resp.status_code != 200:
                errors.append(f"Ollama chat HTTP {resp.status_code}: {resp.text[:1000]}")
                return {
                    "ok": False,
                    "pass": False,
                    "views": views,
                    "findings": [],
                    "errors": errors,
                    "warnings": warnings,
                    "ollama_host": host,
                    "model": ollama_model,
                    "reachable": True,
                }
            body = resp.json()
            content = (body.get("message") or {}).get("content") or body.get("response") or ""
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "pass": False,
            "views": views,
            "findings": [],
            "errors": [f"Ollama chat failed: {exc}"],
            "warnings": warnings,
            "ollama_host": host,
            "model": ollama_model,
            "reachable": True,
        }

    parsed = _parse_vlm_json(content)
    passed = bool(parsed.get("pass"))
    findings = list(parsed.get("findings") or [])
    return {
        "ok": True,
        "pass": passed and not findings,
        "views": views,
        "findings": findings,
        "summary": parsed.get("summary"),
        "errors": errors,
        "warnings": warnings,
        "ollama_host": host,
        "model": ollama_model,
        "reachable": True,
        "raw": parsed.get("raw"),
    }
