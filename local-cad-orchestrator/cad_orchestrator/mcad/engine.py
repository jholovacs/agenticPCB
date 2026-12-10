"""Sandboxed build123d (algebra mode) executor + B-rep validity / sensitivity audit."""

from __future__ import annotations

import math
import traceback
from pathlib import Path
from typing import Any


def _bbox_tuple(shape: Any) -> tuple[float, float, float]:
    bb = shape.bounding_box()
    return (
        float(bb.max.X - bb.min.X),
        float(bb.max.Y - bb.min.Y),
        float(bb.max.Z - bb.min.Z),
    )


def _volume(shape: Any) -> float:
    try:
        return float(shape.volume)
    except Exception:  # noqa: BLE001
        return float("nan")


def _is_valid(shape: Any) -> bool:
    try:
        if hasattr(shape, "is_valid"):
            return bool(shape.is_valid)
    except Exception:  # noqa: BLE001
        pass
    try:
        # Touch volume/bbox as a weak validity probe.
        _ = shape.volume
        _ = shape.bounding_box()
        return True
    except Exception:  # noqa: BLE001
        return False


def _export_shape(shape: Any, stem: Path) -> dict[str, str]:
    from build123d import export_step, export_stl

    step = stem.with_suffix(".step")
    stl = stem.with_suffix(".stl")
    export_step(shape, str(step))
    export_stl(shape, str(stl))
    return {"step": str(step), "stl": str(stl)}


def _sensitivity_audit(ns: dict[str, Any], result: Any, tolerance: float = 0.05) -> dict[str, Any]:
    """Perturb numeric parameters flagged with AUDIT_PARAMS and recompute volume delta."""
    audit_params = ns.get("AUDIT_PARAMS") or ns.get("audit_params") or []
    if not isinstance(audit_params, (list, tuple)) or not audit_params:
        return {"ran": False, "stable": True, "details": []}

    build_fn = ns.get("build") or ns.get("rebuild")
    if not callable(build_fn):
        return {
            "ran": False,
            "stable": True,
            "details": [],
            "warning": "AUDIT_PARAMS set but no build()/rebuild() callable found",
        }

    baseline_vol = _volume(result)
    details: list[dict[str, Any]] = []
    stable = True
    for name in audit_params:
        if name not in ns or not isinstance(ns[name], (int, float)):
            details.append({"param": name, "error": "missing or non-numeric"})
            stable = False
            continue
        original = ns[name]
        try:
            ns[name] = float(original) * (1.0 + tolerance)
            perturbed = build_fn()
            vol = _volume(perturbed)
            rel = abs(vol - baseline_vol) / max(abs(baseline_vol), 1e-9)
            entry = {
                "param": name,
                "original": float(original),
                "perturbed": float(ns[name]),
                "volume_baseline": baseline_vol,
                "volume_perturbed": vol,
                "rel_delta": rel,
            }
            # Extremely large relative swings suggest brittle boolean topology.
            if rel > 10.0 or math.isnan(vol):
                entry["brittle"] = True
                stable = False
            details.append(entry)
        except Exception as exc:  # noqa: BLE001
            details.append({"param": name, "error": str(exc)})
            stable = False
        finally:
            ns[name] = original
    return {"ran": True, "stable": stable, "details": details, "tolerance": tolerance}


def execute_build123d(
    script_code: str,
    export_stem: str,
    audit_tolerance: bool = True,
) -> dict[str, Any]:
    """Execute build123d algebra-mode script; expect `result` Part/Compound."""
    stem = Path(export_stem).expanduser().resolve()
    stem.parent.mkdir(parents=True, exist_ok=True)

    errors: list[str] = []
    warnings: list[str] = []

    try:
        import build123d as bd
        from build123d import BuildPart, BuildSketch, Compound, Location, Part, Vector  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "valid": False,
            "watertight": False,
            "volume": None,
            "bbox_mm": None,
            "exports": {},
            "sensitivity": {},
            "errors": [f"build123d import failed: {exc}"],
        }

    ns: dict[str, Any] = {
        "__name__": "__build123d_user__",
        "build123d": bd,
        "bd": bd,
    }
    # Star-import common algebra names into namespace for convenience.
    try:
        exec("from build123d import *", ns, ns)  # noqa: S102
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"from build123d import * failed: {exc}")

    try:
        exec(compile(script_code, str(stem.with_suffix(".py")), "exec"), ns, ns)  # noqa: S102
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "valid": False,
            "watertight": False,
            "volume": None,
            "bbox_mm": None,
            "exports": {},
            "sensitivity": {},
            "errors": [f"{type(exc).__name__}: {exc}", traceback.format_exc()],
        }

    result = ns.get("result")
    if result is None:
        return {
            "ok": False,
            "valid": False,
            "watertight": False,
            "volume": None,
            "bbox_mm": None,
            "exports": {},
            "sensitivity": {},
            "errors": ["Script must define `result` as a Part or Compound"],
        }

    valid = _is_valid(result)
    volume = _volume(result)
    try:
        dx, dy, dz = _bbox_tuple(result)
        bbox = {"dx": dx, "dy": dy, "dz": dz}
    except Exception as exc:  # noqa: BLE001
        bbox = None
        errors.append(f"bbox failed: {exc}")
        valid = False

    # Manifold / watertight heuristic: positive finite volume + valid flag.
    watertight = bool(valid and volume is not None and volume > 0 and math.isfinite(volume))
    if not watertight:
        errors.append("Shape failed watertight/manifold heuristic (volume<=0 or invalid)")

    exports: dict[str, str] = {}
    try:
        exports = _export_shape(result, stem)
        for kind, path in exports.items():
            p = Path(path)
            if not p.exists() or p.stat().st_size == 0:
                errors.append(f"{kind} export empty: {path}")
                watertight = False
    except Exception as exc:  # noqa: BLE001
        errors.append(f"export failed: {exc}")
        errors.append(traceback.format_exc())

    sensitivity: dict[str, Any] = {}
    if audit_tolerance:
        try:
            sensitivity = _sensitivity_audit(ns, result)
            if sensitivity.get("ran") and not sensitivity.get("stable", True):
                warnings.append("Parametric sensitivity audit flagged brittle geometry")
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"sensitivity audit failed: {exc}")

    ok = valid and watertight and bool(exports.get("step")) and bool(exports.get("stl")) and not errors
    return {
        "ok": ok,
        "valid": valid,
        "watertight": watertight,
        "volume": volume,
        "bbox_mm": bbox,
        "exports": exports,
        "sensitivity": sensitivity,
        "errors": errors,
        "warnings": warnings,
    }
