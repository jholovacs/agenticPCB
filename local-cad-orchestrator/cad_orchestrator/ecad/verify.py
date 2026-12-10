"""kicad-cli ERC/DRC + Gerber/BOM/CPL/STEP export with JSON violation parsing."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from cad_orchestrator.config import ToolchainConfig, load_config


def _run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _parse_violations(json_path: Path) -> list[dict[str, Any]]:
    if not json_path.exists():
        return []
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return [{"severity": "parse_error", "message": f"Invalid JSON in {json_path}"}]

    violations: list[dict[str, Any]] = []

    # KiCad 8+/9+/10 JSON schemas vary slightly; normalize.
    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            # Common shapes: {"violations":[...]} or nested under sheets/boards
            if "violations" in obj and isinstance(obj["violations"], list):
                for v in obj["violations"]:
                    violations.append(_normalize_violation(v))
            if "sheets" in obj and isinstance(obj["sheets"], list):
                for sheet in obj["sheets"]:
                    walk(sheet)
            if "units" in obj and isinstance(obj["units"], list):
                for unit in obj["units"]:
                    walk(unit)
            # Some reports use "reports"
            if "reports" in obj and isinstance(obj["reports"], list):
                for r in obj["reports"]:
                    walk(r)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(data)
    # Deduplicate by message+type+coord
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for v in violations:
        key = json.dumps(v, sort_keys=True)
        if key not in seen:
            seen.add(key)
            unique.append(v)
    return unique


def _normalize_violation(v: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": v.get("type") or v.get("severity") or v.get("severityName") or "unknown",
        "severity": v.get("severity") or v.get("rule") or v.get("type") or "",
        "severity_name": v.get("rule") or v.get("severity") or v.get("description") or "",
        "severity": v.get("severity") or "",
        "message": v.get("description") or v.get("message") or v.get("title") or "",
        "excluded": bool(v.get("excluded", False)),
        "items": [],
    }
    items = v.get("items") or v.get("affectedItems") or []
    for item in items:
        if not isinstance(item, dict):
            continue
        pos = item.get("pos") or item.get("position") or {}
        out["items"].append(
            {
                "description": item.get("description") or item.get("message") or "",
                "x_mm": _coord_to_mm(pos.get("x")),
                "y_mm": _coord_to_mm(pos.get("y")),
            }
        )
    if not out["message"] and out["items"]:
        out["message"] = out["items"][0].get("description") or ""
    return out


def _coord_to_mm(value: Any) -> float | None:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    # KiCad JSON sometimes uses nanometers (large ints) or mm.
    if abs(v) > 1e5:
        return v / 1_000_000.0  # nm -> mm
    return v


def run_drc_and_export(
    sch_path: str,
    pcb_path: str,
    export_dir: str,
    *,
    cfg: ToolchainConfig | None = None,
    skip_erc_if_missing_sch: bool = True,
) -> dict[str, Any]:
    """Run ERC+DRC via kicad-cli; on zero violations export STEP/Gerber/BOM/CPL."""
    cfg = cfg or load_config()
    errors: list[str] = []
    warnings: list[str] = list(cfg.warnings)

    if not cfg.kicad_cli:
        return {
            "ok": False,
            "erc_violations": [],
            "drc_violations": [],
            "exports": {},
            "errors": ["kicad-cli not found; set KICAD_CLI_PATH"],
            "warnings": warnings,
        }

    sch = Path(sch_path).expanduser().resolve() if sch_path else None
    pcb = Path(pcb_path).expanduser().resolve()
    out = Path(export_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    erc_json = out / "erc.json"
    drc_json = out / "drc.json"
    erc_violations: list[dict[str, Any]] = []
    drc_violations: list[dict[str, Any]] = []

    # --- ERC ---
    if sch and sch.exists():
        erc_cmd = [
            str(cfg.kicad_cli),
            "sch",
            "erc",
            "--format",
            "json",
            "--output",
            str(erc_json),
            str(sch),
        ]
        erc_proc = _run(erc_cmd, cwd=out)
        erc_violations = _parse_violations(erc_json)
        # Filter excluded
        erc_violations = [v for v in erc_violations if not v.get("excluded")]
        if erc_proc.returncode not in (0, 1) and not erc_json.exists():
            errors.append(f"ERC failed: {(erc_proc.stderr or erc_proc.stdout)[-2000:]}")
    elif skip_erc_if_missing_sch:
        warnings.append(f"Schematic not found ({sch_path}); skipping ERC")
    else:
        errors.append(f"Schematic not found: {sch_path}")

    # --- DRC ---
    if not pcb.exists():
        return {
            "ok": False,
            "erc_violations": erc_violations,
            "drc_violations": [],
            "exports": {},
            "errors": errors + [f"PCB not found: {pcb}"],
            "warnings": warnings,
        }

    drc_cmd = [
        str(cfg.kicad_cli),
        "pcb",
        "drc",
        "--format",
        "json",
        "--output",
        str(drc_json),
        str(pcb),
    ]
    drc_proc = _run(drc_cmd, cwd=out)
    drc_violations = [v for v in _parse_violations(drc_json) if not v.get("excluded")]
    if drc_proc.returncode not in (0, 1) and not drc_json.exists():
        errors.append(f"DRC failed: {(drc_proc.stderr or drc_proc.stdout)[-2000:]}")

    violation_count = len(erc_violations) + len(drc_violations)
    exports: dict[str, str] = {}

    if violation_count == 0 and not errors:
        exports.update(_export_manufacturing(cfg, pcb, sch, out, warnings, errors))

    ok = violation_count == 0 and not errors and bool(exports.get("step") or violation_count == 0)
    # If no violations but export partially failed, still not ok.
    if violation_count == 0 and not exports.get("step"):
        ok = False
        if not errors:
            errors.append("STEP export missing after clean DRC")

    # Special case: clean board with successful step
    if violation_count == 0 and exports.get("step") and Path(exports["step"]).exists():
        ok = True

    return {
        "ok": ok,
        "erc_violation_count": len(erc_violations),
        "drc_violation_count": len(drc_violations),
        "violations": violation_count,
        "erc_violations": erc_violations,
        "drc_violations": drc_violations,
        "exports": exports,
        "errors": errors,
        "warnings": warnings,
        "erc_report": str(erc_json) if erc_json.exists() else None,
        "drc_report": str(drc_json) if drc_json.exists() else None,
    }


def _export_manufacturing(
    cfg: ToolchainConfig,
    pcb: Path,
    sch: Path | None,
    out: Path,
    warnings: list[str],
    errors: list[str],
) -> dict[str, str]:
    exports: dict[str, str] = {}
    cli = str(cfg.kicad_cli)

    # STEP
    step_path = out / f"{pcb.stem}.step"
    step_cmd = [cli, "pcb", "export", "step", "--output", str(step_path), str(pcb)]
    step_proc = _run(step_cmd, cwd=out)
    if step_path.exists():
        exports["step"] = str(step_path)
    else:
        # Alternate flag styles across KiCad versions
        step_cmd2 = [cli, "pcb", "export", "step", "-o", str(step_path), str(pcb)]
        step_proc = _run(step_cmd2, cwd=out)
        if step_path.exists():
            exports["step"] = str(step_path)
        else:
            errors.append(f"STEP export failed: {(step_proc.stderr or step_proc.stdout)[-2000:]}")

    # Gerbers
    gerber_dir = out / "gerbers"
    gerber_dir.mkdir(exist_ok=True)
    gerber_cmd = [cli, "pcb", "export", "gerbers", "--output", str(gerber_dir) + "/", str(pcb)]
    g_proc = _run(gerber_cmd, cwd=out)
    if not any(gerber_dir.iterdir()):
        gerber_cmd = [cli, "pcb", "export", "gerbers", "-o", str(gerber_dir), str(pcb)]
        g_proc = _run(gerber_cmd, cwd=out)
    if any(gerber_dir.glob("*")):
        exports["gerbers"] = str(gerber_dir)
    else:
        warnings.append(f"Gerber export produced no files: {(g_proc.stderr or '')[-500:]}")

    # Drill
    drill_path = out / f"{pcb.stem}.drl"
    drill_cmd = [cli, "pcb", "export", "drill", "--output", str(drill_path), str(pcb)]
    d_proc = _run(drill_cmd, cwd=out)
    if not drill_path.exists():
        drill_cmd = [cli, "pcb", "export", "drill", "-o", str(out) + "/", str(pcb)]
        d_proc = _run(drill_cmd, cwd=out)
    drills = list(out.glob("*.drl")) + list(out.glob("*.DRL"))
    if drills:
        exports["drill"] = str(drills[0])
    else:
        warnings.append(f"Drill export missing: {(d_proc.stderr or '')[-500:]}")

    # BOM / CPL from PCB positional export (schematic BOM if sch present)
    pos_path = out / f"{pcb.stem}-all-pos.csv"
    pos_cmd = [
        cli,
        "pcb",
        "export",
        "pos",
        "--format",
        "csv",
        "--units",
        "mm",
        "--side",
        "both",
        "--output",
        str(pos_path),
        str(pcb),
    ]
    p_proc = _run(pos_cmd, cwd=out)
    if pos_path.exists():
        exports["cpl"] = str(pos_path)
    else:
        warnings.append(f"CPL/POS export missing: {(p_proc.stderr or '')[-500:]}")

    if sch and sch.exists():
        bom_path = out / f"{sch.stem}-bom.csv"
        bom_cmd = [cli, "sch", "export", "bom", "--output", str(bom_path), str(sch)]
        b_proc = _run(bom_cmd, cwd=out)
        if bom_path.exists():
            exports["bom"] = str(bom_path)
        else:
            warnings.append(f"BOM export missing: {(b_proc.stderr or '')[-500:]}")

    return exports
