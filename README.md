# agenticPCB

Local, agentic CAD/ECAD tooling for PCB + enclosure workflows.

The runnable app lives in **[`local-cad-orchestrator/`](local-cad-orchestrator/)**:

```bash
cd local-cad-orchestrator
make setup             # .env + Python deps
# edit .env → OLLAMA_HOST
make tools             # KiCad / LTspice / etc. (best-effort)
make models            # pull LLM models onto OLLAMA_HOST (asks first)
make run               # http://127.0.0.1:8765
```

See [local-cad-orchestrator/README.md](local-cad-orchestrator/README.md) for full docs (`make help` for all targets).
