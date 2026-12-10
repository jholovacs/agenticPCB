"""Local web UI for projects, agent chat, and design-review images."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from cad_orchestrator.app.agent import resolve_chat_model, run_agent_turn
from cad_orchestrator.app.memory import load_chat, save_chat
from cad_orchestrator.config import load_config
from cad_orchestrator.deps import diagnose_toolchain
from cad_orchestrator.projects.manager import (
    create_project,
    delete_project,
    get_active_project,
    list_projects,
    project_paths,
    projects_root,
    set_active_project,
)
from cad_orchestrator.review.session import load_session

app = FastAPI(title="cad-orchestrator", version="0.1.0")

# Active agent turns keyed by run_id for cooperative cancel.
_ACTIVE_RUNS: dict[str, threading.Event] = {}
_ACTIVE_RUNS_LOCK = threading.Lock()


class ChatRequest(BaseModel):
    message: str
    history: list[dict[str, Any]] = Field(default_factory=list)
    model: str | None = None


class CancelRequest(BaseModel):
    run_id: str


class CreateProjectRequest(BaseModel):
    name: str
    title: str | None = None
    description: str = ""
    design_intent: str = ""


def create_app() -> FastAPI:
    return app


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return INDEX_HTML


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    cfg = load_config()
    return {
        "ollama_host": cfg.ollama_host,
        "chat": resolve_chat_model(),
        "toolchain": diagnose_toolchain(),
        "projects_root": str(projects_root()),
        "projects": list_projects(),
    }


@app.get("/api/projects")
def api_projects(include_archived: bool = False) -> dict[str, Any]:
    return list_projects(include_archived=include_archived)


@app.post("/api/projects")
def api_create_project(body: CreateProjectRequest) -> dict[str, Any]:
    return create_project(
        body.name,
        title=body.title,
        description=body.description,
        design_intent=body.design_intent,
        set_active=True,
    )


@app.post("/api/projects/{slug}/activate")
def api_activate(slug: str) -> dict[str, Any]:
    return set_active_project(slug)


@app.delete("/api/projects/{slug}")
def api_delete_project(slug: str, confirm: bool = False) -> dict[str, Any]:
    """Permanently delete a project. Pass confirm=true after the UI modal."""
    result = delete_project(slug, confirm=confirm)
    if result.get("needs_confirmation"):
        raise HTTPException(status_code=400, detail=result)
    if not result.get("ok"):
        raise HTTPException(status_code=404 if "not found" in str(result.get("errors")).lower() else 400, detail=result)
    return result


@app.get("/api/projects/active")
def api_active() -> dict[str, Any]:
    return get_active_project()


@app.get("/api/projects/{slug}/paths")
def api_paths(slug: str) -> dict[str, Any]:
    return project_paths(slug)


@app.get("/api/review")
def api_review(workdir: str | None = None) -> dict[str, Any]:
    if workdir:
        session = load_session(workdir)
    else:
        active = get_active_project()
        if not active.get("ok"):
            return {"ok": False, "errors": active.get("errors") or ["no active project"]}
        review_dir = active["paths"]["review"]
        session = load_session(review_dir)
        workdir = review_dir
    if not session:
        return {"ok": False, "workdir": workdir, "errors": ["no design session yet"]}
    renders = session.get("latest_renders") or {}
    flat = renders.get("views_flat") or {}
    images = []
    for key, path in flat.items():
        p = Path(path)
        if p.exists() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
            images.append({"key": key, "path": str(p), "url": f"/api/file?path={p}"})
    svg = renders.get("svg_wireframe")
    if svg and Path(svg).exists():
        images.append({"key": "svg_wireframe", "path": svg, "url": f"/api/file?path={svg}"})
    return {
        "ok": True,
        "workdir": workdir,
        "session": {
            "iteration": session.get("iteration"),
            "status": session.get("status"),
            "design_intent": session.get("design_intent"),
            "latest_critique": session.get("latest_critique"),
            "pending_refinements": session.get("pending_refinements"),
        },
        "images": images,
    }


@app.get("/api/file")
def api_file(path: str) -> FileResponse:
    """Serve a file only if it lives under the projects root (path traversal safe)."""
    root = projects_root().resolve()
    target = Path(path).expanduser().resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Path outside projects root") from exc
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    media, _ = mimetypes.guess_type(str(target))
    return FileResponse(target, media_type=media or "application/octet-stream")


@app.get("/api/chat/history")
def api_chat_history(project: str | None = None) -> dict[str, Any]:
    """Load persisted chat for the active (or named) project."""
    # load_chat already attaches display_history (with jsonl fallback)
    return load_chat(project)


@app.delete("/api/chat/history")
def api_clear_chat_history(project: str | None = None) -> dict[str, Any]:
    """Clear compacted chat_history.json (transcript jsonl is kept)."""
    return save_chat([], summary="", compacted_at=None, project_name=project)


@app.post("/api/chat")
def api_chat(body: ChatRequest) -> JSONResponse:
    # Project disk history is authoritative; client history is fallback only.
    result = run_agent_turn(body.message, body.history, model=body.model, persist=True)
    return JSONResponse(result)


@app.post("/api/chat/cancel")
def api_chat_cancel(body: CancelRequest) -> dict[str, Any]:
    """Signal an in-flight agent turn to stop (cooperative cancel)."""
    with _ACTIVE_RUNS_LOCK:
        ev = _ACTIVE_RUNS.get(body.run_id)
    if not ev:
        return {"ok": False, "errors": [f"Unknown or finished run_id: {body.run_id}"]}
    ev.set()
    return {"ok": True, "run_id": body.run_id, "cancelled": True}


@app.post("/api/chat/stream")
async def api_chat_stream(body: ChatRequest, request: Request) -> StreamingResponse:
    """SSE stream of thinking / tool progress, then a final `done` event."""
    events: queue.Queue[dict[str, Any] | None] = queue.Queue()
    run_id = uuid.uuid4().hex
    cancel_event = threading.Event()
    with _ACTIVE_RUNS_LOCK:
        _ACTIVE_RUNS[run_id] = cancel_event

    def worker() -> None:
        def on_event(evt: dict[str, Any]) -> None:
            events.put(evt)

        try:
            events.put(
                {
                    "type": "started",
                    "run_id": run_id,
                    "status": "Connecting to Ollama and starting agent turn…",
                }
            )
            result = run_agent_turn(
                body.message,
                body.history,
                model=body.model,
                on_event=on_event,
                persist=True,
                cancel_check=cancel_event.is_set,
            )
            if result.get("cancelled"):
                events.put({"type": "cancelled", "ok": False, "cancelled": True, "run_id": run_id, **result})
            else:
                events.put({"type": "done", "run_id": run_id, **result})
        except Exception as exc:  # noqa: BLE001
            events.put(
                {
                    "type": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                    "ok": False,
                    "run_id": run_id,
                }
            )
        finally:
            with _ACTIVE_RUNS_LOCK:
                _ACTIVE_RUNS.pop(run_id, None)
            events.put(None)

    threading.Thread(target=worker, daemon=True).start()

    async def generate():
        try:
            while True:
                if await request.is_disconnected():
                    cancel_event.set()
                try:
                    item = await asyncio.to_thread(events.get, True, 0.5)
                except queue.Empty:
                    # Keepalive comment so proxies don't close idle SSE streams
                    yield f": ping {time.time()}\n\n"
                    continue
                if item is None:
                    break
                yield f"data: {json.dumps(item, default=str)}\n\n"
        finally:
            cancel_event.set()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>cad-orchestrator</title>
  <style>
    :root {
      --bg: #12141a;
      --panel: #1a1d26;
      --line: #2a3140;
      --text: #e8eaef;
      --muted: #9aa3b5;
      --accent: #3d9b7a;
      --mono: "IBM Plex Mono", "Cascadia Mono", ui-monospace, monospace;
      --sans: "IBM Plex Sans", "Segoe UI", system-ui, sans-serif;
      --header-h: 52px;
    }
    * { box-sizing: border-box; }
    html, body { height: 100%; margin: 0; overflow: hidden; }
    body {
      background: var(--bg); color: var(--text); font-family: var(--sans);
      display: flex; flex-direction: column;
      background-image:
        radial-gradient(ellipse 80% 50% at 10% -10%, #1e2a24 0%, transparent 55%),
        linear-gradient(180deg, #12141a 0%, #0e1015 100%);
    }
    header {
      flex: 0 0 var(--header-h); display: flex; align-items: center; gap: 1rem;
      padding: 0 1.25rem; border-bottom: 1px solid var(--line);
    }
    header h1 {
      margin: 0; font-size: 1.05rem; letter-spacing: 0.04em; font-weight: 600;
      font-family: var(--mono);
    }
    header .meta { color: var(--muted); font-size: 0.78rem; font-family: var(--mono);
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    main {
      flex: 1; min-height: 0; display: grid; grid-template-columns: 240px 1fr 300px;
      overflow: hidden;
    }
    @media (max-width: 1100px) {
      main { grid-template-columns: 1fr; grid-template-rows: 160px 1fr 180px; }
      aside, .review { border-right: none; border-bottom: 1px solid var(--line); }
    }
    aside, .review {
      background: var(--panel); border-right: 1px solid var(--line);
      padding: 0.85rem; overflow: auto; min-height: 0;
    }
    .review { border-right: none; border-left: 1px solid var(--line); }
    h2 { margin: 0 0 0.65rem; font-size: 0.72rem; text-transform: uppercase;
      letter-spacing: 0.12em; color: var(--muted); font-family: var(--mono); }
    .project-empty {
      color: var(--muted); font-size: 0.78rem; line-height: 1.35;
      padding: 0.35rem 0.2rem 0.6rem;
    }
    .project {
      display: flex; align-items: flex-start; gap: 0.35rem;
      padding: 0.45rem 0.4rem 0.45rem 0.55rem; margin-bottom: 0.3rem;
      border: 1px solid var(--line); border-radius: 6px; cursor: pointer; font-size: 0.88rem;
    }
    .project.active { border-color: var(--accent); background: #1c2823; }
    .project .body { flex: 1; min-width: 0; }
    .project small { display: block; color: var(--muted); font-size: 0.72rem; }
    .project .del {
      flex: 0 0 auto; background: transparent; color: var(--muted);
      border: 1px solid transparent; border-radius: 6px;
      padding: 0.15rem 0.4rem; font-size: 0.72rem; font-weight: 600; opacity: 0.55;
    }
    .project:hover .del { opacity: 1; border-color: var(--line); color: #e8a0a0; }
    .project .del:hover { border-color: #8a4040; background: #2a1818; color: #f0b4b4; }
    .modal-backdrop {
      display: none; position: fixed; inset: 0; z-index: 40;
      background: rgba(6, 8, 12, 0.72); align-items: center; justify-content: center;
      padding: 1rem;
    }
    .modal-backdrop.open { display: flex; }
    .modal {
      width: min(420px, 100%); background: var(--panel); border: 1px solid var(--line);
      border-radius: 10px; padding: 1.15rem 1.25rem; box-shadow: 0 18px 48px rgba(0,0,0,0.45);
    }
    .modal h3 { margin: 0 0 0.55rem; font-size: 1rem; font-family: var(--mono); }
    .modal p { margin: 0 0 1rem; color: var(--muted); font-size: 0.92rem; line-height: 1.45; }
    .modal p strong { color: var(--text); font-weight: 600; }
    .modal .warn { color: #e0a0a0; font-size: 0.82rem; margin-top: -0.55rem; margin-bottom: 1rem; }
    .modal .actions { display: flex; gap: 0.5rem; justify-content: flex-end; }
    button.danger { background: #a34444; color: #fff8f8; }
    button.danger:hover { background: #b85050; }
    .chat {
      display: flex; flex-direction: column; min-height: 0; min-width: 0; overflow: hidden;
    }
    .log {
      flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden;
      padding: 0.85rem 1.1rem; display: flex; flex-direction: column; gap: 0.55rem;
      scroll-behavior: smooth;
    }
    .bubble {
      max-width: 92%; padding: 0.65rem 0.8rem; border-radius: 8px; white-space: pre-wrap;
      line-height: 1.4; font-size: 0.92rem; border: 1px solid var(--line); flex: 0 0 auto;
    }
    .bubble.user { align-self: flex-end; background: #222833; }
    .bubble.agent { align-self: flex-start; background: #171b22; border-color: #314038; }
    .bubble.sys {
      align-self: center; color: var(--muted); font-size: 0.75rem;
      border-style: dashed; padding: 0.35rem 0.6rem; max-width: 85%;
    }
    .bubble.thinking {
      align-self: stretch; max-width: 100%; background: #141820; border-color: #3d5a4c;
      color: #b7c9bf; font-family: var(--mono); font-size: 0.78rem; padding: 0.45rem 0.65rem;
    }
    .bubble.thinking .pulse {
      display: inline-block; width: 0.45rem; height: 0.45rem; margin-right: 0.4rem;
      border-radius: 50%; background: var(--accent);
      animation: pulse 1.1s ease-in-out infinite; vertical-align: middle;
    }
    @keyframes pulse {
      0%, 100% { opacity: 0.35; transform: scale(0.85); }
      50% { opacity: 1; transform: scale(1.1); }
    }
    .trace {
      align-self: stretch; max-width: 100%; flex: 0 0 auto;
      border: 1px solid var(--line); border-radius: 8px; background: #141820;
      font-family: var(--mono); font-size: 0.72rem; color: var(--muted);
    }
    .trace > summary {
      list-style: none; cursor: pointer; user-select: none;
      display: flex; align-items: center; gap: 0.5rem;
      padding: 0.4rem 0.65rem; border-bottom: 1px solid transparent;
    }
    .trace[open] > summary { border-bottom-color: var(--line); }
    .trace > summary::-webkit-details-marker { display: none; }
    .trace > summary::before { content: "▸"; color: var(--accent); width: 0.8rem; }
    .trace[open] > summary::before { content: "▾"; }
    .trace .trace-meta { margin-left: auto; opacity: 0.75; }
    .trace-lines {
      max-height: 9.5rem; overflow-y: auto; padding: 0.25rem 0.55rem 0.45rem;
    }
    .trace-line {
      padding: 0.12rem 0.2rem; line-height: 1.35; white-space: nowrap;
      overflow: hidden; text-overflow: ellipsis;
    }
    .trace-line.tool { color: #9fd0b8; }
    .trace-line.warn { color: #e0c08a; }
    .trace-line.err { color: #e0a0a0; }
    .activity {
      flex: 0 0 auto; padding: 0.3rem 1.1rem; border-top: 1px solid var(--line);
      font-family: var(--mono); font-size: 0.72rem; color: var(--muted);
      min-height: 1.4rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }
    .activity.busy { color: #9fd0b8; }
    .composer {
      flex: 0 0 auto; display: flex; gap: 0.45rem; align-items: flex-end;
      padding: 0.7rem 1.1rem 0.9rem; border-top: 1px solid var(--line);
    }
    textarea {
      flex: 1; resize: none; min-height: 52px; max-height: 120px;
      background: #0f1218; color: var(--text); border: 1px solid var(--line);
      border-radius: 8px; padding: 0.55rem 0.7rem; font: inherit;
    }
    .composer .actions { display: flex; flex-direction: column; gap: 0.35rem; }
    button {
      background: var(--accent); color: #04110c; border: none; border-radius: 8px;
      padding: 0.55rem 0.9rem; font-weight: 600; cursor: pointer; font-family: var(--mono);
      font-size: 0.85rem;
    }
    button.secondary { background: transparent; color: var(--text); border: 1px solid var(--line); }
    button.danger-outline {
      background: transparent; color: #e0a0a0; border: 1px solid #6a3a3a; display: none;
    }
    button.danger-outline:hover { background: #2a1818; }
    button.danger-outline.show { display: inline-block; }
    button:disabled { opacity: 0.5; cursor: wait; }
    .thumbs { display: grid; gap: 0.45rem; }
    .thumbs figure {
      margin: 0; border: 1px solid var(--line); border-radius: 6px; overflow: hidden; background: #0b0d11;
    }
    .thumbs img, .thumbs object { width: 100%; display: block; background: #fff; }
    .thumbs figcaption {
      padding: 0.3rem 0.45rem; font-size: 0.7rem; color: var(--muted); font-family: var(--mono);
    }
    .row { display: flex; gap: 0.35rem; margin-bottom: 0.65rem; flex-wrap: wrap; }
    input[type=text] {
      flex: 1; min-width: 100px; background: #0f1218; color: var(--text);
      border: 1px solid var(--line); border-radius: 6px; padding: 0.4rem 0.5rem; font: inherit;
    }
    .critique { font-size: 0.82rem; color: var(--muted); margin-bottom: 0.65rem; white-space: pre-wrap; }
  </style>
</head>
<body>
  <header>
    <h1>cad-orchestrator</h1>
    <div class="meta" id="statusMeta">connecting…</div>
  </header>
  <main>
    <aside>
      <h2>Projects</h2>
      <div class="row">
        <input id="newName" type="text" placeholder="new project name" />
        <button class="secondary" id="btnCreate" type="button">Create</button>
      </div>
      <div id="projectList"></div>
    </aside>
    <section class="chat">
      <div class="log" id="log"></div>
      <div class="activity" id="activity"></div>
      <div class="composer">
        <textarea id="input" placeholder="Ask the local agent to create a project, run SPICE, build an enclosure, review renders…"></textarea>
        <div class="actions">
          <button id="btnSend" type="button">Send</button>
          <button class="danger-outline" id="btnCancel" type="button">Cancel</button>
        </div>
      </div>
    </section>
    <aside class="review">
      <h2>Review</h2>
      <div class="critique" id="critique">No review session yet.</div>
      <div class="thumbs" id="thumbs"></div>
      <button class="secondary" id="btnRefreshReview" type="button" style="margin-top:0.65rem;width:100%">Refresh images</button>
    </aside>
  </main>
  <div class="modal-backdrop" id="deleteModal" role="dialog" aria-modal="true" aria-labelledby="deleteTitle">
    <div class="modal">
      <h3 id="deleteTitle">Delete project?</h3>
      <p>Permanently delete <strong id="deleteSlug"></strong> and all of its files (ECAD, MCAD, chat, review).</p>
      <p class="warn">This cannot be undone.</p>
      <div class="actions">
        <button class="secondary" type="button" id="btnDeleteCancel">Cancel</button>
        <button class="danger" type="button" id="btnDeleteConfirm">Delete</button>
      </div>
    </div>
  </div>
  <script>
    let history = [];
    let pendingDeleteSlug = null;
    let activeRunId = null;
    let abortController = null;
    let stickToBottom = true;
    const logEl = document.getElementById('log');
    const metaEl = document.getElementById('statusMeta');
    const activityEl = document.getElementById('activity');
    const deleteModal = document.getElementById('deleteModal');
    const btnSend = document.getElementById('btnSend');
    const btnCancel = document.getElementById('btnCancel');

    logEl.addEventListener('scroll', () => {
      const gap = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight;
      stickToBottom = gap < 48;
    });

    function scrollLogToEnd(force) {
      if (force || stickToBottom) logEl.scrollTop = logEl.scrollHeight;
    }

    function addBubble(role, text) {
      const div = document.createElement('div');
      div.className = 'bubble ' + role;
      div.textContent = text;
      logEl.appendChild(div);
      scrollLogToEnd(true);
      return div;
    }

    function setActivity(text, busy) {
      activityEl.textContent = text || '';
      activityEl.classList.toggle('busy', !!busy);
    }

    function setBusy(busy) {
      btnSend.disabled = busy;
      btnCancel.classList.toggle('show', !!busy);
      if (!busy) {
        activeRunId = null;
        abortController = null;
      }
    }

    function clearLogKeepSys(msg) {
      logEl.innerHTML = '';
      if (msg) addBubble('sys', msg);
    }

    function createTracePanel() {
      const details = document.createElement('details');
      details.className = 'trace';
      details.open = true;
      const summary = document.createElement('summary');
      summary.innerHTML = '<span class="trace-title">Activity</span><span class="trace-meta">0</span>';
      const lines = document.createElement('div');
      lines.className = 'trace-lines';
      details.appendChild(summary);
      details.appendChild(lines);
      logEl.appendChild(details);
      scrollLogToEnd(true);
      let count = 0;
      return {
        el: details,
        add(text, kind) {
          count += 1;
          const line = document.createElement('div');
          line.className = 'trace-line' + (kind ? ' ' + kind : '');
          const t = new Date().toLocaleTimeString();
          line.textContent = t + '  ' + text;
          line.title = text;
          lines.appendChild(line);
          summary.querySelector('.trace-meta').textContent = count + (count === 1 ? ' event' : ' events');
          lines.scrollTop = lines.scrollHeight;
          scrollLogToEnd(false);
        },
        setTitle(title) {
          summary.querySelector('.trace-title').textContent = title;
        },
        collapse() { details.open = false; },
      };
    }

    async function loadProjectChat(slug) {
      stickToBottom = true;
      const qs = slug ? ('?project=' + encodeURIComponent(slug)) : '';
      const r = await fetch('/api/chat/history' + qs);
      const data = await r.json();
      history = data.messages || [];
      const display = data.display_history || [];
      const label = data.project || slug || 'project';
      clearLogKeepSys(
        data.ok === false
          ? 'No active project — chat will persist once a project is active.'
          : (display.length
              ? 'Loaded chat for ' + label + ' (' + display.length + ' messages).'
              : 'Active project: ' + label + ' — no saved chat yet.')
      );
      display.forEach(m => {
        addBubble(m.role === 'user' ? 'user' : 'agent', m.content || '');
      });
      if (data.summary) {
        addBubble('sys', 'Compacted memory: ' + String(data.summary).slice(0, 280) + (data.summary.length > 280 ? '…' : ''));
      }
      scrollLogToEnd(true);
    }

    async function refreshStatus() {
      const r = await fetch('/api/status');
      const data = await r.json();
      const chat = data.chat || {};
      metaEl.textContent = `${data.ollama_host} · model ${chat.model || '—'} · root ${data.projects_root}`;
      renderProjects(data.projects || {});
    }

    function openDeleteModal(slug) {
      pendingDeleteSlug = slug;
      document.getElementById('deleteSlug').textContent = slug;
      deleteModal.classList.add('open');
      document.getElementById('btnDeleteConfirm').focus();
    }

    function closeDeleteModal() {
      pendingDeleteSlug = null;
      deleteModal.classList.remove('open');
    }

    async function confirmDelete() {
      const slug = pendingDeleteSlug;
      if (!slug) return;
      const btn = document.getElementById('btnDeleteConfirm');
      btn.disabled = true;
      try {
        const r = await fetch('/api/projects/' + encodeURIComponent(slug) + '?confirm=true', { method: 'DELETE' });
        const data = await r.json().catch(() => ({}));
        closeDeleteModal();
        if (!r.ok || data.ok === false) {
          const detail = data.detail || data;
          const err = (detail.errors || [detail.message || ('HTTP ' + r.status)]).join('; ');
          addBubble('sys', 'Delete failed: ' + err);
          return;
        }
        addBubble('sys', 'Deleted project ' + slug);
        history = [];
        await refreshStatus();
        await loadProjectChat();
        await refreshReview();
      } catch (e) {
        addBubble('sys', 'Delete failed: ' + e);
      } finally {
        btn.disabled = false;
      }
    }

    function renderProjects(payload) {
      const box = document.getElementById('projectList');
      box.innerHTML = '';
      const items = payload.projects || [];
      if (!items.length) {
        const empty = document.createElement('div');
        empty.className = 'project-empty';
        empty.textContent = 'No projects yet — create one here or ask the agent.';
        box.appendChild(empty);
        return;
      }
      items.forEach(p => {
        const el = document.createElement('div');
        el.className = 'project' + (p.active ? ' active' : '');
        const body = document.createElement('div');
        body.className = 'body';
        body.innerHTML = `<strong>${p.title || p.slug}</strong><small>${p.slug}</small>`;
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'del';
        del.title = 'Delete project';
        del.setAttribute('aria-label', 'Delete ' + p.slug);
        del.textContent = '✕';
        del.onclick = (ev) => { ev.stopPropagation(); openDeleteModal(p.slug); };
        el.onclick = async () => {
          const act = await fetch('/api/projects/' + encodeURIComponent(p.slug) + '/activate', { method: 'POST' });
          const actData = await act.json().catch(() => ({}));
          if (!act.ok || actData.ok === false) {
            addBubble('sys', 'Could not activate ' + p.slug);
            return;
          }
          await refreshStatus();
          // Load this project's chat explicitly (don't rely only on "active").
          await loadProjectChat(p.slug);
          await refreshReview();
        };
        el.appendChild(body);
        el.appendChild(del);
        box.appendChild(el);
      });
    }

    async function refreshReview() {
      const r = await fetch('/api/review');
      const data = await r.json();
      const critique = document.getElementById('critique');
      const thumbs = document.getElementById('thumbs');
      thumbs.innerHTML = '';
      if (!data.ok) {
        critique.textContent = (data.errors || ['No review yet']).join('\n');
        return;
      }
      const s = data.session || {};
      critique.textContent = `iter ${s.iteration} · ${s.status}\n` +
        ((s.latest_critique && s.latest_critique.summary) || s.design_intent || '');
      (data.images || []).forEach(img => {
        const fig = document.createElement('figure');
        const cap = document.createElement('figcaption');
        cap.textContent = img.key;
        if (img.path.endsWith('.svg')) {
          const obj = document.createElement('object');
          obj.type = 'image/svg+xml';
          obj.data = img.url;
          fig.appendChild(obj);
        } else {
          const image = document.createElement('img');
          image.src = img.url;
          image.alt = img.key;
          fig.appendChild(image);
        }
        fig.appendChild(cap);
        thumbs.appendChild(fig);
      });
    }

    async function cancelRun() {
      if (!activeRunId && !abortController) return;
      btnCancel.disabled = true;
      setActivity('Cancelling…', true);
      try {
        if (activeRunId) {
          await fetch('/api/chat/cancel', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ run_id: activeRunId }),
          });
        }
      } catch (_) { /* ignore */ }
      if (abortController) {
        try { abortController.abort(); } catch (_) { /* ignore */ }
      }
    }

    async function send() {
      const input = document.getElementById('input');
      const message = input.value.trim();
      if (!message || btnSend.disabled) return;
      addBubble('user', message);
      input.value = '';
      setBusy(true);
      stickToBottom = true;

      const thinking = document.createElement('div');
      thinking.className = 'bubble thinking';
      thinking.innerHTML = '<span class="pulse"></span><span class="label">Thinking… waiting on Ollama</span>';
      logEl.appendChild(thinking);
      scrollLogToEnd(true);
      const label = thinking.querySelector('.label');
      const started = Date.now();
      const tick = setInterval(() => {
        const s = Math.round((Date.now() - started) / 1000);
        const detail = label.dataset.detail;
        label.textContent = detail ? `${detail} · ${s}s` : `Thinking… ${s}s`;
      }, 1000);

      const trace = createTracePanel();
      trace.setTitle('Activity');
      setActivity('Starting agent turn…', true);
      abortController = new AbortController();
      let finalData = null;
      let cancelled = false;

      try {
        const r = await fetch('/api/chat/stream', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message, history }),
          signal: abortController.signal,
        });
        if (!r.ok || !r.body) throw new Error('stream failed HTTP ' + r.status);
        const reader = r.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';

        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const chunks = buffer.split('\n\n');
          buffer = chunks.pop() || '';
          for (const chunk of chunks) {
            const lines = chunk.split('\n');
            for (const line of lines) {
              const trimmed = line.trim();
              if (!trimmed.startsWith('data:')) continue;
              const raw = trimmed.slice(5).trim();
              if (!raw) continue;
              let evt;
              try { evt = JSON.parse(raw); } catch (_) { continue; }
              if (evt.run_id) activeRunId = evt.run_id;
              if (evt.status) {
                label.dataset.detail = evt.status;
                label.textContent = evt.status;
                setActivity(evt.status, true);
              }
              if (evt.type === 'started') {
                trace.add(evt.status || 'started');
              } else if (evt.type === 'tool_call') {
                trace.add(evt.status || ('→ ' + (evt.name || 'tool') + (evt.detail ? (' · ' + evt.detail) : '')), 'tool');
              } else if (evt.type === 'tool_result') {
                const ok = (evt.result || {}).ok;
                trace.add(
                  evt.status || ('← ' + (evt.name || 'tool') + ' ok=' + ok + (evt.detail ? (' · ' + evt.detail) : '')),
                  ok === false ? 'err' : 'tool'
                );
              } else if (evt.type === 'nudge') {
                trace.add('↻ ' + (evt.status || 'force tools'), 'warn');
              } else if (evt.type === 'tool_recover') {
                trace.add('↻ ' + (evt.status || 'recovered text tool call'), 'warn');
              } else if (evt.type === 'compaction') {
                trace.add('▣ ' + (evt.status || 'compacted'));
              } else if (evt.type === 'checkpoint') {
                trace.add('↻ ' + (evt.status || 'still working'));
                if (evt.status) {
                  label.dataset.detail = evt.status;
                  label.textContent = evt.status;
                  setActivity(evt.status, true);
                }
              } else if (evt.type === 'preprocess') {
                trace.add('Σ ' + (evt.status || 'pre-parsed quantities'));
              } else if (evt.type === 'timeout') {
                trace.add('⏱ ' + (evt.status || 'timeout — retrying'), 'warn');
              } else if (evt.type === 'persist') {
                trace.add('💾 ' + (evt.status || 'chat saved'));
              } else if (evt.type === 'projects_changed') {
                trace.add('📁 ' + (evt.status || 'projects updated'));
                // Refresh sidebar as soon as the agent creates/activates a project.
                refreshStatus().catch(() => {});
              } else if (evt.type === 'cancelled') {
                cancelled = true;
                finalData = evt;
                trace.add('✕ cancelled', 'err');
              } else if (evt.type === 'done' || evt.type === 'error') {
                finalData = evt;
              }
            }
          }
        }

        clearInterval(tick);
        thinking.remove();
        trace.collapse();
        if (cancelled || (finalData && finalData.cancelled)) {
          addBubble('sys', 'Cancelled.');
        } else if (!finalData) {
          addBubble('sys', 'Stream ended without a final reply.');
        } else if (!finalData.ok) {
          const err = finalData.error || 'chat failed';
          addBubble('sys', 'Error: ' + err);
          if (finalData.timeout) trace.add('⏱ timed out', 'err');
        } else {
          history = finalData.history || history;
          addBubble('agent', finalData.reply || '(no reply)');
          const n = (finalData.tool_trace || []).length;
          const bits = [];
          if (n) bits.push(n + ' tools');
          if (finalData.persisted) bits.push('saved');
          const ctx = finalData.context || {};
          if (ctx.context_window) {
            const pct = Math.round(100 * (ctx.estimated_tokens || 0) / ctx.context_window);
            bits.push('ctx ' + pct + '%');
          }
          if (bits.length) addBubble('sys', bits.join(' · '));
          await refreshReview();
        }
      } catch (e) {
        clearInterval(tick);
        thinking.remove();
        if (e && e.name === 'AbortError') {
          trace.add('✕ aborted', 'err');
          trace.collapse();
          addBubble('sys', 'Cancelled.');
        } else {
          trace.add(String(e), 'err');
          trace.collapse();
          addBubble('sys', String(e));
        }
      } finally {
        clearInterval(tick);
        setActivity('', false);
        setBusy(false);
        btnCancel.disabled = false;
        // Always refresh projects (create may have happened before cancel/error).
        try { await refreshStatus(); } catch (_) {}
        input.focus();
      }
    }

    document.getElementById('btnSend').onclick = send;
    document.getElementById('btnCancel').onclick = cancelRun;
    document.getElementById('input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
    });
    document.getElementById('btnCreate').onclick = async () => {
      const name = document.getElementById('newName').value.trim();
      if (!name) return;
      const r = await fetch('/api/projects', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, design_intent: name }),
      });
      const data = await r.json();
      document.getElementById('newName').value = '';
      addBubble('sys', data.ok ? 'Created ' + data.slug : (data.errors || []).join('; '));
      await refreshStatus();
      await loadProjectChat();
    };
    document.getElementById('btnRefreshReview').onclick = refreshReview;
    document.getElementById('btnDeleteCancel').onclick = closeDeleteModal;
    document.getElementById('btnDeleteConfirm').onclick = confirmDelete;
    deleteModal.addEventListener('click', (e) => {
      if (e.target === deleteModal) closeDeleteModal();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && deleteModal.classList.contains('open')) closeDeleteModal();
    });

    refreshStatus().then(() => loadProjectChat()).then(refreshReview);
  </script>
</body>
</html>
"""


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    import uvicorn

    print(f"cad-app UI  http://{host}:{port}")
    print(f"projects    {projects_root()}")
    print(f"ollama      {load_config().ollama_host}")
    uvicorn.run(app, host=host, port=port, log_level="info")
