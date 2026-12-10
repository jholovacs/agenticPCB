"""Design review loop: session + multi-style renders without requiring VLM."""

from __future__ import annotations

import json
from pathlib import Path

from cad_orchestrator.mcad.engine import execute_build123d
from cad_orchestrator.review.loop import (
    append_human_feedback,
    review_cycle,
    session_status,
    start_session,
)
from cad_orchestrator.review.render_pack import render_review_pack


def test_render_review_pack_styles(tmp_path):
    box = execute_build123d(
        "from build123d import Box\nresult = Box(40, 25, 10)",
        str(tmp_path / "box"),
        audit_tolerance=False,
    )
    assert box["ok"], box
    pack = render_review_pack(
        box["exports"]["step"],
        export_dir=str(tmp_path / "renders"),
        styles=["shaded", "wireframe", "hidden_line"],
        metadata={"board_width_mm": 40, "board_height_mm": 25, "mounting_holes": [{"x_mm": 5, "y_mm": 5}]},
    )
    assert pack["ok"], pack
    assert "shaded" in pack["styles"]
    assert "wireframe" in pack["styles"]
    assert Path(pack["styles"]["shaded"]["iso"]).exists()
    assert Path(pack["styles"]["wireframe"]["top"]).exists()
    assert pack.get("svg_wireframe") and Path(pack["svg_wireframe"]).exists()


def test_review_cycle_skip_vlm_roundtrip(tmp_path):
    work = tmp_path / "sess"
    box = execute_build123d(
        "from build123d import Box\nresult = Box(30, 20, 8)",
        str(work / "part"),
        audit_tolerance=False,
    )
    assert box["ok"], box
    started = start_session(
        str(work),
        "Small enclosure body, M2.5 holes near corners.",
        artifact_path=box["exports"]["step"],
        metadata_json=json.dumps(
            {
                "board_width_mm": 30,
                "board_height_mm": 20,
                "mounting_holes": [
                    {"x_mm": 3, "y_mm": 3},
                    {"x_mm": 27, "y_mm": 17},
                ],
            }
        ),
    )
    assert started["ok"], started

    cycle = review_cycle(str(work), skip_vlm=True)
    assert cycle["ok"], cycle
    assert cycle["iteration"] == 1
    assert cycle["status"] == "needs_feedback"
    assert cycle["renders"]["svg_wireframe"]
    assert Path(cycle["renders"]["views_flat"]["shaded_iso"]).exists()

    fb = append_human_feedback(str(work), "Add 0.5mm more wall clearance around the USB cutout.")
    assert fb["ok"], fb
    st = session_status(str(work))
    assert st["ok"]
    assert st["human_feedback"]
    assert "USB" in st["human_feedback"][-1]["text"]
