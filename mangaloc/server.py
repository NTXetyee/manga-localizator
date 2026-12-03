"""FastAPI app: REST API for the UI + the MCP endpoint at /mcp."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import jobs, pipeline, storage
from .mcp_server import mcp
from .models import Character, GlossaryEntry, Settings

STATIC = Path(__file__).parent / "static"

mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp")


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    # The MCP sub-app's session manager needs its lifespan to run.
    async with mcp_app.router.lifespan_context(mcp_app):
        yield


app = FastAPI(title="Manga Localizator", lifespan=lifespan)


def _404(fn, *a):
    try:
        return fn(*a)
    except (FileNotFoundError, IndexError, KeyError, ValueError) as e:
        raise HTTPException(404, str(e)) from e


# ---------------------------------------------------------------- settings


@app.get("/api/settings")
def get_settings():
    s = storage.load_settings()
    d = s.model_dump()
    d["api_key"] = ("•" * 8 + s.api_key[-4:]) if s.api_key else ""
    d["api_key_set"] = bool(s.api_key)
    d["env_key_set"] = bool(os.environ.get("ANTHROPIC_API_KEY"))
    return d


@app.put("/api/settings")
def put_settings(body: dict):
    cur = storage.load_settings()
    data = cur.model_dump()
    for k, v in body.items():
        if k == "api_key" and isinstance(v, str) and v.startswith("•"):
            continue  # masked value echoed back - keep the stored key
        if k in data:
            data[k] = v
    s = Settings.model_validate(data)
    storage.save_settings(s)
    return get_settings()


@app.post("/api/settings/check")
def check_settings():
    s = storage.load_settings()
    if s.engine == "api":
        from .engine_api import check

        return {"message": check(s)}
    if s.engine == "claude_code":
        import shutil
        import subprocess

        exe = shutil.which(s.claude_cli)
        if not exe:
            return {"message": f"`{s.claude_cli}` not found on PATH. Install Claude Code and run `claude` once to log in."}
        try:
            v = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
        except Exception as e:  # noqa: BLE001
            return {"message": f"Found {exe} but it failed to run: {e}"}
        return {"message": f"OK - {v}. Make sure you're logged in (run `claude` once in a terminal)."}
    return {"message": f"Connect your session to {jobs.MCP_URL} (see the Connect panel)."}


@app.get("/api/connect")
def connect_info():
    url = jobs.MCP_URL
    return {
        "mcp_url": url,
        "claude_code": f"claude mcp add --transport http mangaloc {url}",
        "stdio": "python -m mangaloc mcp",
        "prompt": "Use the mangaloc tools: call list_work, then localize the chapter that is waiting_for_session.",
    }


# ---------------------------------------------------------------- projects


class ProjectIn(BaseModel):
    name: str
    description: str = ""


class ProjectPatch(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    style_notes: Optional[str] = None
    background: Optional[str] = None
    glossary: Optional[list[GlossaryEntry]] = None
    characters: Optional[list[Character]] = None


def _project_view(pid: str):
    p = storage.load_project(pid)
    chapters = []
    for ch in storage.ordered_chapters(pid):
        job = jobs.get(pid, ch.id)
        chapters.append(
            {
                "id": ch.id,
                "title": ch.title,
                "number": ch.number,
                "status": ch.status,
                "pages": len(ch.pages),
                "running": bool(job),
                "error": ch.error,
                "has_summary": bool(ch.summary),
            }
        )
    d = p.model_dump()
    d["chapters"] = chapters
    d["series_running"] = bool(jobs.get(pid, jobs.SERIES))
    return d


@app.get("/api/projects")
def projects():
    return [_project_view(p.id) for p in storage.list_projects()]


@app.post("/api/projects")
def new_project(body: ProjectIn):
    if not body.name.strip():
        raise HTTPException(400, "name required")
    return _project_view(storage.create_project(body.name.strip(), body.description).id)


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return _404(_project_view, pid)


@app.patch("/api/projects/{pid}")
def patch_project(pid: str, body: ProjectPatch):
    p = _404(storage.load_project, pid)
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(p, k, getattr(body, k))
    storage.save_project(p)
    return _project_view(pid)


@app.post("/api/projects/{pid}/research")
def research_project(pid: str):
    _404(storage.load_project, pid)
    try:
        pipeline.research(pid)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    return _project_view(pid)


@app.post("/api/projects/{pid}/run")
def run_series(pid: str):
    _404(storage.load_project, pid)
    try:
        job = jobs.start_series(pid)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    return {"engine": job.engine}


@app.post("/api/projects/{pid}/cancel")
def cancel_series(pid: str):
    ok = jobs.cancel(pid, jobs.SERIES)
    for ch in storage.ordered_chapters(pid):
        if ch.status == "waiting_for_session":
            pipeline.set_status(pid, ch.id, "new")
            ok = True
    return {"cancelled": ok}


@app.delete("/api/projects/{pid}")
def del_project(pid: str):
    storage.delete_project(pid)
    return {"ok": True}


# ---------------------------------------------------------------- chapters


@app.post("/api/projects/{pid}/chapters")
async def new_chapter(pid: str, files: list[UploadFile] = File(...), title: str = Form(""), number: str = Form("")):
    _404(storage.load_project, pid)
    blobs = [(f.filename or "page.png", await f.read()) for f in files]
    num = float(number) if number.strip() else None
    try:
        ch = storage.create_chapter(pid, title.strip(), blobs, num)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return ch


@app.get("/api/projects/{pid}/chapters/{cid}")
def get_chapter(pid: str, cid: str):
    ch = _404(storage.load_chapter, pid, cid)
    d = ch.model_dump()
    d["running"] = bool(jobs.get(pid, cid))
    return d


@app.delete("/api/projects/{pid}/chapters/{cid}")
def del_chapter(pid: str, cid: str):
    jobs.cancel(pid, cid)
    storage.delete_chapter(pid, cid)
    return {"ok": True}


@app.patch("/api/projects/{pid}/chapters/{cid}")
def patch_chapter(pid: str, cid: str, body: dict):
    with pipeline.chapter_lock(pid, cid):
        ch = _404(storage.load_chapter, pid, cid)
        for k in ("title", "summary", "number"):
            if k in body:
                setattr(ch, k, body[k])
        storage.save_chapter(pid, ch)
    return get_chapter(pid, cid)


@app.get("/api/projects/{pid}/chapters/{cid}/pages/{index}/{kind}.png")
def page_image(pid: str, cid: str, index: int, kind: str):
    ch = _404(storage.load_chapter, pid, cid)
    page = _404(lambda: ch.pages[index])
    fn = {"source": storage.source_path, "clean": storage.clean_path, "out": storage.out_path}.get(kind)
    if not fn:
        raise HTTPException(404, "kind")
    path = fn(pid, cid, page)
    if not path.exists():
        raise HTTPException(404, "not rendered")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


class RunIn(BaseModel):
    stages: list[str] = ["read", "translate", "render"]


@app.post("/api/projects/{pid}/chapters/{cid}/run")
def run(pid: str, cid: str, body: RunIn):
    _404(storage.load_chapter, pid, cid)
    stages = [s for s in body.stages if s in ("read", "translate", "render")]
    if not stages:
        raise HTTPException(400, "no stages")
    try:
        job = jobs.start(pid, cid, stages)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    return {"engine": job.engine, "stages": stages}


@app.post("/api/projects/{pid}/chapters/{cid}/cancel")
def cancel(pid: str, cid: str):
    ok = jobs.cancel(pid, cid)
    ch = storage.load_chapter(pid, cid)
    if not ok and ch.status == "waiting_for_session":
        pipeline.set_status(pid, cid, "new")
        ok = True
    return {"cancelled": ok}


class RenderIn(BaseModel):
    pages: Optional[list[int]] = None


@app.post("/api/projects/{pid}/chapters/{cid}/render")
def render(pid: str, cid: str, body: RenderIn):
    if jobs.get(pid, cid):
        raise HTTPException(409, "a job is running for this chapter")
    res = pipeline.render(pid, cid, pages=body.pages)
    return {"overflow": {str(k): v for k, v in res.items()}}


@app.get("/api/projects/{pid}/chapters/{cid}/log")
def get_log(pid: str, cid: str):
    return {"lines": storage.read_log(pid, cid)}


@app.get("/api/projects/{pid}/chapters/{cid}/export.cbz")
def export(pid: str, cid: str):
    data = storage.export_cbz(pid, cid)
    return Response(data, media_type="application/vnd.comicbook+zip", headers={"Content-Disposition": f'attachment; filename="{pid}-{cid}.cbz"'})


# ---------------------------------------------------------------- blocks


@app.patch("/api/projects/{pid}/chapters/{cid}/blocks/{bid}")
def patch_block(pid: str, cid: str, bid: str, body: dict):
    try:
        return pipeline.update_block(pid, cid, bid, **body)
    except KeyError as e:
        raise HTTPException(404, f"block {bid}") from e


class NewBlock(BaseModel):
    page_index: int
    box: list[int]
    kind: str = "speech"


@app.post("/api/projects/{pid}/chapters/{cid}/blocks")
def post_block(pid: str, cid: str, body: NewBlock):
    return pipeline.add_block(pid, cid, body.page_index, body.box, body.kind)


@app.delete("/api/projects/{pid}/chapters/{cid}/blocks/{bid}")
def remove_block(pid: str, cid: str, bid: str):
    pipeline.delete_block(pid, cid, bid)
    return {"ok": True}


# ---------------------------------------------------------------- UI + MCP


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.mount("/", mcp_app)  # serves /mcp
