"""Parametric PCB-to-enclosure generator (bosses, cutouts, lid lip)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .engine import execute_build123d


def _load_metadata(board_metadata_json: str) -> dict[str, Any]:
    raw = board_metadata_json.strip()
    if raw.startswith("{"):
        return json.loads(raw)
    path = Path(raw).expanduser()
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"board metadata not found: {board_metadata_json}")


def _pcb_bbox_from_step(pcb_step_path: Path) -> dict[str, float]:
    """Read PCB STEP bounding box via build123d/OCP import."""
    from build123d import import_step

    shape = import_step(str(pcb_step_path))
    bb = shape.bounding_box()
    return {
        "x_min": float(bb.min.X),
        "y_min": float(bb.min.Y),
        "z_min": float(bb.min.Z),
        "x_max": float(bb.max.X),
        "y_max": float(bb.max.Y),
        "z_max": float(bb.max.Z),
        "dx": float(bb.max.X - bb.min.X),
        "dy": float(bb.max.Y - bb.min.Y),
        "dz": float(bb.max.Z - bb.min.Z),
    }


def _build_enclosure_script(
    *,
    board_dx: float,
    board_dy: float,
    board_dz: float,
    wall: float,
    clearance: float,
    mounting_holes: list[dict[str, float]],
    connectors: list[dict[str, Any]],
    boss_od: float,
    boss_id: float,
    boss_height: float,
    lid_lip: float,
    base_floor: float,
) -> str:
    """Generate a self-contained build123d script defining base+lid as Compound `result`."""
    holes_lit = json.dumps(mounting_holes)
    connectors_lit = json.dumps(connectors)
    return f'''
from build123d import (
    Align, Axis, Box, Circle, Compound, Cylinder, Location, Mode, Plane,
    Pos, Rectangle, extrude, fillet, offset
)

BOARD_DX = {board_dx:.6f}
BOARD_DY = {board_dy:.6f}
BOARD_DZ = {board_dz:.6f}
WALL = {wall:.6f}
CLEAR = {clearance:.6f}
BOSS_OD = {boss_od:.6f}
BOSS_ID = {boss_id:.6f}
BOSS_H = {boss_height:.6f}
LID_LIP = {lid_lip:.6f}
FLOOR = {base_floor:.6f}
MOUNTING_HOLES = {holes_lit}
CONNECTORS = {connectors_lit}
AUDIT_PARAMS = ["WALL", "CLEAR", "BOSS_H"]

inner_dx = BOARD_DX + 2 * CLEAR
inner_dy = BOARD_DY + 2 * CLEAR
inner_h = max(BOARD_DZ + CLEAR + 2.0, BOSS_H + 1.0)
outer_dx = inner_dx + 2 * WALL
outer_dy = inner_dy + 2 * WALL
outer_h = FLOOR + inner_h


def _cutouts(solid):
    for c in CONNECTORS:
        # Connector cutout extruded through wall; coordinates relative to board origin at (0,0).
        cx = float(c.get("x_mm", 0.0)) - BOARD_DX / 2.0
        cy = float(c.get("y_mm", 0.0)) - BOARD_DY / 2.0
        w = float(c.get("width_mm", 10.0))
        h = float(c.get("height_mm", 6.0))
        side = str(c.get("side", "south")).lower()
        z0 = FLOOR + float(c.get("z_mm", 1.0))
        depth = WALL + CLEAR + 1.0
        if side in ("south", "bottom"):
            cut = Pos(cx, -outer_dy / 2.0, z0 + h / 2.0) * Box(w, depth * 2, h)
        elif side in ("north", "top"):
            cut = Pos(cx, outer_dy / 2.0, z0 + h / 2.0) * Box(w, depth * 2, h)
        elif side in ("west", "left"):
            cut = Pos(-outer_dx / 2.0, cy, z0 + h / 2.0) * Box(depth * 2, w, h)
        else:  # east / right
            cut = Pos(outer_dx / 2.0, cy, z0 + h / 2.0) * Box(depth * 2, w, h)
        solid = solid - cut
    return solid


def build():
    # Outer shell and cavity.
    outer = Box(outer_dx, outer_dy, outer_h, align=(Align.CENTER, Align.CENTER, Align.MIN))
    cavity = Pos(0, 0, FLOOR) * Box(
        inner_dx, inner_dy, inner_h + 0.2, align=(Align.CENTER, Align.CENTER, Align.MIN)
    )
    base = outer - cavity

    # Heat-set insert bosses at mounting holes (board coords -> enclosure centered frame).
    for hole in MOUNTING_HOLES:
        hx = float(hole.get("x_mm", 0.0)) - BOARD_DX / 2.0
        hy = float(hole.get("y_mm", 0.0)) - BOARD_DY / 2.0
        boss = Pos(hx, hy, FLOOR) * Cylinder(radius=BOSS_OD / 2.0, height=BOSS_H, align=(Align.CENTER, Align.CENTER, Align.MIN))
        bore = Pos(hx, hy, FLOOR - 0.1) * Cylinder(radius=BOSS_ID / 2.0, height=BOSS_H + 0.2, align=(Align.CENTER, Align.CENTER, Align.MIN))
        base = base + boss - bore

    base = _cutouts(base)

    # Lid with lip that nests into the base opening.
    lid_outer_h = WALL + LID_LIP
    lid_plate = Box(outer_dx, outer_dy, WALL, align=(Align.CENTER, Align.CENTER, Align.MIN))
    lip = Pos(0, 0, WALL) * Box(
        inner_dx - 0.3, inner_dy - 0.3, LID_LIP,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    )
    # Scoop lip interior so it is a rim, not a solid plug.
    lip_cavity = Pos(0, 0, WALL - 0.05) * Box(
        inner_dx - 0.3 - 2 * WALL * 0.35,
        inner_dy - 0.3 - 2 * WALL * 0.35,
        LID_LIP + 0.1,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    )
    lid = lid_plate + lip - lip_cavity

    # Separate in Y for a single Compound export preview; also stash individually.
    lid_placed = Pos(0, outer_dy + 8.0, 0) * lid
    return Compound(children=[base, lid_placed])


result = build()
base_only = [c for c in result.children][0]
lid_only = [c for c in result.children][1]
'''


def generate_enclosure_from_pcb(
    pcb_step_path: str,
    board_metadata_json: str,
    wall_thickness: float = 2.4,
    clearance: float = 0.5,
    *,
    export_dir: str | None = None,
) -> dict[str, Any]:
    """Generate two-piece printable enclosure coupled to PCB STEP + metadata."""
    errors: list[str] = []
    warnings: list[str] = []
    step = Path(pcb_step_path).expanduser().resolve()
    if not step.exists():
        return {
            "ok": False,
            "exports": {},
            "board_bbox_mm": None,
            "errors": [f"PCB STEP not found: {step}"],
            "warnings": [],
        }

    try:
        meta = _load_metadata(board_metadata_json)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "exports": {},
            "board_bbox_mm": None,
            "errors": [f"metadata error: {exc}"],
            "warnings": [],
        }

    try:
        bbox = _pcb_bbox_from_step(step)
    except Exception as exc:  # noqa: BLE001
        # Fall back to metadata board size.
        warnings.append(f"STEP bbox import failed ({exc}); using metadata board size")
        bbox = {
            "dx": float(meta.get("board_width_mm", meta.get("width_mm", 50.0))),
            "dy": float(meta.get("board_height_mm", meta.get("height_mm", 35.0))),
            "dz": float(meta.get("board_thickness_mm", 1.6)),
            "x_min": 0.0,
            "y_min": 0.0,
            "z_min": 0.0,
            "x_max": float(meta.get("board_width_mm", 50.0)),
            "y_max": float(meta.get("board_height_mm", 35.0)),
            "z_max": float(meta.get("board_thickness_mm", 1.6)),
        }

    board_dx = float(meta.get("board_width_mm", bbox["dx"]))
    board_dy = float(meta.get("board_height_mm", bbox["dy"]))
    board_dz = float(meta.get("board_thickness_mm", bbox.get("dz", 1.6)))

    mounting_holes = list(meta.get("mounting_holes") or meta.get("holes") or [])
    connectors = list(meta.get("connectors") or meta.get("ports") or [])

    out_dir = Path(export_dir or (step.parent / "enclosure")).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    script = _build_enclosure_script(
        board_dx=board_dx,
        board_dy=board_dy,
        board_dz=board_dz,
        wall=wall_thickness,
        clearance=clearance,
        mounting_holes=mounting_holes,
        connectors=connectors,
        boss_od=float(meta.get("boss_od_mm", 6.0)),
        boss_id=float(meta.get("boss_id_mm", 3.2)),  # M2.5 heat-set typical
        boss_height=float(meta.get("boss_height_mm", 5.0)),
        lid_lip=float(meta.get("lid_lip_mm", 1.6)),
        base_floor=float(meta.get("floor_mm", 2.0)),
    )

    # Execute combined compound for validity, then export base/lid separately.
    combined = execute_build123d(script, str(out_dir / "enclosure_preview"), audit_tolerance=True)
    if not combined.get("ok"):
        return {
            "ok": False,
            "exports": combined.get("exports") or {},
            "board_bbox_mm": bbox,
            "errors": (combined.get("errors") or []) + errors,
            "warnings": (combined.get("warnings") or []) + warnings,
            "sensitivity": combined.get("sensitivity"),
        }

    # Re-run focused exports for base and lid parts using same params.
    export_map: dict[str, str] = {}
    split_script = script + """
