"""Pytest fixtures and path bootstrap for cad-orchestrator smoke tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cad_orchestrator.config import load_config  # noqa: E402


@pytest.fixture(scope="session")
def toolchain():
    return load_config()


@pytest.fixture
def workdir(tmp_path_factory):
    return tmp_path_factory.mktemp("cad_orch")
