"""Headless pcbnew placement / outline / zones + Freerouting DSN/SES wrapper.

All pcbnew work shells out to KiCad's bundled Python to avoid wxPython/OCC ABI clashes.
"""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path
from typing import Any

from cad_orchestrator.config import ToolchainConfig, load_config

_PCBNEW_RUNNER = textwrap.dedent(
    r'''
    import json
    import sys
    import traceback
    from pathlib import Path

    board_path = Path(sys.argv[1])
    script_path = Path(sys.argv[2])
    result_path = Path(sys.argv[3]) if len(sys.argv) > 3 else board_path.parent / "_pcbnew_result.json"
    result = {
        "ok": False,
        "board_path": str(board_path),
        "components": [],
        "board_bbox_mm": None,
        "errors": [],
        "warnings": [],
    }
    try:
        import pcbnew

        code = script_path.read_text(encoding="utf-8")
        ns = {
            "__name__": "__pcbnew_user__",
            "__file__": str(script_path),
            "pcbnew": pcbnew,
            "board_path": str(board_path),
            "BOARD_PATH": str(board_path),
        }
        exec(compile(code, str(script_path), "exec"), ns, ns)

        board = ns.get("board")
        if board is None:
            if board_path.exists():
                board = pcbnew.LoadBoard(str(board_path))
            else:
                raise RuntimeError("User script must set `board` or save board_path")

        # Ensure saved.
        board.Save(str(board_path))

        comps = []
        for fp in board.GetFootprints():
            pos = fp.GetPosition()
            comps.append({
                "ref": fp.GetReference(),
                "footprint": fp.GetFPIDAsString(),
                "x_mm": pcbnew.ToMM(pos.x),
                "y_mm": pcbnew.ToMM(pos.y),
                "rotation_deg": float(fp.GetOrientationDegrees()) if hasattr(fp, "GetOrientationDegrees") else float(fp.GetOrientation().AsDegrees()) if hasattr(fp.GetOrientation(), "AsDegrees") else 0.0,
            })
        result["components"] = comps

        bbox = board.GetBoardEdgesBoundingBox()
        result["board_bbox_mm"] = {
            "x_min": pcbnew.ToMM(bbox.GetLeft()),
            "y_min": pcbnew.ToMM(bbox.GetTop()),
            "x_max": pcbnew.ToMM(bbox.GetRight()),
            "y_max": pcbnew.ToMM(bbox.GetBottom()),
            "width": pcbnew.ToMM(bbox.GetWidth()),
            "height": pcbnew.ToMM(bbox.GetHeight()),
        }
        result["ok"] = True
    except Exception as exc:
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["errors"].append(traceback.format_exc())
    result_path.write_text(json.dumps(result), encoding="utf-8")
    # Also echo a single marker line for debuggability (JSON is authoritative on disk).
    print("PCBNEW_RESULT=" + str(result_path))
    '''
)


