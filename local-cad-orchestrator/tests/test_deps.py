"""Dependency diagnosis and Ollama model permission gates."""

from __future__ import annotations

from cad_orchestrator.config import DEFAULT_OLLAMA_HOST, detect_ollama_host, load_config
from cad_orchestrator.deps import diagnose_toolchain, ensure_ollama_model, require_deps
from cad_orchestrator.vlm.inspector import model_available


def test_ollama_host_from_env_or_default(monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    # Reload path: detect reads os.environ; without .env injection in this isolated case
    # we only assert normalize/default constant is public-safe.
    assert DEFAULT_OLLAMA_HOST == "http://localhost:11434"
    monkeypatch.setenv("OLLAMA_HOST", "http://example.test:11434")
    assert detect_ollama_host() == "http://example.test:11434"


def test_diagnose_toolchain_lists_kicad_and_models():
    report = diagnose_toolchain()
    ids = {d["id"] for d in report["dependencies"]}
    assert "kicad_cli" in ids
    assert "kicad_python" in ids
    assert "spice_any" in ids
    assert "ollama" in ids
    assert "models" in report
    assert isinstance(report["missing_required"], list)
    assert "ollama_host" in report
    assert report["ollama_host"].startswith("http")


def test_model_available_matching():
    installed = ["qwen2.5vl:32b", "qwen2.5-coder:32b-q4_K_M"]
    assert model_available("qwen2.5vl:32b", installed)
    assert model_available("qwen2.5-coder:32b", installed)
    assert not model_available("totally-missing:1b", installed)


def test_ensure_model_needs_permission_when_missing(monkeypatch):
    cfg = load_config()

    def fake_probe(host, timeout=3.0):
        return {"ok": True, "models": ["other:1b"], "error": None, "host": host}

    monkeypatch.setattr("cad_orchestrator.deps.probe_ollama", fake_probe)
    result = ensure_ollama_model("qwen2.5vl:32b", allow_pull=False, cfg=cfg)
    assert result["present"] is False
    assert result["needs_permission"] is True
    assert result["ok"] is False
    assert "permission_prompt" in result
    assert "allow_pull" in result["message"]


def test_require_deps_kicad_shape():
    cfg = load_config()
    if cfg.has_kicad:
        assert require_deps("kicad", cfg=cfg) is None
    else:
        err = require_deps("kicad", cfg=cfg)
        assert err is not None
        assert err["error"] == "missing_dependencies"
        assert err["missing"]
