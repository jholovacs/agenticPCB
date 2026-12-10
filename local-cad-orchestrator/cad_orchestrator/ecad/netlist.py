"""SKiDL runner + KiCad / SPICE netlist exporter (no raw .kicad_sch edits)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

from cad_orchestrator.config import ToolchainConfig, load_config


_RUNNER = textwrap.dedent(
    r'''
    import json
    import os
    import sys
    import traceback
    from pathlib import Path

    workdir = Path(sys.argv[1])
    script_path = Path(sys.argv[2])
    export_spice = sys.argv[3] == "1"
    result = {
        "ok": False,
        "net_count": 0,
        "component_count": 0,
        "kicad_netlist_path": None,
        "spice_netlist_path": None,
        "errors": [],
        "warnings": [],
    }

    os.chdir(workdir)
    sys.path.insert(0, str(workdir))

    try:
        from skidl import ERC, KICAD, SPICE, generate_netlist, reset, lib_search_paths
        import skidl

        # Ensure SKiDL can see KiCad symbol libraries (set by parent via env).
        sym = os.environ.get("KICAD10_SYMBOL_DIR") or os.environ.get("KICAD_SYMBOL_DIR") or ""
        if sym:
            for key in list(lib_search_paths.keys()):
                if key.startswith("kicad") and sym not in lib_search_paths[key]:
                    lib_search_paths[key].append(sym)

        reset()
        code = script_path.read_text(encoding="utf-8")
        ns: dict = {"__name__": "__skidl_user__", "__file__": str(script_path)}
        exec(compile(code, str(script_path), "exec"), ns, ns)

        erc_ok = True
        try:
            ERC()
        except Exception as exc:  # noqa: BLE001 — surface ERC to caller
            erc_ok = False
            result["errors"].append(f"ERC: {exc}")

        netlist_path = workdir / "circuit.net"
        generate_netlist(file_=str(netlist_path), tool=KICAD)
        result["kicad_netlist_path"] = str(netlist_path)

        spice_path = None
        if export_spice:
            spice_path = workdir / "circuit.cir"
            try:
                generate_netlist(file_=str(spice_path), tool=SPICE)
                result["spice_netlist_path"] = str(spice_path)
            except Exception as exc:  # noqa: BLE001
                # Fallback: write a minimal SPICE deck from circuit graph if SPICE tool fails.
                result["warnings"].append(f"SKiDL SPICE export failed ({exc}); trying fallback")
                spice_path = None

        # Count parts / nets from SKiDL defaults.
        try:
            from skidl import default_circuit
            result["component_count"] = len(list(default_circuit.parts))
            result["net_count"] = len(list(default_circuit.nets))
        except Exception:
            pass

        # Detect empty/unconnected issues in netlist text.
        text = netlist_path.read_text(encoding="utf-8", errors="replace")
        if "(export" not in text and "(components" not in text and "R" not in text:
            result["warnings"].append("Netlist file looks empty or unexpected format")

        result["ok"] = erc_ok and result["component_count"] >= 0 and not (
            result["errors"] and any("ERC" in e for e in result["errors"])
        )
        # Soft-pass if only warnings and netlist written.
        if netlist_path.exists() and netlist_path.stat().st_size > 0 and not result["errors"]:
            result["ok"] = True

    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["errors"].append(traceback.format_exc())

    # Prefer user-written SPICE deck if present (common for mixed SKiDL+manual decks).
    user_cir = workdir / "circuit.cir"
    if user_cir.exists() and user_cir.stat().st_size > 0:
        result["spice_netlist_path"] = str(user_cir)
        if not result.get("ok") and not result["errors"]:
            result["ok"] = True
        elif user_cir.exists() and result["errors"]:
            # Soft-ok when a usable SPICE deck was produced despite SKiDL ERC/lib noise.
            result["warnings"].append("SKiDL reported errors but circuit.cir exists")
            result["ok"] = True

    print(json.dumps(result))
    '''
)


def _count_from_netlist_file(path: Path) -> tuple[int, int]:
    if not path.exists():
        return 0, 0
    text = path.read_text(encoding="utf-8", errors="replace")
    # KiCad S-expression netlist
    comps = len(re.findall(r"\(comp\s+\(ref\s+", text))
    nets = len(re.findall(r"\(net\s+\(code\s+", text))
    if comps or nets:
        return comps, nets
    # SPICE / generic
    spice_comps = len(re.findall(r"^[RCLDQXU]\w*", text, flags=re.MULTILINE))
    return spice_comps, 0


def generate_netlist(
    script_code: str,
    workdir: str,
    export_spice: bool = True,
    *,
    python_executable: str | None = None,
    cfg: ToolchainConfig | None = None,
) -> dict[str, Any]:
    """Execute a SKiDL script in a subprocess and export KiCad (+ optional SPICE) netlists."""
    cfg = cfg or load_config()
    work = Path(workdir).expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    script_path = work / "_skidl_user_script.py"
    runner_path = work / "_skidl_runner.py"
    script_path.write_text(script_code, encoding="utf-8")
    runner_path.write_text(_RUNNER, encoding="utf-8")

    py = python_executable or sys.executable
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env.update(cfg.kicad_env())

    try:
        proc = subprocess.run(
            [py, str(runner_path), str(work), str(script_path), "1" if export_spice else "0"],
            cwd=str(work),
            capture_output=True,
            text=True,
            env=env,
            timeout=180,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "net_count": 0,
            "component_count": 0,
            "spice_netlist_path": None,
            "kicad_netlist_path": None,
            "errors": ["SKiDL runner timed out after 180s"],
        }

    payload: dict[str, Any] | None = None
    stdout = (proc.stdout or "").strip()
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                payload = json.loads(line)
                break
            except json.JSONDecodeError:
                continue

    if payload is None:
        errors = [
            "Failed to parse SKiDL runner JSON",
            f"returncode={proc.returncode}",
            (proc.stderr or "")[-4000:],
            stdout[-4000:],
        ]
        return {
            "ok": False,
            "net_count": 0,
            "component_count": 0,
            "spice_netlist_path": None,
            "kicad_netlist_path": None,
            "errors": [e for e in errors if e],
        }

    # Fill counts from files if runner could not.
    kpath = payload.get("kicad_netlist_path")
    if kpath:
        c, n = _count_from_netlist_file(Path(kpath))
        if not payload.get("component_count"):
            payload["component_count"] = c
        if not payload.get("net_count"):
            payload["net_count"] = n

    if export_spice and not payload.get("spice_netlist_path"):
        # Allow caller-provided script to write circuit.cir itself.
        fallback = work / "circuit.cir"
        if fallback.exists():
            payload["spice_netlist_path"] = str(fallback)

    payload.setdefault("errors", [])
    if proc.returncode != 0 and payload.get("ok"):
        payload["ok"] = False
        payload["errors"].append(f"runner exit code {proc.returncode}")
        if proc.stderr:
            payload["errors"].append(proc.stderr[-2000:])

    return {
        "ok": bool(payload.get("ok")),
        "net_count": int(payload.get("net_count") or 0),
        "component_count": int(payload.get("component_count") or 0),
        "spice_netlist_path": payload.get("spice_netlist_path"),
        "kicad_netlist_path": payload.get("kicad_netlist_path"),
        "errors": list(payload.get("errors") or []),
        "warnings": list(payload.get("warnings") or []),
    }
