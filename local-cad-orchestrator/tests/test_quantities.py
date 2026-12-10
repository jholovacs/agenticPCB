"""Number+unit pre-filter for LLM prompts."""

from __future__ import annotations

from cad_orchestrator.app.quantities import annotate_quantities, parse_quantities


def test_parse_2000w():
    qs = parse_quantities("inline PEP meter for RF signal, up to 2000W.")
    assert len(qs) == 1
    q = qs[0]
    assert q.value == 2000
    assert q.unit == "W"
    assert q.dimension == "power"
    assert q.si_value == 2000
    assert "2000W" in q.raw or "2000 W" in q.raw


def test_parse_si_prefix_and_spaced():
    text = "Use a 3.3V rail, 50 ohm feed, 2.4GHz link, and 100 mA budget."
    qs = parse_quantities(text)
    by_dim = {q.dimension: q for q in qs}
    assert by_dim["voltage"].si_value == 3.3
    assert by_dim["resistance"].si_value == 50
    assert by_dim["frequency"].si_value == 2.4e9
    assert by_dim["current"].si_value == 0.1


def test_parse_kw_and_dbm():
    qs = parse_quantities("PA is 2kW PEP; sensor floor about -10dBm.")
    assert any(q.si_value == 2000 and q.unit == "W" for q in qs)
    assert any(q.unit == "dBm" and q.value == -10 for q in qs)


def test_annotate_appends_authoritative_block():
    original = "Design for 2000W with PL-259 connectors."
    annotated, qs = annotate_quantities(original)
    assert annotated.startswith(original)
    assert "[Pre-parsed quantities" in annotated
    assert "2000" in annotated
    assert qs[0].dimension == "power"


def test_annotate_noop_without_quantities():
    text = "Create an empty project named demo."
    annotated, qs = annotate_quantities(text)
    assert annotated == text
    assert qs == []

