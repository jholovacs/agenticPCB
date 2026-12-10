"""Bundle shaded / wireframe / SVG previews for a design-review iteration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cad_orchestrator.mcad.render import render_views


def render_review_pack(
    artifact_path: str,
    export_dir: str | None = None,
    *,
    styles: list[str] | None = None,
    views: list[str] | None = None,
    metadata: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
    """Render a review pack: shaded + wireframe PNGs and top SVG wireframe."""
    meta: dict[str, Any] | None
    if isinstance(metadata, str):
        raw = metadata.strip()
        if raw.startswith("{"):
            meta = json.loads(raw)
        elif Path(raw).exists():
            meta = json.loads(Path(raw).read_text(encoding="utf-8"))
        else:
            meta = None
    else:
        meta = metadata

    result = render_views(
        artifact_path,
        export_dir=export_dir,
        styles=styles or ["shaded", "wireframe", "hidden_line"],
        views=views,
        metadata=meta,
        include_svg_wireframe=True,
    )
    # Alias for callers that expect "views"
    result["views"] = result.get("views_flat") or {}
    return result
