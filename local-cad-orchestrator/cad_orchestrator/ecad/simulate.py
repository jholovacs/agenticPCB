"""Headless ngspice / LTspice runner, .raw parser (spicelib), assertion engine."""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from cad_orchestrator.config import ToolchainConfig, load_config


def _select_simulator(
    path: Path,
    requested: str,
    cfg: ToolchainConfig,
) -> tuple[str | None, list[str]]:
    warnings: list[str] = []
    suffix = path.suffix.lower()
    requested = (requested or "auto").lower()

    if requested == "auto":
        if suffix in {".asc", ".asy"} or "ltspice" in path.name.lower():
            requested = "ltspice"
        else:
            requested = "ngspice" if cfg.has_ngspice else "ltspice"

    if requested == "ngspice":
        if not cfg.has_ngspice:
            if cfg.has_ltspice:
                warnings.append("ngspice unavailable; falling back to LTspice")
                return "ltspice", warnings
            return None, ["ngspice not found; set NGSPICE_PATH"]
        return "ngspice", warnings

    if requested == "ltspice":
        if not cfg.has_ltspice:
            if cfg.has_ngspice:
                warnings.append("LTspice unavailable; falling back to ngspice")
                return "ngspice", warnings
            return None, ["LTspice not found; set LTSPICE_PATH"]
        return "ltspice", warnings

    return None, [f"Unknown simulator '{requested}'"]


