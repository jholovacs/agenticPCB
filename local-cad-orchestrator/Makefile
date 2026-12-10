# cad-orchestrator — local app lifecycle
# Requires: GNU make, uv, bash (Git Bash / macOS / Linux)

.PHONY: help setup sync env status models models-optional tools install-tools \
	run run-chat test clean doctor

UV ?= uv
PORT ?= 8765
HOST ?= 127.0.0.1
SHELL := /bin/bash

help:
	@echo "cad-orchestrator"
	@echo ""
	@echo "  make setup            Create .env (if missing) + install Python deps"
	@echo "  make tools            Install/verify 3rd-party CAD software (KiCad, LTspice, ...)"
	@echo "  make models           Pull required Ollama models onto OLLAMA_HOST (asks first)"
	@echo "  make models-optional  Also pull optional models (e.g. qwen2.5:72b)"
	@echo "  make status           Show Ollama / toolchain / projects readiness"
	@echo "  make run              Start local web UI (http://$(HOST):$(PORT))"
	@echo "  make run-chat         Interactive terminal agent"
	@echo "  make test             Run pytest"
	@echo "  make doctor           setup + status (quick health check)"
	@echo ""
	@echo "Variables: PORT=$(PORT) HOST=$(HOST) UV=$(UV)"

# --- Setup -------------------------------------------------------------------

setup: env sync
	@echo ""
	@echo "Setup complete. Next:"
	@echo "  1. Edit .env  (OLLAMA_HOST, optional OLLAMA_CHAT_MODEL)"
	@echo "  2. make tools"
	@echo "  3. make models"
	@echo "  4. make run"

env:
	@if [ ! -f .env ]; then \
		cp .env.example .env; \
		echo "Created .env from .env.example — edit OLLAMA_HOST before make run"; \
	else \
		echo ".env already present"; \
	fi

sync:
	$(UV) sync --extra dev --extra render

# --- Third-party CAD software ------------------------------------------------

tools install-tools:
	@chmod +x scripts/install_tools.sh 2>/dev/null || true
	bash scripts/install_tools.sh

# --- Ollama models (remote-aware via OLLAMA_HOST) ----------------------------

models:
	$(UV) run python scripts/pull_models.py

models-optional:
	$(UV) run python scripts/pull_models.py --optional

models-yes:
	$(UV) run python scripts/pull_models.py --yes

# --- Run ---------------------------------------------------------------------

status:
	$(UV) run cad-app status

run:
	@echo "Starting cad-app at http://$(HOST):$(PORT)"
	@echo "Ctrl+C to stop"
	$(UV) run cad-app serve --host $(HOST) --port $(PORT)

run-chat:
	$(UV) run cad-app chat -v

test:
	$(UV) run pytest -q

doctor: setup status

clean:
	rm -rf .venv .pytest_cache *.egg-info
	@find . -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
	@echo "Removed local build caches (.venv included). Run make setup again."
