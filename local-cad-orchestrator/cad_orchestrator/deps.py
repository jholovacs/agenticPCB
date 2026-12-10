"""Dependency diagnosis: missing CAD tools and Ollama models (with pull permission)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable

import httpx

from cad_orchestrator.config import ToolchainConfig, load_config
from cad_orchestrator.vlm.inspector import model_available, probe_ollama

# Models this orchestrator expects for code-gen / VLM closed-loop work.
REQUIRED_OLLAMA_MODELS = (
    "qwen2.5vl:32b",
    "qwen2.5-coder:32b",
)
OPTIONAL_OLLAMA_MODELS = (
    "qwen2.5:72b",
)


@dataclass(frozen=True)
class Dependency:
    id: str
    name: str
    required: bool
    present: bool
    path: str | None
    hint: str
    category: str  # "ecad" | "spice" | "mcad" | "route" | "vlm" | "runtime"


def _dep(
    *,
    id: str,
    name: str,
    required: bool,
    present: bool,
    path: Any,
    hint: str,
    category: str,
) -> dict[str, Any]:
    return {
        "id": id,
        "name": name,
        "required": required,
        "present": present,
        "path": str(path) if path else None,
        "hint": hint,
        "category": category,
    }


def diagnose_toolchain(cfg: ToolchainConfig | None = None) -> dict[str, Any]:
    """Return structured presence/absence of support software (KiCad, SPICE, etc.)."""
    import os

    cfg = cfg or load_config()
    # Seed KiCad library paths before importing SKiDL to avoid noisy missing-env warnings.
    for key, value in cfg.kicad_env().items():
        os.environ.setdefault(key, value)

    ollama = probe_ollama(cfg.ollama_host)

    # Optional Python packages used by MCAD / render.
    build123d_ok = False
    try:
        import build123d  # noqa: F401

        build123d_ok = True
    except Exception:
        build123d_ok = False

    skidl_ok = False
    try:
        import skidl  # noqa: F401

        skidl_ok = True
    except Exception:
        skidl_ok = False

    spicelib_ok = False
    try:
        import spicelib  # noqa: F401

        spicelib_ok = True
    except Exception:
        spicelib_ok = False

    java_ok = False
    try:
        import shutil

        java_ok = shutil.which("java") is not None
    except Exception:
        java_ok = False

    spice_ok = cfg.has_ngspice or cfg.has_ltspice

    deps = [
        _dep(
            id="kicad_cli",
            name="KiCad CLI (kicad-cli)",
            required=True,
            present=cfg.kicad_cli is not None,
            path=cfg.kicad_cli,
            hint="Install KiCad 10+ and/or set KICAD_CLI_PATH to the kicad-cli binary.",
            category="ecad",
        ),
        _dep(
            id="kicad_python",
            name="KiCad bundled Python (pcbnew)",
            required=True,
            present=cfg.kicad_python is not None,
            path=cfg.kicad_python,
            hint="Install KiCad 10+ and/or set KICAD_PYTHON_PATH to KiCad's python.exe/python3.",
            category="ecad",
        ),
        _dep(
            id="kicad_symbols",
            name="KiCad symbol libraries",
            required=True,
            present=cfg.kicad_symbol_dir is not None,
            path=cfg.kicad_symbol_dir,
            hint="Set KICAD_SYMBOL_DIR / KICAD10_SYMBOL_DIR to KiCad's symbols folder.",
            category="ecad",
        ),
        _dep(
            id="ngspice",
            name="ngspice CLI",
            required=False,
            present=cfg.has_ngspice,
            path=cfg.ngspice,
            hint="Install standalone ngspice and set NGSPICE_PATH (Windows KiCad ships DLL only).",
            category="spice",
        ),
        _dep(
            id="ltspice",
            name="LTspice",
            required=False,
            present=cfg.has_ltspice,
            path=cfg.ltspice,
            hint="Install Analog Devices LTspice and/or set LTSPICE_PATH.",
            category="spice",
        ),
        _dep(
            id="spice_any",
            name="Any SPICE simulator (ngspice or LTspice)",
            required=True,
            present=spice_ok,
            path=cfg.ngspice or cfg.ltspice,
            hint="Install ngspice and/or LTspice so Stage 2 simulations can run.",
            category="spice",
        ),
        _dep(
            id="freerouting",
            name="Freerouting JAR",
            required=False,
            present=cfg.has_freerouting,
            path=cfg.freerouting_jar,
            hint="Download freerouting.jar and set FREEROUTING_JAR (auto-route optional).",
            category="route",
        ),
        _dep(
            id="java",
            name="Java runtime (for Freerouting)",
            required=False,
            present=java_ok,
            path=None,
            hint="Install a JRE/JDK if you want Freerouting auto-route.",
            category="route",
        ),
        _dep(
            id="skidl",
            name="Python package: skidl",
            required=True,
            present=skidl_ok,
            path=None,
            hint="uv sync / pip install skidl",
            category="runtime",
        ),
        _dep(
            id="spicelib",
            name="Python package: spicelib",
            required=True,
            present=spicelib_ok,
            path=None,
            hint="uv sync / pip install spicelib",
            category="runtime",
        ),
        _dep(
            id="build123d",
            name="Python package: build123d",
            required=True,
            present=build123d_ok,
            path=None,
            hint="uv sync / pip install build123d",
            category="mcad",
        ),
        _dep(
            id="ollama",
            name=f"Ollama API ({cfg.ollama_host})",
            required=True,
            present=bool(ollama.get("ok")),
            path=cfg.ollama_host,
            hint=(
                f"Start Ollama or set OLLAMA_HOST in .env. "
                f"Last error: {ollama.get('error')}"
            ),
            category="vlm",
        ),
    ]

    missing = [d for d in deps if not d["present"]]
    missing_required = [d for d in missing if d["required"]]
    missing_optional = [d for d in missing if not d["required"]]

    models_present = list(ollama.get("models") or [])
    model_status = []
    for name in REQUIRED_OLLAMA_MODELS:
        ok = model_available(name, models_present)
        model_status.append(
            {
                "model": name,
                "required": True,
                "present": ok,
                "needs_permission_to_install": not ok and bool(ollama.get("ok")),
            }
        )
    for name in OPTIONAL_OLLAMA_MODELS:
        ok = model_available(name, models_present)
        model_status.append(
            {
                "model": name,
                "required": False,
                "present": ok,
                "needs_permission_to_install": not ok and bool(ollama.get("ok")),
            }
        )

    return {
        "ok": len(missing_required) == 0,
        "ollama_host": cfg.ollama_host,
        "ollama_reachable": bool(ollama.get("ok")),
        "ollama_models": models_present,
        "dependencies": deps,
        "missing_required": missing_required,
        "missing_optional": missing_optional,
        "models": model_status,
        "models_needing_install": [
            m["model"] for m in model_status if m.get("needs_permission_to_install")
        ],
        "warnings": list(cfg.warnings),
        "message": (
            "All required support software detected."
            if not missing_required
            else "Missing required support software: "
            + ", ".join(d["name"] for d in missing_required)
        ),
    }


def require_deps(
    *dep_ids: str,
    cfg: ToolchainConfig | None = None,
) -> dict[str, Any] | None:
    """Return an error payload if any named dependency is missing; else None."""
    report = diagnose_toolchain(cfg)
    by_id = {d["id"]: d for d in report["dependencies"]}
    missing = []
    for dep_id in dep_ids:
        d = by_id.get(dep_id)
        if d is not None and not d["present"]:
            missing.append(d)
        elif dep_id == "kicad":
            for kid in ("kicad_cli", "kicad_python"):
                kd = by_id.get(kid)
                if kd is not None and not kd["present"] and kd not in missing:
                    missing.append(kd)
        elif dep_id == "spice":
            kd = by_id.get("spice_any")
            if kd is not None and not kd["present"]:
                missing.append(kd)
    if not missing:
        return None
    return {
        "ok": False,
        "error": "missing_dependencies",
        "missing": missing,
        "hint": "Call toolchain_status / diagnose_dependencies, install the missing software, then retry.",
        "errors": [f"Missing {d['name']}: {d['hint']}" for d in missing],
    }


def ensure_ollama_model(
    model: str,
    *,
    allow_pull: bool = False,
    cfg: ToolchainConfig | None = None,
    timeout: float = 3.0,
    pull_timeout: float = 3600.0,
) -> dict[str, Any]:
    """Check that an Ollama model exists; optionally pull after explicit permission.

    When the model is missing and ``allow_pull`` is False, returns
    ``needs_permission=True`` so the calling agent can ask the user before
    calling again with ``allow_pull=True``.
    """
    cfg = cfg or load_config()
    host = cfg.ollama_host.rstrip("/")
    probe = probe_ollama(host, timeout=timeout)
    if not probe.get("ok"):
        return {
            "ok": False,
            "model": model,
            "present": False,
            "needs_permission": False,
            "pulled": False,
            "ollama_host": host,
            "errors": [f"Ollama unreachable at {host}: {probe.get('error')}"],
            "message": "Cannot install models until OLLAMA_HOST is reachable.",
        }

    models = list(probe.get("models") or [])
    if model_available(model, models):
        return {
            "ok": True,
            "model": model,
            "present": True,
            "needs_permission": False,
            "pulled": False,
            "ollama_host": host,
            "models": models,
            "errors": [],
            "message": f"Model '{model}' is already available on {host}.",
        }

    if not allow_pull:
        return {
            "ok": False,
            "model": model,
            "present": False,
            "needs_permission": True,
            "action": "ollama_pull",
            "pulled": False,
            "ollama_host": host,
            "models": models,
            "errors": [f"Model '{model}' is not installed on {host}."],
            "message": (
                f"Model '{model}' is missing on {host}. "
                "Ask the user for permission to download/install it, then call "
                "ensure_ollama_model (or ollama_ensure_model) again with allow_pull=true."
            ),
            "permission_prompt": (
                f"May I pull/install Ollama model '{model}' onto {host}? "
                "This can be large and may take several minutes."
            ),
        }

    # Explicit permission granted — pull via Ollama HTTP API.
    try:
        status_lines: list[str] = []
        with httpx.Client(timeout=pull_timeout) as client:
            with client.stream(
                "POST",
                f"{host}/api/pull",
                json={"name": model, "stream": True},
            ) as resp:
                if resp.status_code != 200:
                    body = resp.read().decode("utf-8", errors="replace")
                    return {
                        "ok": False,
                        "model": model,
                        "present": False,
                        "needs_permission": False,
                        "pulled": False,
                        "ollama_host": host,
                        "errors": [f"Pull HTTP {resp.status_code}: {body[:1000]}"],
                        "message": f"Failed to pull '{model}'.",
                    }
                for line in resp.iter_lines():
                    if not line:
                        continue
                    try:
                        evt = json.loads(line)
                    except json.JSONDecodeError:
                        status_lines.append(line[:200])
                        continue
                    status = evt.get("status") or evt.get("error")
                    if status:
                        status_lines.append(str(status))
                    if evt.get("error"):
                        return {
                            "ok": False,
                            "model": model,
                            "present": False,
                            "needs_permission": False,
                            "pulled": False,
                            "ollama_host": host,
                            "errors": [str(evt["error"])],
                            "status": status_lines[-20:],
                            "message": f"Pull failed for '{model}'.",
                        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "model": model,
            "present": False,
            "needs_permission": False,
            "pulled": False,
            "ollama_host": host,
            "errors": [f"{type(exc).__name__}: {exc}"],
            "message": f"Pull failed for '{model}'.",
        }

    probe2 = probe_ollama(host, timeout=timeout)
    models2 = list(probe2.get("models") or [])
    present = model_available(model, models2)
    return {
        "ok": present,
        "model": model,
        "present": present,
        "needs_permission": False,
        "pulled": True,
        "ollama_host": host,
        "models": models2,
        "status": status_lines[-30:],
        "errors": [] if present else [f"Pull finished but '{model}' still not listed"],
        "message": (
            f"Pulled '{model}' onto {host}."
            if present
            else f"Pull completed but '{model}' is still missing from tags."
        ),
    }


def ensure_required_models(
    models: Iterable[str] | None = None,
    *,
    allow_pull: bool = False,
    cfg: ToolchainConfig | None = None,
) -> dict[str, Any]:
    """Ensure a set of models; never pulls without allow_pull=True."""
    wanted = list(models) if models is not None else list(REQUIRED_OLLAMA_MODELS)
    results = [
        ensure_ollama_model(m, allow_pull=allow_pull, cfg=cfg) for m in wanted
    ]
    needing = [r for r in results if r.get("needs_permission")]
    failed = [r for r in results if not r.get("ok") and not r.get("needs_permission")]
    return {
        "ok": all(r.get("ok") for r in results),
        "results": results,
        "needs_permission": bool(needing),
        "permission_prompts": [r.get("permission_prompt") for r in needing if r.get("permission_prompt")],
        "models_needing_install": [r["model"] for r in needing],
        "errors": [e for r in failed for e in (r.get("errors") or [])],
        "message": (
            "All requested models present."
            if all(r.get("ok") for r in results)
            else (
                "User permission required to install: "
                + ", ".join(r["model"] for r in needing)
                if needing
                else "One or more model checks failed."
            )
        ),
    }
