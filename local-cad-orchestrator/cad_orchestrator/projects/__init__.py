"""Per-design project folders, registry, and path helpers."""

from .manager import (
    archive_project,
    create_project,
    delete_project,
    get_active_project,
    get_project,
    list_projects,
    project_paths,
    projects_root,
    set_active_project,
    update_project,
)

__all__ = [
    "projects_root",
    "create_project",
    "list_projects",
    "get_project",
    "get_active_project",
    "set_active_project",
    "update_project",
    "archive_project",
    "delete_project",
    "project_paths",
]