def _export_dsn(kicad_python: Path, board_path: Path, dsn_path: Path) -> dict[str, Any]:
    export_script = textwrap.dedent(
        f"""
        import pcbnew
        board = pcbnew.LoadBoard(r"{board_path}")
        exporter = pcbnew.DSNExporter(board) if hasattr(pcbnew, "DSNExporter") else None
        if exporter is None:
            # Specctra export via PCB_IO if available
            if hasattr(pcbnew, "ExportSpecctraDSN"):
                pcbnew.ExportSpecctraDSN(board, r"{dsn_path}")
            else:
                raise RuntimeError("This KiCad build cannot export Specctra DSN via pcbnew")
        else:
            exporter.ExportDSN(r"{dsn_path}")
        print("DSN_OK")
        """
    )
    work = board_path.parent
    script = work / "_export_dsn.py"
    script.write_text(export_script, encoding="utf-8")
    proc = subprocess.run(
        [str(kicad_python), str(script)],
        cwd=str(work),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    ok = proc.returncode == 0 and dsn_path.exists()
    return {
        "ok": ok,
        "dsn_path": str(dsn_path) if dsn_path.exists() else None,
        "errors": [] if ok else [(proc.stderr or proc.stdout or "DSN export failed")[-2000:]],
    }


def _run_freerouting(jar: Path, dsn_path: Path, ses_path: Path) -> dict[str, Any]:
    java = shutil_which_java()
    if not java:
        return {"ok": False, "errors": ["java not found for freerouting"]}
    cmd = [
        java,
        "-jar",
        str(jar),
        "-de",
        str(dsn_path),
        "-do",
        str(ses_path),
        "-mp",
        "10",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
    ok = proc.returncode == 0 and ses_path.exists()
    return {
        "ok": ok,
        "ses_path": str(ses_path) if ses_path.exists() else None,
        "errors": [] if ok else [(proc.stderr or proc.stdout or "freerouting failed")[-2000:]],
        "log": (proc.stdout or "")[-2000:],
    }


def shutil_which_java() -> str | None:
    import shutil

    return shutil.which("java")


def _import_ses_and_zones(kicad_python: Path, board_path: Path, ses_path: Path | None) -> dict[str, Any]:
    ses_literal = f'r"{ses_path}"' if ses_path else "None"
    script = textwrap.dedent(
        f"""
        import pcbnew
        board = pcbnew.LoadBoard(r"{board_path}")
        ses = {ses_literal}
        warnings = []
        if ses:
            try:
                if hasattr(pcbnew, "ImportSpecctraSES"):
                    pcbnew.ImportSpecctraSES(board, ses)
                else:
                    warnings.append("ImportSpecctraSES unavailable")
            except Exception as exc:
                warnings.append(f"SES import failed: {{exc}}")

        # Pour / refill copper zones.
        filler = pcbnew.ZONE_FILLER(board)
        filler.Fill(board.Zones())
        board.Save(r"{board_path}")
        print(json.dumps({{"ok": True, "warnings": warnings}}))
        """
    )
    work = board_path.parent
    path = work / "_import_ses_zones.py"
    path.write_text(script, encoding="utf-8")
    # Need json import in script
    path.write_text("import json\n" + script, encoding="utf-8")
    proc = subprocess.run(
        [str(kicad_python), str(path)],
        cwd=str(work),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    payload = {"ok": proc.returncode == 0, "warnings": [], "errors": []}
    for line in reversed((proc.stdout or "").splitlines()):
        if line.strip().startswith("{"):
            try:
                payload.update(json.loads(line.strip()))
                break
            except json.JSONDecodeError:
                continue
    if proc.returncode != 0:
        payload["ok"] = False
        payload["errors"].append((proc.stderr or proc.stdout or "")[-2000:])
    return payload


def place_and_route(
    script_code: str,
    board_path: str,
    auto_route: bool = True,
    *,
    cfg: ToolchainConfig | None = None,
) -> dict[str, Any]:
    """Place footprints via pcbnew (KiCad python) and optionally Freeroute."""
    cfg = cfg or load_config()
    errors: list[str] = []
    warnings: list[str] = list(cfg.warnings)

    if not cfg.kicad_python:
        return {
            "ok": False,
            "board_path": board_path,
            "components": [],
            "board_bbox_mm": None,
            "errors": ["KiCad python not found; set KICAD_PYTHON_PATH"],
            "warnings": warnings,
        }

    board = Path(board_path).expanduser().resolve()
    board.parent.mkdir(parents=True, exist_ok=True)
    script_file = board.parent / "_pcbnew_place_script.py"
    runner = board.parent / "_pcbnew_runner.py"
    result_file = board.parent / "_pcbnew_result.json"
    script_file.write_text(script_code, encoding="utf-8")
    runner.write_text(_PCBNEW_RUNNER, encoding="utf-8")

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"

    try:
        proc = subprocess.run(
            [str(cfg.kicad_python), str(runner), str(board), str(script_file), str(result_file)],
            cwd=str(board.parent),
            capture_output=True,
            text=True,
            env=env,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "board_path": str(board),
            "components": [],
            "board_bbox_mm": None,
            "errors": ["pcbnew placement timed out"],
            "warnings": warnings,
        }

    payload: dict[str, Any] = {
        "ok": False,
        "board_path": str(board),
        "components": [],
        "board_bbox_mm": None,
        "errors": [],
        "warnings": warnings,
    }
    if result_file.exists():
        try:
            payload.update(json.loads(result_file.read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:
            payload["errors"].append(f"Invalid pcbnew result JSON: {exc}")
            payload["errors"].append((proc.stderr or proc.stdout or "")[-3000:])
            return payload
    else:
        payload["errors"].append("pcbnew runner did not write result JSON")
        payload["errors"].append((proc.stderr or proc.stdout or "")[-3000:])
        return payload

    payload.setdefault("warnings", [])
    payload["warnings"] = list(payload["warnings"]) + warnings

    if not payload.get("ok"):
        return payload

    route_info: dict[str, Any] = {"auto_route": auto_route, "routed": False}
    if auto_route:
        if not cfg.freerouting_jar:
            payload["warnings"].append("FREEROUTING_JAR not set; skipping auto-route")
        else:
            dsn = board.with_suffix(".dsn")
            ses = board.with_suffix(".ses")
            dsn_res = _export_dsn(cfg.kicad_python, board, dsn)
            if not dsn_res["ok"]:
                payload["warnings"].extend(dsn_res.get("errors") or ["DSN export failed"])
            else:
                fr = _run_freerouting(cfg.freerouting_jar, dsn, ses)
                if not fr["ok"]:
                    payload["warnings"].extend(fr.get("errors") or ["freerouting failed"])
                else:
                    z = _import_ses_and_zones(cfg.kicad_python, board, ses)
                    payload["warnings"].extend(z.get("warnings") or [])
                    if not z.get("ok"):
                        payload["warnings"].extend(z.get("errors") or [])
                    else:
                        route_info["routed"] = True
                        route_info["dsn_path"] = dsn_res.get("dsn_path")
                        route_info["ses_path"] = fr.get("ses_path")
        # Always attempt zone fill even without freerouting.
        if not route_info.get("routed"):
            z = _import_ses_and_zones(cfg.kicad_python, board, None)
            payload["warnings"].extend(z.get("warnings") or [])
            if not z.get("ok"):
                payload["warnings"].extend(z.get("errors") or [])

    payload["routing"] = route_info
    payload["board_path"] = str(board)
    return payload
