"""Standalone local app: Ollama agent + CLI + web UI (no Cursor required)."""

from cad_orchestrator.app.agent import run_agent_turn
from cad_orchestrator.app.tools import list_tool_specs

__all__ = ["run_agent_turn", "list_tool_specs"]
