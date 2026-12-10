"""Agent should nudge away from GUI handoff replies."""

from __future__ import annotations

from cad_orchestrator.app.agent import (
    _extract_tool_calls,
    _fetch_family_key,
    _filter_tools,
    _looks_like_gui_handoff,
    _normalize_fetch_url,
    _parse_text_tool_calls,
    _repeat_tool_key,
    _tool_detail,
    _tool_status_line,
    _user_wants_action,
)


def test_detects_gui_handoff_language():
    assert _looks_like_gui_handoff("Please open KiCad and place the footprints.")
    assert _looks_like_gui_handoff("You should open LTspice and run the sim.")
    assert not _looks_like_gui_handoff("I created the project and ran SPICE via tools.")


def test_detects_actionable_user_requests():
    assert _user_wants_action("design a PCB that measures PEP from a PL259 jack")
    assert _user_wants_action("create a project and simulate the filter")
    assert not _user_wants_action("what time is it?")


def test_recovers_pasted_project_create_json():
    blob = (
        '{"name": "project_create", "arguments": {"name": "PEP_Meter_2000W", '
        '"description": "RF PEP meter", "design_intent": "PL-259 + ESP32", "set_active": true}}'
    )
    calls = _parse_text_tool_calls(blob)
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "project_create"
    assert calls[0]["function"]["arguments"]["name"] == "PEP_Meter_2000W"

    recovered = _extract_tool_calls({"role": "assistant", "content": blob})
    assert recovered[0]["function"]["name"] == "project_create"


def test_recovers_malformed_web_fetch_paste():
    # Missing quote after { — seen from qwen text pastes
    blob = (
        "Lets fetch this.\n"
        '{name": "web_fetch", "arguments": '
        '{"url": "https://www.mouser.com/datasheet/2/43/x.pdf", "save": true}}\n'
    )
    calls = _parse_text_tool_calls(blob)
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "web_fetch"
    assert "mouser.com" in calls[0]["function"]["arguments"]["url"]


def test_tool_status_includes_context():
    assert "docs/requirements.md" in _tool_detail(
        "write_project_file", {"path": "docs/requirements.md", "content": "# hi"}
    )
    assert "Constraints" in _tool_detail(
        "read_project_file", {"path": "docs/requirements.md", "heading": "Constraints"}
    )
    assert "docs" in _tool_detail("list_project_files", {"path": "docs", "glob": "**/*.md"})
    assert "PL-259" in _tool_detail("web_search", {"query": "PL-259 connector datasheet"})
    line = _tool_status_line(
        "write_project_file", {"path": "docs/specs.md"}, done=True, ok=True
    )
    assert "docs/specs.md" in line
    assert "ok=True" in line


def test_recovers_concatenated_json_tool_calls():
    # Two complete objects back-to-back — previously failed with Extra data
    blob = (
        '{"name": "write_project_file", "arguments": {"path": "docs/requirements.md", '
        '"content": "# Requirements\\n\\nRF PEP meter."}}'
        '{"name": "write_project_file", "arguments": {"path": "docs/specs.md", '
        '"content": "# Specs\\n\\nPL-259 input."}}'
    )
    calls = _parse_text_tool_calls(blob)
    assert len(calls) == 2
    assert calls[0]["function"]["arguments"]["path"] == "docs/requirements.md"
    assert calls[1]["function"]["arguments"]["path"] == "docs/specs.md"


def test_recovers_json_with_literal_newlines_in_strings():
    # Models often paste real newlines inside JSON string values
    blob = (
        '{"name": "write_project_file", "arguments": {"path": "docs/requirements.md", '
        '"content": "# Requirements\n\nRF PEP meter."}}'
    )
    calls = _parse_text_tool_calls(blob)
    assert len(calls) == 1
    assert "RF PEP meter" in calls[0]["function"]["arguments"]["content"]


def test_recovers_json_with_invalid_backslash_escapes():
    # Model often emits Markdown list markers as \- inside JSON strings
    blob = (
        '{"name": "write_project_file", "arguments": {"path": "docs/requirements.md", '
        '"content": "## Goals\\n\\- Design a PCB\\n\\- Handle 2000W."}}'
    )
    calls = _parse_text_tool_calls(blob)
    assert len(calls) == 1
    body = calls[0]["function"]["arguments"]["content"]
    assert "- Design a PCB" in body
    assert "- Handle 2000W" in body


def test_recovers_positional_cli_write_project_file():
    blob = (
        'write_project_file docs/requirements.md "# Requirements\\n\\n'
        '## Goals\\n- Design a PCB."'
    )
    calls = _extract_tool_calls({"role": "assistant", "content": blob})
    assert len(calls) == 1
    assert calls[0]["function"]["arguments"]["path"] == "docs/requirements.md"
    assert "Design a PCB" in calls[0]["function"]["arguments"]["content"]


def test_normalize_fetch_url_collapses_duplicates():
    a = "https://www.Analog.com/media/en/technical-documentation/data-sheets/LTC5507ES6.pdf"
    b = "https://www.analog.com/media/en/technical-documentation/data-sheets/LTC5507ES6.pdf/"
    assert _normalize_fetch_url(a) == _normalize_fetch_url(b)
    assert _repeat_tool_key("web_fetch", {"url": a}) == _repeat_tool_key(
        "web_fetch", {"url": b}
    )


def test_alldatasheet_search_variants_share_family():
    a = "https://www.alldatasheet.com/view.jsp?Searchword=PL-259"
    b = "https://www.alldatasheet.com/view.jsp?Searchword=PL259+connector"
    assert _fetch_family_key(a) == _fetch_family_key(b)
    assert _repeat_tool_key("web_fetch", {"url": a}) == _repeat_tool_key(
        "web_fetch", {"url": b}
    )


def test_filter_tools_removes_blocked():
    tools = [
        {"type": "function", "function": {"name": "web_fetch"}},
        {"type": "function", "function": {"name": "write_project_file"}},
    ]
    filtered = _filter_tools(tools, {"web_fetch", "web_search"})
    names = {((t.get("function") or {}).get("name")) for t in filtered}
    assert names == {"write_project_file"}


def test_recovers_cli_style_write_project_file():
    blob = (
        'write_project_file path="docs/requirements.md" content="# Requirements\\n\\n'
        'Measure RF PEP from PL-259."'
    )
    calls = _extract_tool_calls({"role": "assistant", "content": blob})
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "write_project_file"
    assert calls[0]["function"]["arguments"]["path"] == "docs/requirements.md"
    assert "PL-259" in calls[0]["function"]["arguments"]["content"]
