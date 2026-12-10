"""Project registry and structured folder layout."""

from __future__ import annotations

from pathlib import Path

from cad_orchestrator.projects.manager import (
    archive_project,
    create_project,
    delete_project,
    get_active_project,
    get_project,
    list_projects,
    project_paths,
    set_active_project,
    update_project,
)


def test_create_list_active_and_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))

    created = create_project(
        "USB Carrier",
        title="USB-C Carrier",
        design_intent="50x35mm board with USB-C and LDO",
        tags=["smoke"],
    )
    assert created["ok"], created
    assert created["slug"] == "usb-carrier"
    root = Path(created["path"])
    assert (root / "project.json").exists()
    assert (root / "ecad" / "pcb").is_dir()
    assert (root / "mcad" / "enclosure").is_dir()
    assert (root / "review").is_dir()
    assert (root / "docs" / "requirements.md").is_file()
    assert (root / "docs" / "specs.md").is_file()
    assert (root / "docs" / "decisions.md").is_file()
    assert (root / "docs" / "research").is_dir()
    assert created.get("docs_seeded")

    listed = list_projects()
    assert listed["ok"]
    assert listed["count"] == 1
    assert listed["active_project"] == "usb-carrier"

    active = get_active_project()
    assert active["ok"]
    assert active["project"]["title"] == "USB-C Carrier"

    paths = project_paths()
    assert paths["ok"]
    assert Path(paths["paths"]["pcb"]).exists()
    assert "suggested" in paths
    assert paths["suggested"]["export_dir"]

    other = create_project("second-board", set_active=False)
    assert other["ok"]
    switched = set_active_project("second-board")
    assert switched["ok"]
    assert get_active_project()["project"]["slug"] == "second-board"

    updated = update_project(
        "usb-carrier",
        note="Decided on M2.5 standoffs",
        artifacts={"pcb": str(root / "ecad" / "pcb" / "usb-carrier.kicad_pcb")},
    )
    assert updated["ok"]
    got = get_project("usb-carrier")
    assert got["project"]["notes"]
    assert got["project"]["artifacts"]["pcb"]

    archived = archive_project("second-board")
    assert archived["ok"]
    assert archived["project"]["status"] == "archived"
    active_list = list_projects(include_archived=False)
    assert all(p["slug"] != "second-board" for p in active_list["projects"])


def test_delete_project_requires_confirm_then_removes(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))
    created = create_project("doomed-board", design_intent="temp")
    assert created["ok"]
    path = Path(created["path"])
    assert path.is_dir()

    blocked = delete_project("doomed-board", confirm=False)
    assert not blocked["ok"]
    assert blocked.get("needs_confirmation")
    assert path.is_dir()

    gone = delete_project("doomed-board", confirm=True)
    assert gone["ok"], gone
    assert gone["deleted"]
    assert not path.exists()
    listed = list_projects(include_archived=True)
    assert all(p["slug"] != "doomed-board" for p in listed["projects"])
    assert get_active_project().get("ok") is False
