"""Background jobs: one worker per chapter.

engine = api          -> pipeline.run_api in a thread
engine = claude_code  -> spawn `claude -p` (your Claude subscription login),
                         pointed at this app's MCP server; it does the work
                         through the same tools a manual session would use
engine = session      -> mark the chapter as waiting; you drive it from your
                         own Claude Code / Claude Desktop session over MCP
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import traceback
from dataclasses import dataclass, field

from . import pipeline, storage


@dataclass
class Job:
    pid: str
    cid: str
    engine: str
    stages: list[str]
    cancel: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    proc: subprocess.Popen | None = None

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())


_jobs: dict[tuple[str, str], Job] = {}
_guard = threading.Lock()
MCP_URL = os.environ.get("MANGALOC_MCP_URL", "http://127.0.0.1:8765/mcp")


def get(pid: str, cid: str) -> Job | None:
    j = _jobs.get((pid, cid))
    return j if j and j.running else None


def start(pid: str, cid: str, stages: list[str]) -> Job:
    settings = storage.load_settings()
    with _guard:
        if get(pid, cid):
            raise RuntimeError("a job is already running for this chapter")
        job = Job(pid, cid, settings.engine, stages)
        if settings.engine == "session":
            pipeline.set_status(pid, cid, "waiting_for_session")
            storage.log(pid, cid, "queued for a connected Claude session (MCP)")
            return job
        target = _run_api if settings.engine == "api" else _run_claude_code
        job.thread = threading.Thread(target=target, args=(job,), daemon=True)
        _jobs[(pid, cid)] = job
        job.thread.start()
        return job


SERIES = "__series__"


def start_series(pid: str) -> Job:
    """Localize every unfinished chapter one after another, in chapter order,
    so each chapter is translated with the summaries of all earlier ones."""
    settings = storage.load_settings()
    with _guard:
        if get(pid, SERIES):
            raise RuntimeError("the series is already being processed")
        pending = [c for c in storage.ordered_chapters(pid) if c.status != "done"]
        if not pending:
            raise RuntimeError("every chapter is already done")
        if any(get(pid, c.id) for c in pending):
            raise RuntimeError("a chapter job is already running; wait for it or cancel it")
        job = Job(pid, SERIES, settings.engine, ["read", "translate", "render"])
        if settings.engine == "session":
            for c in pending:
                pipeline.set_status(pid, c.id, "waiting_for_session")
                storage.log(pid, c.id, "queued for a connected Claude session (series run)")
            return job
        job.thread = threading.Thread(target=_run_series, args=(job, [c.id for c in pending]), daemon=True)
        _jobs[(pid, SERIES)] = job
        job.thread.start()
        return job


def _run_series(job: Job, cids: list[str]) -> None:
    for cid in cids:
        if job.cancel.is_set():
            break
        sub = Job(job.pid, cid, job.engine, job.stages, cancel=job.cancel)
        sub.thread = threading.current_thread()
        _jobs[(job.pid, cid)] = sub
        storage.log(job.pid, cid, "series run: starting this chapter")
        (_run_api if job.engine == "api" else _run_claude_code)(sub)
        job.proc = None
        if storage.load_chapter(job.pid, cid).status == "error":
            storage.log(job.pid, cid, "series run stopped here because of the error above")
            break


def cancel(pid: str, cid: str) -> bool:
    job = get(pid, cid)
    if not job:
        return False
    job.cancel.set()
    if job.proc and job.proc.poll() is None:
        job.proc.terminate()
    return True


def _fail(job: Job, e: BaseException) -> None:
    msg = str(e) or e.__class__.__name__
    storage.log(job.pid, job.cid, f"ERROR: {msg}")
    pipeline.set_status(job.pid, job.cid, "error", msg)


def _run_api(job: Job) -> None:
    try:
        pipeline.run_api(job.pid, job.cid, job.stages, job.cancel)
    except pipeline.Cancelled:
        storage.log(job.pid, job.cid, "cancelled")
        pipeline.set_status(job.pid, job.cid, "new")
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        _fail(job, e)


# ---------------------------------------------------------------- claude code


def claude_code_prompt(pid: str, cid: str, stages: list[str]) -> str:
    steps = []
    if "read" in stages:
        steps.append("read every page (view_page + submit_page_text)")
    if "translate" in stages:
        steps.append("translate the whole chapter (get_script + submit_translation)")
    if "render" in stages:
        steps.append("render, fix overflowing lines, check rendered pages and fix problems")
    return (
        f"Localize chapter_id={cid!r} of project_id={pid!r} using the mangaloc tools. "
        "The brief's STORY SO FAR section holds the summaries of earlier chapters; keep names, voices and running jokes consistent with them. "
        "Start with get_brief. If it has no SERIES BACKGROUND section, first research the series with "
        "WebSearch/WebFetch and store it with save_series_background. "
        f"Then: {'; '.join(steps)}. "
        "Pages that already have blocks and translations do not need to be redone unless they are wrong. "
        "Finish with mark_done and a one-paragraph note on anything the editor should look at."
    )


def _describe(event: dict) -> list[str]:
    """Turn stream-json events into short log lines."""
    out = []
    if event.get("type") == "assistant":
        for c in event.get("message", {}).get("content", []):
            if c.get("type") == "text" and c.get("text", "").strip():
                out.append("claude: " + c["text"].strip().replace("\n", " ")[:300])
            elif c.get("type") == "tool_use":
                name = c.get("name", "").replace("mcp__mangaloc__", "")
                args = c.get("input", {})
                brief = ", ".join(f"{k}={v}" for k, v in args.items() if k in ("page_index", "page_indexes", "block_id"))
                out.append(f"tool: {name}({brief})")
    elif event.get("type") == "result":
        cost = event.get("total_cost_usd")
        out.append(f"session finished ({event.get('subtype')})" + (f", ~${cost:.2f} equivalent" if cost else ""))
    return out


def claude_code_command(settings, prompt: str, web: bool = True) -> list[str]:
    exe = shutil.which(settings.claude_cli) or settings.claude_cli
    mcp_config = json.dumps({"mcpServers": {"mangaloc": {"type": "http", "url": MCP_URL}}})
    cmd = [
        exe,
        "-p",
        prompt,
        "--mcp-config",
        mcp_config,
        "--strict-mcp-config",
        "--tools",
        "WebSearch,WebFetch" if web else "",
        "--allowedTools",
        "mcp__mangaloc",
        *(["WebSearch", "WebFetch"] if web else []),
        "--output-format",
        "stream-json",
        "--verbose",
    ]
    if settings.claude_code_model:
        cmd += ["--model", settings.claude_code_model]
    if settings.claude_code_effort:
        cmd += ["--effort", settings.claude_code_effort]
    return cmd


def _run_claude_code(job: Job) -> None:
    settings = storage.load_settings()
    cmd = claude_code_command(settings, claude_code_prompt(job.pid, job.cid, job.stages))
    storage.log(job.pid, job.cid, f"starting Claude Code session ({cmd[0]})")
    pipeline.set_status(job.pid, job.cid, "reading" if "read" in job.stages else "translating")
    try:
        job.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    except FileNotFoundError as e:
        _fail(job, RuntimeError(f"Claude Code CLI not found ({settings.claude_cli}). Install it and run `claude` once to log in."))
        return
    assert job.proc.stdout
    try:
        for line in job.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                storage.log(job.pid, job.cid, line[:300])
                continue
            for msg in _describe(event):
                storage.log(job.pid, job.cid, msg)
        code = job.proc.wait()
    except Exception as e:  # noqa: BLE001
        _fail(job, e)
        return
    if job.cancel.is_set():
        storage.log(job.pid, job.cid, "cancelled")
        pipeline.set_status(job.pid, job.cid, "new")
    elif code != 0:
        _fail(job, RuntimeError(f"Claude Code exited with code {code}"))
    else:
        ch = storage.load_chapter(job.pid, job.cid)
        if ch.status != "done":
            pipeline.set_status(job.pid, job.cid, "translated" if any(b.en for p in ch.pages for b in p.blocks) else "read")


def research_with_claude_code(pid: str, settings) -> None:
    """Blocking: a headless Claude Code run that researches the series."""
    project = storage.load_project(pid)
    from . import pipeline as _p
    from .prompts import research_instructions

    prompt = (
        research_instructions(project, _p.sample_japanese(pid))
        + f"\n\nWhen done, call the mangaloc tool save_series_background with project_id={pid!r}, "
        "the brief as `background`, and the URLs you used as `sources`."
    )
    cmd = claude_code_command(settings, prompt)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except FileNotFoundError as e:
        raise RuntimeError(f"Claude Code CLI not found ({settings.claude_cli})") from e
    if r.returncode != 0:
        raise RuntimeError(f"Claude Code exited with code {r.returncode}: {r.stdout[-400:]}")