def _run_ngspice(netlist: Path, cfg: ToolchainConfig, workdir: Path) -> tuple[int, str, str, Path | None]:
    assert cfg.ngspice is not None
    log_path = workdir / "ngspice.log"
    cmd = [str(cfg.ngspice), "-b", "-o", str(log_path), str(netlist)]
    proc = subprocess.run(
        cmd,
        cwd=str(workdir),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    raw = _find_raw(workdir, netlist.stem)
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if log_path.exists():
        combined += "\n" + log_path.read_text(encoding="utf-8", errors="replace")
    return proc.returncode, combined, str(log_path), raw


def _run_ltspice(netlist: Path, cfg: ToolchainConfig, workdir: Path) -> tuple[int, str, str, Path | None]:
    assert cfg.ltspice is not None
    lt = cfg.ltspice
    # Copy netlist beside workdir so .raw lands predictably.
    target = workdir / netlist.name
    if target.resolve() != netlist.resolve():
        shutil.copy2(netlist, target)

    env = os.environ.copy()
    if cfg.platform == "Linux" and lt.name.lower().startswith("wine"):
        wine_target = os.environ.get("LTSPICE_WINE_TARGET")
        if not wine_target:
            return 1, "", "LTSPICE_WINE_TARGET not set for wine-wrapped LTspice", None
        cmd = [str(lt), wine_target, "-b", str(target)]
    else:
        cmd = [str(lt), "-b", str(target)]

    proc = subprocess.run(
        cmd,
        cwd=str(workdir),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        env=env,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    log = workdir / "ltspice.log"
    log.write_text(combined, encoding="utf-8")
    raw = _find_raw(workdir, target.stem)
    return proc.returncode, combined, str(log), raw


def _find_raw(workdir: Path, stem: str) -> Path | None:
    candidates = [
        workdir / f"{stem}.raw",
        workdir / f"{stem}.RAW",
        workdir / f"{stem}.raw.gz",
    ]
    for c in candidates:
        if c.exists():
            return c
    # LTspice sometimes writes elsewhere
    found = list(workdir.glob("*.raw")) + list(workdir.glob("*.RAW"))
    return found[0] if found else None


def _inject_analysis(netlist_text: str, analysis_directive: str) -> str:
    if not analysis_directive.strip():
        return netlist_text
    # Insert before .end if present.
    if re.search(r"^\s*\.end\b", netlist_text, flags=re.IGNORECASE | re.MULTILINE):
        return re.sub(
            r"^\s*\.end\b",
            analysis_directive.strip() + "\n.end",
            netlist_text,
            count=1,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    return netlist_text.rstrip() + "\n" + analysis_directive.strip() + "\n.end\n"


def _ensure_control_block_for_ngspice(text: str, write_raw_stem: str) -> str:
    """Ensure ngspice writes a binary raw file we can parse."""
    if ".control" in text.lower() and "write" in text.lower():
        return text
    control = (
        f"\n.control\n"
        f"run\n"
        f"write {write_raw_stem}.raw\n"
        f".endc\n"
    )
    if re.search(r"^\s*\.end\b", text, flags=re.IGNORECASE | re.MULTILINE):
        return re.sub(
            r"^\s*\.end\b",
            control + ".end",
            text,
            count=1,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    return text.rstrip() + control + "\n.end\n"


def _parse_raw(raw_path: Path) -> dict[str, Any]:
    """Parse SPICE raw with spicelib; return traces + derived metrics."""
    try:
        from spicelib import RawRead
    except ImportError as exc:  # pragma: no cover
        return {"ok": False, "errors": [f"spicelib import failed: {exc}"], "traces": {}, "metrics": {}}

    try:
        raw = RawRead(str(raw_path))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "errors": [f"RawRead failed: {exc}"], "traces": {}, "metrics": {}}

    traces: dict[str, np.ndarray] = {}
    trace_names = list(raw.get_trace_names())
    for name in trace_names:
        try:
            data = np.asarray(raw.get_trace(name).data)
            if np.iscomplexobj(data):
                data = np.abs(data)
            traces[name] = data.astype(float, copy=False)
        except Exception:  # noqa: BLE001
            continue

    # Prefer time or frequency as independent axis.
    x_name = None
    for cand in ("time", "frequency", "freq", "TIME", "FREQUENCY"):
        if cand in traces:
            x_name = cand
            break
    if x_name is None and trace_names:
        x_name = trace_names[0]

    metrics: dict[str, Any] = {"trace_names": trace_names, "x_axis": x_name}
    for name, data in traces.items():
        if name == x_name or data.size == 0:
            continue
        metrics[name] = {
            "min": float(np.min(data)),
            "max": float(np.max(data)),
            "mean": float(np.mean(data)),
            "rms": float(np.sqrt(np.mean(np.square(data)))),
            "pp_ripple": float(np.max(data) - np.min(data)),
            "dc_steady": float(np.mean(data[-max(1, data.size // 10) :])),
        }
        if x_name and x_name.lower().startswith("freq") and name.lower().startswith("v"):
            bw = _minus3db_bandwidth(traces[x_name], data)
            if bw is not None:
                metrics[name]["f_3db"] = bw

    return {"ok": True, "errors": [], "traces": {k: v.tolist() for k, v in traces.items()}, "metrics": metrics}


def _minus3db_bandwidth(freq: np.ndarray, mag_or_v: np.ndarray) -> float | None:
    if freq.size < 3 or mag_or_v.size != freq.size:
        return None
    # Treat values as linear voltage magnitude; convert to dB relative to DC/low-freq.
    # Prefer low-frequency amplitude as reference.
    ref = float(np.abs(mag_or_v[0])) or float(np.max(np.abs(mag_or_v)))
    if ref <= 0:
        return None
    db = 20.0 * np.log10(np.maximum(np.abs(mag_or_v) / ref, 1e-30))
    target = -3.0
    for i in range(1, len(db)):
        if db[i - 1] >= target >= db[i] or db[i - 1] <= target <= db[i]:
            # Linear interpolate in log-frequency space.
            f1, f2 = float(freq[i - 1]), float(freq[i])
            y1, y2 = float(db[i - 1]), float(db[i])
            if y2 == y1:
                return f2
            t = (target - y1) / (y2 - y1)
            # interpolate in log10(f)
            if f1 > 0 and f2 > 0:
                return float(10 ** (math.log10(f1) + t * (math.log10(f2) - math.log10(f1))))
            return float(f1 + t * (f2 - f1))
    return None


def _normalize_signal_name(signal: str, metrics: dict[str, Any]) -> str | None:
    if signal in metrics:
        return signal
    # Try common variants: V(vout) vs v(vout) vs vout
    candidates = [
        signal,
        signal.lower(),
        signal.upper(),
        signal.replace("V(", "v(").replace(")", ""),
    ]
    bare = re.sub(r"^[Vv]\(|\)$", "", signal)
    candidates.extend([bare, bare.lower(), f"v({bare})", f"V({bare})", f"v({bare.lower()})"])
    for c in candidates:
        if c in metrics:
            return c
    # Fuzzy: any metric key containing bare name
    for key in metrics:
        if key == "trace_names" or key == "x_axis":
            continue
        if bare.lower() in str(key).lower():
            return key
    return None


def _eval_assertions(
    assertions: list[dict[str, Any]] | None,
    metrics: dict[str, Any],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    if not assertions:
        return results

    for assertion in assertions:
        signal = str(assertion.get("signal", ""))
        metric = str(assertion.get("metric", "dc_steady"))
        amin = assertion.get("min")
        amax = assertion.get("max")
        resolved = _normalize_signal_name(signal, metrics)
        entry: dict[str, Any] = {
            "signal": signal,
            "resolved_signal": resolved,
            "metric": metric,
            "min": amin,
            "max": amax,
            "value": None,
            "pass": False,
            "error": None,
        }
        if resolved is None:
            entry["error"] = f"signal '{signal}' not found in metrics"
            results.append(entry)
            continue
        block = metrics.get(resolved)
        if not isinstance(block, dict) or metric not in block:
            entry["error"] = f"metric '{metric}' missing for '{resolved}'"
            results.append(entry)
            continue
        value = float(block[metric])
        entry["value"] = value
        ok = True
        if amin is not None and value < float(amin):
            ok = False
        if amax is not None and value > float(amax):
            ok = False
        entry["pass"] = ok
        results.append(entry)
    return results


def run_spice_sim(
    netlist_or_asc_path: str,
    simulator: str = "auto",
    analysis_directive: str = "",
    assertions: list[dict] | None = None,
    *,
    cfg: ToolchainConfig | None = None,
) -> dict[str, Any]:
    """Run headless SPICE and evaluate quantitative assertions."""
    cfg = cfg or load_config()
    path = Path(netlist_or_asc_path).expanduser().resolve()
    errors: list[str] = []
    warnings: list[str] = []

    if not path.exists():
        return {
            "ok": False,
            "simulator_used": None,
            "metrics": {},
            "assertion_results": [],
            "warnings": [],
            "errors": [f"Netlist/ASC not found: {path}"],
        }

    sim, sel_warn = _select_simulator(path, simulator, cfg)
    warnings.extend(sel_warn)
    if sim is None:
        return {
            "ok": False,
            "simulator_used": None,
            "metrics": {},
            "assertion_results": [],
            "warnings": warnings,
            "errors": sel_warn,
        }

    workdir = path.parent
    # Prepare working netlist with injected analysis.
    text = path.read_text(encoding="utf-8", errors="replace")
    if analysis_directive.strip():
        text = _inject_analysis(text, analysis_directive)

    prepared = workdir / f"{path.stem}__orchestrator{path.suffix or '.cir'}"
    if sim == "ngspice" and path.suffix.lower() != ".asc":
        text = _ensure_control_block_for_ngspice(text, prepared.stem)
    prepared.write_text(text, encoding="utf-8")

    try:
        if sim == "ngspice":
            rc, log, log_path, raw = _run_ngspice(prepared, cfg, workdir)
        else:
            rc, log, log_path, raw = _run_ltspice(prepared if path.suffix.lower() != ".asc" else path, cfg, workdir)
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "simulator_used": sim,
            "metrics": {},
            "assertion_results": [],
            "warnings": warnings,
            "errors": ["Simulation timed out after 300s"],
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "simulator_used": sim,
            "metrics": {},
            "assertion_results": [],
            "warnings": warnings,
            "errors": [f"{type(exc).__name__}: {exc}"],
        }

    if rc != 0:
        # LTspice sometimes returns non-zero even with usable raw; keep going if raw exists.
        if raw is None:
            errors.append(f"{sim} exited with code {rc}")
            errors.append(log[-3000:])
            return {
                "ok": False,
                "simulator_used": sim,
                "metrics": {},
                "assertion_results": [],
                "warnings": warnings,
                "errors": errors,
                "log_path": log_path,
            }
        warnings.append(f"{sim} exited with code {rc} but raw file was produced")

    metrics: dict[str, Any] = {}
    if raw is None:
        errors.append("No .raw waveform file produced")
        # Attempt to scrape DC op from log (ngspice .op)
        dc = _scrape_dc_from_log(log)
        if dc:
            metrics.update(dc)
            warnings.append("Using DC operating points scraped from log (no .raw)")
        else:
            return {
                "ok": False,
                "simulator_used": sim,
                "metrics": {},
                "assertion_results": [],
                "warnings": warnings,
                "errors": errors,
                "log_path": log_path,
            }
    else:
        parsed = _parse_raw(raw)
        if not parsed["ok"] and not parsed["metrics"]:
            errors.extend(parsed["errors"])
            return {
                "ok": False,
                "simulator_used": sim,
                "metrics": {},
                "assertion_results": [],
                "warnings": warnings,
                "errors": errors,
                "raw_path": str(raw),
                "log_path": log_path,
            }
        metrics = parsed["metrics"]
        errors.extend(parsed["errors"])

    assertion_results = _eval_assertions(assertions, metrics)
    assertions_ok = all(a.get("pass") for a in assertion_results) if assertion_results else True
    ok = assertions_ok and not any("failed" in e.lower() for e in errors)

    return {
        "ok": bool(ok),
        "simulator_used": sim,
        "metrics": metrics,
        "assertion_results": assertion_results,
        "warnings": warnings,
        "errors": errors,
        "raw_path": str(raw) if raw else None,
        "log_path": log_path,
    }


def _scrape_dc_from_log(log: str) -> dict[str, Any]:
    """Best-effort parse of ngspice .op printouts into metric blocks."""
    metrics: dict[str, Any] = {}
    # Patterns like: v(vout) = 3.30000e+00
    for match in re.finditer(
        r"([vViI]\([^)]+\)|\b[nN]ode\s+(\S+))\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        log,
    ):
        name = match.group(1)
        if name.lower().startswith("node"):
            name = f"v({match.group(2)})"
        val = float(match.group(3))
        metrics[name] = {
            "min": val,
            "max": val,
            "mean": val,
            "rms": abs(val),
            "pp_ripple": 0.0,
            "dc_steady": val,
        }
    # Also: V(vout): 3.3
    for match in re.finditer(
        r"^\s*([Vv]\([^)]+\))\s*:\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        log,
        flags=re.MULTILINE,
    ):
        name = match.group(1)
        val = float(match.group(2))
        metrics[name] = {
            "min": val,
            "max": val,
            "mean": val,
            "rms": abs(val),
            "pp_ripple": 0.0,
            "dc_steady": val,
        }
    return metrics
