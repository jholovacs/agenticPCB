# cad-orchestrator

Local CAD/ECAD orchestrator: a **standalone app** that talks to your **Ollama** server and drives **KiCad**, **SPICE**, and **build123d** to design, simulate, and verify PCBs plus matching 3D-printed enclosures.

Cursor is **not required**. An optional MCP bridge remains for IDE use; day-to-day use is `cad-app`.

## Requirements

| Piece | Notes |
|-------|--------|
| Python 3.11+ | via [uv](https://github.com/astral-sh/uv) |
| Ollama | HTTP API reachable from this machine (`OLLAMA_HOST`) |
| KiCad 10+ | `kicad-cli` + bundled Python (`pcbnew`) |
| LTspice and/or ngspice | batch SPICE; LTspice is fine on Windows |
| Optional | Freerouting JAR, Java; PyVista/VTK for nicer 3D renders |

## Install & first spin

From `local-cad-orchestrator/` (needs [uv](https://github.com/astral-sh/uv) and GNU `make`):

```bash
cd local-cad-orchestrator
make setup          # .env + Python deps
# Edit .env → set OLLAMA_HOST
make tools          # KiCad / LTspice / Freerouting / Java (best-effort)
make models         # pull required models onto OLLAMA_HOST (asks first)
make status
make run            # http://127.0.0.1:8765
```

### Make targets

| Target | What it does |
|--------|----------------|
| `make setup` | Create `.env` if missing + `uv sync --extra dev --extra render` |
| `make tools` | Install/verify KiCad, LTspice, Freerouting JAR, Java |
| `make models` | Pull required Ollama models to `OLLAMA_HOST` (prompts for OK) |
| `make models-optional` | Also pull optional models (e.g. `qwen2.5:72b`) |
| `make status` | Readiness: Ollama, toolchain, projects |
| `make run` | Start web UI (`HOST`/`PORT` overridable) |
| `make run-chat` | Terminal agent with tool tracing |
| `make test` | `pytest` |
| `make doctor` | `setup` + `status` |
| `make help` | List targets |

Examples:

```bash
make run PORT=9000
make models-yes          # pull required models without prompting
```

Equivalent without make:

```bash
cp .env.example .env   # edit OLLAMA_HOST
uv sync --extra dev --extra render
uv run cad-app status
uv run cad-app serve
```

Chat slash commands: `/quit`, `/status`, `/clear`, `/model <name>`.

### First conversation ideas

In the web UI or `cad-app chat`, try:

1. “Check dependencies and list projects.”
2. “Create a project called usb-carrier for a 50×35 mm board with USB-C and an LDO.”
3. “Show me the project paths and start a design review session.”

The agent will use tools (`project_create`, `web_search`, `web_fetch`, `design_review_cycle`, …) against folders under `projects/`.

Chat is **persisted per project** under `docs/chat_history.json` (plus a full `docs/chat.jsonl` transcript) and reloaded into the model context each turn. When estimated usage reaches **~80%** of the model context window, older turns are summarized and compacted automatically. Use `web_search` / `web_fetch` for datasheets and manufacturer specs (saved under `artifacts/`).

## Configuration (`.env` only)

Machine-specific values stay in **`.env`** (gitignored). Copy from `.env.example`:

| Variable | Purpose |
|----------|---------|
| `OLLAMA_HOST` | Ollama HTTP base URL |
| `OLLAMA_CHAT_MODEL` | Preferred agent model (optional; auto-picks an installed tag) |
| `CAD_PROJECTS_ROOT` | Project workspace (default: `./projects`) |
| `KICAD_CLI_PATH` / `KICAD_PYTHON_PATH` | Override KiCad binaries if auto-detect fails |
| `NGSPICE_PATH` / `LTSPICE_PATH` | SPICE simulators |
| `FREEROUTING_JAR` | Optional auto-router |

**Never commit `.env`.** Do not put LAN IPs or hostnames in docs.

### Models

The agent uses whatever chat model Ollama has (or `OLLAMA_CHAT_MODEL`). Visual review prefers `qwen2.5vl:32b`; code-oriented planning prefers `qwen2.5-coder:32b`.

If a model is missing, tools return `needs_permission` — **ask before** calling with `allow_pull=true`. Nothing is auto-pulled.

## Projects

```bash
# Via agent tools, or conceptually:
# project_create → project_paths → work in those folders
```

Layout under `projects/<slug>/` (or `CAD_PROJECTS_ROOT`):

```text
<slug>/
  project.json              # metadata + remembered artifacts
  README.md
  ecad/netlists|spice|pcb|export|scripts/
  mcad/scripts|enclosure|step|stl/
  review/                   # shaded / wireframe review iterations
  docs/
    requirements.md         # goals, constraints, interfaces
    specs.md                # electrical / RF / mechanical specs
    decisions.md            # design decisions
    research/               # datasheet summaries & trade studies
    chat_history.json       # compacted agent memory (in context)
    chat.jsonl              # full transcript audit log
  artifacts/                # fetched datasheets / misc
```


`projects/*` is gitignored so local designs stay private. The registry file remembers active projects on disk.

## Design rules

1. **No raw ECAD/MCAD text edits** — mutate via SKiDL, `pcbnew` (KiCad Python), `build123d`, `spicelib`, and CLIs (`kicad-cli`, ngspice, LTspice, freerouting).
2. **Structured JSON** from every tool (`ok`, metrics, `errors`) for closed-loop correction.
3. **ABI isolation** — `pcbnew` under KiCad’s Python; app / `build123d` under this `uv` env.
4. **Permissioned model installs** — detect missing tags; pull only after explicit approval.
5. **Toolchain diagnosis** — missing KiCad/SPICE/etc. reported up front; tools refuse early when required deps are absent.

## Pipeline

| Stage | What runs |
|------|-----------|
| 1 Projects | create / list / active / paths |
| 2 Connectivity | SKiDL netlist + ERC |
| 3 Functionality | ngspice / LTspice + assertions |
| 4 Layout | pcbnew place/route, DRC, Gerber/STEP export |
| 5 Mechanical | build123d enclosure from PCB STEP + metadata |
| 6 Review | shaded / wireframe / hidden-line → feedback → refine |

### Review loop

1. Start or open a project; produce a STEP/STL artifact.
2. `design_review_cycle` (or ask the agent to review) → multi-view renders + critique + plan.
3. Inspect images in the web UI **Review** panel; reply with feedback.
4. Apply refinements; repeat until status is `approved`.

Use `skip_vlm=true` to render and wait for human feedback only.

## Architecture (short)

```text
cad-app (CLI / web)
    └── Ollama agent (tool calling)
            ├── projects/          structured workspaces
            ├── ecad/              SKiDL, SPICE, pcbnew, kicad-cli
            ├── mcad/              build123d enclosure + renders
            └── review/            session + critique + refine plan
```

Optional: `uv run cad-orchestrator` exposes the same capabilities over MCP stdio (see `.cursor/mcp.json`).

## Development

```bash
uv sync --extra dev --extra render
uv run pytest -q
```

Package layout lives under `cad_orchestrator/` (no `src/`). License: MIT (see repo `LICENSE`).
