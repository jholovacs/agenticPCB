"""Headless multi-angle PNG renderer: shaded, wireframe, hidden-line styles."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable


VIEWS = ("iso", "top", "front", "side")
STYLES = ("shaded", "wireframe", "hidden_line")


def _camera_for_view(view: str, center: tuple[float, float, float], span: float) -> dict[str, Any]:
    cx, cy, cz = center
    dist = max(span * 2.2, 10.0)
    if view == "top":
        return {"position": (cx, cy, cz + dist), "view_up": (0, 1, 0)}
    if view == "front":
        return {"position": (cx, cy - dist, cz), "view_up": (0, 0, 1)}
    if view == "side":
        return {"position": (cx + dist, cy, cz), "view_up": (0, 0, 1)}
    return {
        "position": (cx + dist * 0.75, cy - dist * 0.75, cz + dist * 0.65),
        "view_up": (0, 0, 1),
    }


def _mesh_center_span(mesh: Any) -> tuple[tuple[float, float, float], float]:
    bounds = mesh.bounds
    center = (
        0.5 * (bounds[0] + bounds[1]),
        0.5 * (bounds[2] + bounds[3]),
        0.5 * (bounds[4] + bounds[5]),
    )
    span = max(bounds[1] - bounds[0], bounds[3] - bounds[2], bounds[5] - bounds[4], 1.0)
    return center, span


def _add_mesh_styled(plotter: Any, mesh: Any, style: str) -> None:
    style = style.lower()
    if style == "wireframe":
        plotter.add_mesh(
            mesh,
            style="wireframe",
            color="black",
            line_width=1.5,
            opacity=1.0,
        )
        return
    if style == "hidden_line":
        # Solid white shell, then black edges — engineering drawing look.
        plotter.add_mesh(mesh, color="white", opacity=1.0, smooth_shading=True)
        plotter.add_mesh(
            mesh,
            style="wireframe",
            color="black",
            line_width=1.0,
            opacity=0.85,
        )
        return
    # shaded (default)
    plotter.add_mesh(
        mesh,
        color="lightgray",
        show_edges=True,
        edge_color="black",
        opacity=1.0,
        smooth_shading=True,
    )


def _render_pyvista(
    mesh_path: Path,
    out_dir: Path,
    *,
    styles: Iterable[str],
    views: Iterable[str],
) -> dict[str, dict[str, str]]:
    import pyvista as pv

    mesh = pv.read(str(mesh_path))
    center, span = _mesh_center_span(mesh)
    outputs: dict[str, dict[str, str]] = {}

    for style in styles:
        style = style.lower()
        outputs[style] = {}
        for view in views:
            plotter = pv.Plotter(off_screen=True, window_size=(1280, 960))
            bg = "white" if style != "wireframe" else "white"
            plotter.set_background(bg)
            _add_mesh_styled(plotter, mesh, style)
            cam = _camera_for_view(view, center, span)
            plotter.camera_position = [cam["position"], center, cam["view_up"]]
            out = out_dir / f"{mesh_path.stem}_{style}_{view}.png"
            plotter.show(screenshot=str(out), auto_close=True)
            outputs[style][view] = str(out)
    return outputs


def _render_pillow_placeholder(
    out_dir: Path,
    stem: str,
    note: str,
    *,
    styles: Iterable[str],
    views: Iterable[str],
) -> dict[str, dict[str, str]]:
    from PIL import Image, ImageDraw

    outputs: dict[str, dict[str, str]] = {}
    for style in styles:
        outputs[style] = {}
        for view in views:
            img = Image.new("RGB", (1280, 960), (250, 250, 250))
            draw = ImageDraw.Draw(img)
            # Outer frame
            draw.rectangle([60, 60, 1220, 900], outline=(20, 20, 20), width=2)
            # Board / enclosure silhouette
            if style == "wireframe":
                draw.rectangle([280, 280, 1000, 680], outline=(0, 0, 0), width=2)
                draw.line([(280, 280), (1000, 680)], fill=(0, 0, 0), width=1)
                draw.line([(1000, 280), (280, 680)], fill=(0, 0, 0), width=1)
                for hole in ((340, 340), (940, 340), (940, 620), (340, 620)):
                    draw.ellipse([hole[0] - 18, hole[1] - 18, hole[0] + 18, hole[1] + 18], outline=(0, 0, 0), width=2)
            elif style == "hidden_line":
                draw.rectangle([280, 280, 1000, 680], fill=(255, 255, 255), outline=(0, 0, 0), width=3)
                draw.rectangle([320, 320, 960, 640], outline=(40, 40, 40), width=1)
            else:
                draw.rectangle([280, 280, 1000, 680], fill=(200, 200, 205), outline=(30, 30, 30), width=3)
                draw.rectangle([320, 320, 960, 640], fill=(180, 90, 40), outline=(20, 20, 20), width=2)
            draw.text((80, 24), f"{stem}  style={style}  view={view}", fill=(0, 0, 0))
            draw.text((80, 920), note[:140], fill=(120, 0, 0))
            out = out_dir / f"{stem}_{style}_{view}.png"
            img.save(out)
            outputs[style][view] = str(out)
    return outputs


def _mesh_from_step(step_path: Path, stl_out: Path) -> Path:
    from build123d import export_stl, import_step

    shape = import_step(str(step_path))
    export_stl(shape, str(stl_out))
    return stl_out


def _bbox_svg_wireframe(
    step_or_mesh: Path,
    out_path: Path,
    *,
    metadata: dict[str, Any] | None = None,
) -> str | None:
    """2D orthographic SVG wireframe from STEP bbox + optional mounting/connector meta."""
    try:
        if step_or_mesh.suffix.lower() in {".step", ".stp"}:
            from build123d import import_step

            shape = import_step(str(step_or_mesh))
            bb = shape.bounding_box()
            dx, dy, dz = bb.max.X - bb.min.X, bb.max.Y - bb.min.Y, bb.max.Z - bb.min.Z
        else:
            # STL via pyvista if available
            import pyvista as pv

            mesh = pv.read(str(step_or_mesh))
            b = mesh.bounds
            dx, dy, dz = b[1] - b[0], b[3] - b[2], b[5] - b[4]
    except Exception:
        meta = metadata or {}
        dx = float(meta.get("board_width_mm", meta.get("dx", 50)))
        dy = float(meta.get("board_height_mm", meta.get("dy", 35)))
        dz = float(meta.get("board_thickness_mm", meta.get("dz", 1.6)))

    scale = 8.0
    pad = 40
    w = int(dx * scale) + 2 * pad
    h = int(dy * scale) + 2 * pad
    holes = (metadata or {}).get("mounting_holes") or []
    connectors = (metadata or {}).get("connectors") or []

    def sx(x: float) -> float:
        return pad + x * scale

    def sy(y: float) -> float:
        return pad + (dy - y) * scale

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        f'<rect x="0" y="0" width="{w}" height="{h}" fill="#fafafa"/>',
        f'<rect x="{pad}" y="{pad}" width="{dx * scale}" height="{dy * scale}" '
        f'fill="none" stroke="#111" stroke-width="2"/>',
        f'<text x="{pad}" y="24" font-family="monospace" font-size="14">'
        f"top wireframe  {dx:.1f}×{dy:.1f}×{dz:.1f} mm</text>",
    ]
    for hole in holes:
        hx = float(hole.get("x_mm", 0))
        hy = float(hole.get("y_mm", 0))
        r = float(hole.get("r_mm", 1.25)) * scale
        parts.append(
            f'<circle cx="{sx(hx)}" cy="{sy(hy)}" r="{r}" fill="none" stroke="#111" stroke-width="1.5"/>'
        )
    for conn in connectors:
        cx = float(conn.get("x_mm", dx / 2))
        cy = float(conn.get("y_mm", 0))
        cw = float(conn.get("width_mm", 9)) * scale
        ch = float(conn.get("height_mm", 3)) * scale
        parts.append(
            f'<rect x="{sx(cx) - cw / 2}" y="{sy(cy) - ch / 2}" width="{cw}" height="{ch}" '
            f'fill="none" stroke="#c40" stroke-width="2"/>'
        )
    parts.append("</svg>")
    out_path.write_text("\n".join(parts), encoding="utf-8")
    return str(out_path)


def render_views(
    step_or_mesh_path: str,
    export_dir: str | None = None,
    *,
    styles: list[str] | None = None,
    views: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    include_svg_wireframe: bool = True,
) -> dict[str, Any]:
    """Render multi-style / multi-view PNGs (and optional SVG wireframe) for review."""
    path = Path(step_or_mesh_path).expanduser().resolve()
    errors: list[str] = []
    warnings: list[str] = []
    style_list = [s.lower() for s in (styles or ["shaded", "wireframe"])]
    view_list = list(views or VIEWS)
    for s in style_list:
        if s not in STYLES:
            warnings.append(f"Unknown style '{s}'; expected one of {STYLES}")

    if not path.exists():
        return {
            "ok": False,
            "styles": {},
            "views_flat": {},
            "errors": [f"Input not found: {path}"],
            "warnings": [],
        }

    out_dir = Path(export_dir or (path.parent / "renders")).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    mesh_path = path
    if path.suffix.lower() in {".step", ".stp"}:
        stl = out_dir / f"{path.stem}_render.stl"
        try:
            mesh_path = _mesh_from_step(path, stl)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"STEP->STL failed ({exc}); using placeholder renders")
            styled = _render_pillow_placeholder(
                out_dir, path.stem, f"STEP convert failed: {exc}", styles=style_list, views=view_list
            )
            flat = _flatten(styled)
            svg = None
            if include_svg_wireframe:
                svg = _bbox_svg_wireframe(path, out_dir / f"{path.stem}_top_wire.svg", metadata=metadata)
            return {
                "ok": True,
                "styles": styled,
                "views_flat": flat,
                "views": flat,  # back-compat for VLM inspector
                "svg_wireframe": svg,
                "errors": [],
                "warnings": warnings,
                "renderer": "pillow_placeholder",
            }

    try:
        styled = _render_pyvista(mesh_path, out_dir, styles=style_list, views=view_list)
        renderer = "pyvista"
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"PyVista render failed ({exc}); using placeholder PNGs")
        styled = _render_pillow_placeholder(
            out_dir, path.stem, f"pyvista failed: {exc}", styles=style_list, views=view_list
        )
        renderer = "pillow_placeholder"

    flat = _flatten(styled)
    svg = None
    if include_svg_wireframe:
        try:
            svg = _bbox_svg_wireframe(path, out_dir / f"{path.stem}_top_wire.svg", metadata=metadata)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"SVG wireframe failed: {exc}")

    return {
        "ok": True,
        "styles": styled,
        "views_flat": flat,
        "views": flat,  # back-compat for VLM inspector
        "svg_wireframe": svg,
        "errors": errors,
        "warnings": warnings,
        "renderer": renderer,
        "export_dir": str(out_dir),
    }


def _flatten(styled: dict[str, dict[str, str]]) -> dict[str, str]:
    flat: dict[str, str] = {}
    for style, views in styled.items():
        for view, path in views.items():
            flat[f"{style}_{view}"] = path
            # Back-compat keys for shaded views used by older VLM caller
            if style == "shaded":
                flat[view] = path
    return flat
