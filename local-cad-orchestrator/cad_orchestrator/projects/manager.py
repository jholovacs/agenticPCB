"""Create, remember, and resolve structured CAD/ECAD project folders."""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from cad_orchestrator.config import load_dotenv_files, _project_root
from cad_orchestrator.projects.layout import (
    PROJECT_MANIFEST,
    REGISTRY_FILENAME,
    default_readme,
    ensure_layout,
    seed_doc_templates,
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(name: str) -> str:
    s = name.strip().lower().replace("_", "-")
    s = _SLUG_RE.sub("-", s).strip("-")
    return s or "project"


def projects_root() -> Path:
    """Workspace root that holds all projects (env CAD_PROJECTS_ROOT or <pkg>/projects)."""
    import os

    load_dotenv_files()
    env = os.environ.get("CAD_PROJECTS_ROOT", "").strip()
    root = Path(env).expanduser() if env else (_project_root() / "projects")
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def _registry_path() -> Path:
    return projects_root() / REGISTRY_FILENAME


def _load_registry() -> dict[str, Any]:
    path = _registry_path()
    if not path.exists():
        return {"version": 1, "active_project": None, "projects": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        data = {"version": 1, "active_project": None, "projects": {}}
    data.setdefault("version", 1)
    data.setdefault("active_project", None)
    data.setdefault("projects", {})
    return data


def _save_registry(reg: dict[str, Any]) -> None:
    path = _registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(reg, indent=2, default=str) + "\n", encoding="utf-8")


def _manifest_path(project_dir: Path) -> Path:
    return project_dir / PROJECT_MANIFEST


def _read_manifest(project_dir: Path) -> dict[str, Any] | None:
    path = _manifest_path(project_dir)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def _write_manifest(project_dir: Path, manifest: dict[str, Any]) -> None:
    manifest["updated_at"] = time.time()
    _manifest_path(project_dir).write_text(
        json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8"
    )


def _sync_registry_entry(reg: dict[str, Any], manifest: dict[str, Any]) -> None:
    slug = manifest["slug"]
    reg["projects"][slug] = {
        "id": manifest["id"],
        "slug": slug,
        "title": manifest.get("title") or slug,
        "path": manifest["path"],
        "status": manifest.get("status", "active"),
        "updated_at": manifest.get("updated_at"),
        "created_at": manifest.get("created_at"),
    }


def _rescan_disk(reg: dict[str, Any]) -> dict[str, Any]:
    """Pick up project folders that exist on disk but are missing from the registry."""
    root = projects_root()
    known_paths = {Path(p["path"]).resolve() for p in reg["projects"].values() if p.get("path")}
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if child.resolve() in known_paths:
            continue
        manifest = _read_manifest(child)
        if not manifest:
            # Adopt bare folder that looks like a project (has layout or we create manifest).
            continue
        _sync_registry_entry(reg, manifest)
    # Drop registry entries whose folders vanished.
    dead = [
        slug
        for slug, meta in reg["projects"].items()
        if not Path(meta.get("path", "")).exists()
    ]
    for slug in dead:
        del reg["projects"][slug]
        if reg.get("active_project") == slug:
            reg["active_project"] = None
    return reg


def create_project(
    name: str,
    title: str | None = None,
    description: str = "",
    design_intent: str = "",
    *,
    set_active: bool = True,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Create a structured project folder and register it."""
    slug = _slugify(name)
    root = projects_root()
    project_dir = root / slug
    if project_dir.exists() and _manifest_path(project_dir).exists():
        return {
            "ok": False,
            "errors": [f"Project '{slug}' already exists at {project_dir}"],
            "slug": slug,
            "path": str(project_dir),
        }

    paths = ensure_layout(project_dir)
    now = time.time()
    manifest: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "slug": slug,
        "title": title or name.strip() or slug,
        "description": description,
        "design_intent": design_intent,
        "status": "active",  # active | paused | archived
        "tags": list(tags or []),
        "path": str(project_dir.resolve()),
        "paths": paths,
        "created_at": now,
        "updated_at": now,
        "artifacts": {
            "netlist": None,
            "spice": None,
            "pcb": None,
            "step": None,
            "enclosure_base": None,
            "enclosure_lid": None,
        },
        "notes": [],
    }
    _write_manifest(project_dir, manifest)

    readme = project_dir / "README.md"
    if not readme.exists():
        readme.write_text(
            default_readme(slug, manifest["title"], design_intent),
            encoding="utf-8",
        )

    seeded_docs = seed_doc_templates(
        project_dir, title=manifest["title"], design_intent=design_intent
    )

    reg = _load_registry()
    _sync_registry_entry(reg, manifest)
    if set_active:
        reg["active_project"] = slug
    _save_registry(reg)

    return {
        "ok": True,
        "id": manifest["id"],
        "slug": slug,
        "title": manifest["title"],
        "path": manifest["path"],
        "paths": paths,
        "docs_seeded": seeded_docs,
        "status": "active",
        "active": bool(set_active),
        "message": (
            f"Created project '{slug}'. "
            "Keep docs/INDEX.md current. Prefer docs/research/<topic>.md for detail; "
            "read only the files/sections needed for the next step."
        ),
    }


def list_projects(*, include_archived: bool = False) -> dict[str, Any]:
    reg = _rescan_disk(_load_registry())
    _save_registry(reg)
    items = []
    for slug, meta in sorted(reg["projects"].items(), key=lambda kv: kv[0]):
        if not include_archived and meta.get("status") == "archived":
            continue
        manifest = _read_manifest(Path(meta["path"])) if meta.get("path") else None
        items.append(
            {
                **meta,
                "active": reg.get("active_project") == slug,
                "design_intent": (manifest or {}).get("design_intent"),
                "description": (manifest or {}).get("description"),
                "tags": (manifest or {}).get("tags") or [],
            }
        )
    return {
        "ok": True,
        "root": str(projects_root()),
        "active_project": reg.get("active_project"),
        "count": len(items),
        "projects": items,
    }


def get_project(name_or_id: str | None = None) -> dict[str, Any]:
    """Resolve by slug, id, or active project when name_or_id is None/empty."""
    reg = _rescan_disk(_load_registry())
    _save_registry(reg)

    key = (name_or_id or "").strip()
    if not key:
        key = reg.get("active_project") or ""
    if not key:
        return {
            "ok": False,
            "errors": ["No project specified and no active project. Call project_create or project_set_active."],
        }

    slug = None
    meta = reg["projects"].get(_slugify(key))
    if meta:
        slug = meta["slug"]
    else:
        for s, m in reg["projects"].items():
            if m.get("id") == key or m.get("slug") == key:
                slug = s
                meta = m
                break

    if not slug or not meta:
        return {"ok": False, "errors": [f"Project not found: {name_or_id}"], "root": str(projects_root())}

    project_dir = Path(meta["path"])
    manifest = _read_manifest(project_dir)
    if not manifest:
        return {"ok": False, "errors": [f"Missing {PROJECT_MANIFEST} in {project_dir}"]}

    # Refresh path map in case layout gained new folders; seed docs if missing.
    paths = ensure_layout(project_dir)
    seed_doc_templates(
        project_dir,
        title=manifest.get("title") or slug,
        design_intent=manifest.get("design_intent") or "",
    )
    manifest["paths"] = paths
    _write_manifest(project_dir, manifest)
    _sync_registry_entry(reg, manifest)
    _save_registry(reg)

    return {
        "ok": True,
        "active": reg.get("active_project") == slug,
        "project": manifest,
        "paths": paths,
        "root": str(projects_root()),
    }


def get_active_project() -> dict[str, Any]:
    return get_project(None)


def set_active_project(name_or_id: str) -> dict[str, Any]:
    got = get_project(name_or_id)
    if not got.get("ok"):
        return got
    slug = got["project"]["slug"]
    reg = _load_registry()
    reg["active_project"] = slug
    _save_registry(reg)
    return {
        "ok": True,
        "active_project": slug,
        "path": got["project"]["path"],
        "paths": got["paths"],
        "message": f"Active project is now '{slug}'.",
    }


def update_project(
    name_or_id: str | None = None,
    *,
    title: str | None = None,
    description: str | None = None,
    design_intent: str | None = None,
    status: str | None = None,
    tags: list[str] | None = None,
    artifacts: dict[str, Any] | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    got = get_project(name_or_id)
    if not got.get("ok"):
        return got
    manifest = got["project"]
    project_dir = Path(manifest["path"])

    if title is not None:
        manifest["title"] = title
    if description is not None:
        manifest["description"] = description
    if design_intent is not None:
        manifest["design_intent"] = design_intent
    if status is not None:
        if status not in {"active", "paused", "archived"}:
            return {"ok": False, "errors": [f"Invalid status '{status}'"]}
        manifest["status"] = status
    if tags is not None:
        manifest["tags"] = list(tags)
    if artifacts:
        manifest.setdefault("artifacts", {}).update(artifacts)
    if note and note.strip():
        manifest.setdefault("notes", []).append({"ts": time.time(), "text": note.strip()})

    _write_manifest(project_dir, manifest)
    reg = _load_registry()
    _sync_registry_entry(reg, manifest)
    if manifest.get("status") == "archived" and reg.get("active_project") == manifest["slug"]:
        reg["active_project"] = None
    _save_registry(reg)

    return {"ok": True, "project": manifest, "paths": manifest.get("paths") or project_paths(manifest["slug"])}


def archive_project(name_or_id: str) -> dict[str, Any]:
    return update_project(name_or_id, status="archived")


def delete_project(name_or_id: str, *, confirm: bool = False) -> dict[str, Any]:
    """Permanently delete a project folder and drop it from the registry.

    Requires ``confirm=True`` (UI modal / explicit tool arg) so deletes are never accidental.
    """
    if not confirm:
        return {
            "ok": False,
            "needs_confirmation": True,
            "errors": ["Deletion requires confirm=true after explicit user confirmation."],
            "message": (
                f"Confirm permanent delete of project '{name_or_id}'? "
                "This removes the folder and cannot be undone. Call again with confirm=true."
            ),
        }

    got = get_project(name_or_id)
    if not got.get("ok"):
        return got

    manifest = got["project"]
    slug = manifest["slug"]
    project_dir = Path(manifest["path"]).resolve()
    root = projects_root().resolve()

    try:
        project_dir.relative_to(root)
    except ValueError:
        return {
            "ok": False,
            "errors": [f"Refusing to delete path outside projects root: {project_dir}"],
            "slug": slug,
        }

    if project_dir == root:
        return {"ok": False, "errors": ["Refusing to delete the projects root itself."]}

    if project_dir.exists():
        shutil.rmtree(project_dir)

    reg = _load_registry()
    reg["projects"].pop(slug, None)
    if reg.get("active_project") == slug:
        reg["active_project"] = None
    _save_registry(reg)

    return {
        "ok": True,
        "deleted": True,
        "slug": slug,
        "path": str(project_dir),
        "active_project": reg.get("active_project"),
        "message": f"Deleted project '{slug}' and removed {project_dir}.",
    }


def project_paths(name_or_id: str | None = None) -> dict[str, Any]:
    """Return the structured path map for a project (active if unspecified)."""
    got = get_project(name_or_id)
    if not got.get("ok"):
        return got
    return {
        "ok": True,
        "slug": got["project"]["slug"],
        "path": got["project"]["path"],
        "paths": got["paths"],
        "suggested": {
            "netlist_workdir": got["paths"].get("netlists"),
            "spice_dir": got["paths"].get("spice"),
            "pcb_path": str(Path(got["paths"]["pcb"]) / f"{got['project']['slug']}.kicad_pcb"),
            "export_dir": got["paths"].get("export"),
            "enclosure_dir": got["paths"].get("enclosure"),
            "review_dir": got["paths"].get("review"),
            "mcad_scripts": got["paths"].get("mcad_scripts"),
            "ecad_scripts": got["paths"].get("ecad_scripts"),
        },
    }
