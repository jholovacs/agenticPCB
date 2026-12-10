"""Local app tool registry smoke tests."""

from __future__ import annotations

from cad_orchestrator.app.tools import call_tool, list_tool_specs


def test_tool_specs_nonempty():
    specs = list_tool_specs()
    names = {s["function"]["name"] for s in specs}
    assert "project_create" in names
    assert "diagnose_dependencies" in names
    assert "design_review_cycle" in names
    assert "web_search" in names
    assert "web_fetch" in names
    assert "read_project_file" in names
    assert "list_project_files" in names
    assert "search_project_files" in names


def test_call_diagnose_tool():
    result = call_tool("diagnose_dependencies", {})
    assert "ok" in result
    assert "dependencies" in result or "errors" in result


def test_project_create_via_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))
    result = call_tool(
        "project_create",
        {"name": "local-app-demo", "design_intent": "demo board"},
    )
    assert result.get("ok"), result
    assert result["slug"] == "local-app-demo"
    paths = call_tool("project_paths", {})
    assert paths.get("ok")
    assert "pcb" in paths.get("paths", {})
