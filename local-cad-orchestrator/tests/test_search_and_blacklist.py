"""Project doc search + fetch blacklist."""

from __future__ import annotations

from pathlib import Path

from cad_orchestrator.app.tools import call_tool
from cad_orchestrator.projects.manager import create_project, set_active_project
from cad_orchestrator.runtime import fetch_blacklist as bl
from cad_orchestrator.runtime.net import web_fetch


def test_search_project_files_finds_docs(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))
    created = create_project("search-demo", design_intent="50 ohm PEP meter 2000W")
    assert created["ok"], created
    set_active_project("search-demo")

    written = call_tool(
        "write_project_file",
        {
            "path": "docs/research/pl259.md",
            "content": "# PL-259\n\nImpedance target is 50 ohm at the connectors.\n",
        },
    )
    assert written["ok"], written

    found = call_tool("search_project_files", {"query": "50 ohm", "path": "docs"})
    assert found["ok"], found
    assert found["count"] >= 1
    assert any("pl259.md" in m["path"] for m in found["matches"])


def test_blacklist_blocks_web_fetch(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))
    created = create_project("bl-demo", design_intent="blacklist test")
    assert created["ok"], created
    set_active_project("bl-demo")

    # Clear soft-fail state
    bl._soft_fails.clear()
    added = bl.add_to_blacklist("amphenolrf.com", "HTTP 403 bot block")
    assert added["ok"]
    path = Path(added["path"])
    assert path.exists()
    assert "amphenolrf.com" in path.read_text(encoding="utf-8")

    out = web_fetch("https://www.amphenolrf.com/products/123", save=False)
    assert out["ok"] is False
    assert out.get("blacklisted") is True


def test_fetch_family_collapses_blacklisted_host(tmp_path, monkeypatch):
    from cad_orchestrator.app.agent import _fetch_family_key

    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))
    create_project("family-demo")
    set_active_project("family-demo")
    bl._soft_fails.clear()
    bl.add_to_blacklist("example-blacklisted.test", "unit test block")
    a = "https://www.example-blacklisted.test/a.pdf"
    b = "https://example-blacklisted.test/other/b.pdf"
    assert _fetch_family_key(a) == _fetch_family_key(b)
    assert _fetch_family_key(a).startswith("web_fetch:host:example-blacklisted.test")


def test_soft_failures_blacklist_after_threshold(tmp_path, monkeypatch):
    monkeypatch.setenv("CAD_PROJECTS_ROOT", str(tmp_path / "projects"))
    create_project("soft-demo")
    set_active_project("soft-demo")
    bl._soft_fails.clear()

    r1 = bl.record_fetch_failure(
        "https://example-timeout.test/a.pdf",
        errors=["ReadTimeout: timed out"],
        bot_blocked=False,
    )
    assert r1["blacklisted"] is False
    r2 = bl.record_fetch_failure(
        "https://example-timeout.test/b.pdf",
        errors=["ReadTimeout: timed out"],
        bot_blocked=False,
    )
    assert r2["blacklisted"] is True
    assert bl.is_host_blacklisted("example-timeout.test")