from build123d import export_step, export_stl
export_step(base_only, r"%s")
export_stl(base_only, r"%s")
export_step(lid_only, r"%s")
export_stl(lid_only, r"%s")
result = base_only
""" % (
        str(out_dir / "enclosure_base.step"),
        str(out_dir / "enclosure_base.stl"),
        str(out_dir / "enclosure_lid.step"),
        str(out_dir / "enclosure_lid.stl"),
    )
    split = execute_build123d(split_script, str(out_dir / "enclosure_base"), audit_tolerance=False)
    for name in (
        "enclosure_base.step",
        "enclosure_base.stl",
        "enclosure_lid.step",
        "enclosure_lid.stl",
    ):
        p = out_dir / name
        if p.exists() and p.stat().st_size > 0:
            key = name.replace(".", "_").replace("_step", "_step").rsplit(".", 1)[0]
            # cleaner keys
            if name.endswith(".step"):
                export_map[name.replace(".step", "") + "_step"] = str(p)
            else:
                export_map[name.replace(".stl", "") + "_stl"] = str(p)
        else:
            errors.append(f"missing export {p}")

    # Normalize keys
    exports = {
        "enclosure_base_step": str(out_dir / "enclosure_base.step"),
        "enclosure_base_stl": str(out_dir / "enclosure_base.stl"),
        "enclosure_lid_step": str(out_dir / "enclosure_lid.step"),
        "enclosure_lid_stl": str(out_dir / "enclosure_lid.stl"),
        "enclosure_preview_step": (combined.get("exports") or {}).get("step"),
        "enclosure_preview_stl": (combined.get("exports") or {}).get("stl"),
    }
    for k, v in list(exports.items()):
        if not v or not Path(v).exists() or Path(v).stat().st_size == 0:
            errors.append(f"empty or missing {k}: {v}")

    ok = not errors and all(
        Path(exports[k]).exists() and Path(exports[k]).stat().st_size > 0
        for k in (
            "enclosure_base_step",
            "enclosure_base_stl",
            "enclosure_lid_step",
            "enclosure_lid_stl",
        )
    )

    return {
        "ok": ok,
        "exports": exports,
        "board_bbox_mm": bbox,
        "inner_clearance_mm": clearance,
        "wall_thickness_mm": wall_thickness,
        "mounting_holes": mounting_holes,
        "connectors": connectors,
        "volume_base": split.get("volume"),
        "bbox_mm": split.get("bbox_mm"),
        "watertight": bool(combined.get("watertight") and split.get("watertight")),
        "errors": errors + list(split.get("errors") or []),
        "warnings": warnings + list(combined.get("warnings") or []) + list(split.get("warnings") or []),
        "sensitivity": combined.get("sensitivity"),
    }
