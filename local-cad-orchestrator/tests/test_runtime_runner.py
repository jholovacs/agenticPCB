"""Project-scoped script runner."""

from __future__ import annotations

from pathlib import Path

from cad_orchestrator.app.tools import call_tool
from cad_orchestrator.projects.manager import create_project


def test_write_and_run_python(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))
    created = create_project("script-demo", design_intent="runtime test")
    assert created["ok"], created
    workdir = created["paths"]["ecad_scripts"]

    written = call_tool(
        "write_project_file",
        {
            "path": "hello.py",
            "content": "print('hello-from-runner')\n",
            "workdir": workdir,
        },
    )
    assert written["ok"], written

    ran = call_tool(
        "run_python",
        {"script_path": written["path"], "workdir": workdir},
    )
    assert ran["ok"], ran
    assert "hello-from-runner" in ran.get("stdout", "")


def test_run_python_inline_code(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))
    create_project("inline-demo")
    ran = call_tool(
        "run_python",
        {
            "code": "print(2 + 2)",
            "save_as": "ecad/scripts/add.py",
        },
    )
    assert ran["ok"], ran
    assert "4" in ran.get("stdout", "")


def test_read_list_and_append_project_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))
    created = create_project("docs-demo", title="Docs Demo", design_intent="selective read")
    assert created["ok"], created

    listed = call_tool("list_project_files", {"path": "docs", "glob": "*.md"})
    assert listed["ok"], listed
    paths = {f["path"] for f in listed["files"]}
    assert any(p.endswith("INDEX.md") for p in paths)
    assert any(p.endswith("requirements.md") for p in paths)

    section = call_tool(
        "read_project_file",
        {"path": "docs/requirements.md", "heading": "Goal"},
    )
    assert section["ok"], section
    assert "selective read" in section["content"]
    assert "## Constraints" not in section["content"]

    window = call_tool(
        "read_project_file",
        {"path": "docs/requirements.md", "start_line": 1, "max_lines": 3},
    )
    assert window["ok"], window
    assert window["end_line"] == 3
    assert len(window["content"].splitlines()) <= 3

    appended = call_tool(
        "write_project_file",
        {
            "path": "docs/decisions.md",
            "content": "\n### 2026-03-09 — Use topic files\n\n- **Decision:** one research note per part\n",
            "mode": "append",
        },
    )
    assert appended["ok"], appended
    assert appended["mode"] == "append"
    body = Path(appended["path"]).read_text(encoding="utf-8")
    assert "Use topic files" in body
