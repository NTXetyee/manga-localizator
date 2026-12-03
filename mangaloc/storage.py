"""Filesystem layout.

    <home>/settings.json
    <home>/projects/<project>/project.json
    <home>/projects/<project>/chapters/<chapter>/chapter.json
                                                 /source/0001.png   original scans
                                                 /clean/0001.png    text removed
                                                 /out/0001.png      typeset result
                                                 /log.txt           pipeline log

Everything is plain JSON so a human can edit it and re-render.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import threading
import time
import unicodedata
import zipfile
from pathlib import Path

from PIL import Image

from .models import Chapter, Page, Project, Settings

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
_lock = threading.RLock()


def home() -> Path:
    p = Path(os.environ.get("MANGALOC_HOME", "workspace")).resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def slugify(text: str, fallback: str = "item") -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:60] or fallback


def _write_json(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(data, encoding="utf-8")
    tmp.replace(path)


def _natural_key(name: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


# ---------------------------------------------------------------- settings


def load_settings() -> Settings:
    p = home() / "settings.json"
    if p.exists():
        return Settings.model_validate_json(p.read_text(encoding="utf-8"))
    return Settings()


def save_settings(s: Settings) -> None:
    _write_json(home() / "settings.json", s.model_dump_json(indent=2))


# ---------------------------------------------------------------- projects


def project_dir(pid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9-]+", pid):
        raise ValueError(f"bad project id: {pid!r}")
    return home() / "projects" / pid


def list_projects() -> list[Project]:
    root = home() / "projects"
    if not root.exists():
        return []
    out = []
    for d in sorted(root.iterdir()):
        if (d / "project.json").exists():
            out.append(load_project(d.name))
    return out


def load_project(pid: str) -> Project:
    return Project.model_validate_json((project_dir(pid) / "project.json").read_text(encoding="utf-8"))


def save_project(p: Project) -> None:
    with _lock:
        _write_json(project_dir(p.id) / "project.json", p.model_dump_json(indent=2))


def create_project(name: str, description: str = "") -> Project:
    with _lock:
        base = slugify(name, "series")
        pid, n = base, 2
        while project_dir(pid).exists():
            pid, n = f"{base}-{n}", n + 1
        p = Project(id=pid, name=name, description=description)
        save_project(p)
        return p


def delete_project(pid: str) -> None:
    with _lock:
        shutil.rmtree(project_dir(pid), ignore_errors=True)


# ---------------------------------------------------------------- chapters


def chapter_dir(pid: str, cid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9-]+", cid):
        raise ValueError(f"bad chapter id: {cid!r}")
    return project_dir(pid) / "chapters" / cid


def load_chapter(pid: str, cid: str) -> Chapter:
    return Chapter.model_validate_json((chapter_dir(pid, cid) / "chapter.json").read_text(encoding="utf-8"))


def save_chapter(pid: str, ch: Chapter) -> None:
    with _lock:
        _write_json(chapter_dir(pid, ch.id) / "chapter.json", ch.model_dump_json(indent=2))


def source_path(pid: str, cid: str, page: Page) -> Path:
    return chapter_dir(pid, cid) / "source" / page.filename


def clean_path(pid: str, cid: str, page: Page) -> Path:
    return chapter_dir(pid, cid) / "clean" / page.filename


def out_path(pid: str, cid: str, page: Page) -> Path:
    return chapter_dir(pid, cid) / "out" / page.filename


def log(pid: str, cid: str, msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}\n"
    with _lock:
        p = chapter_dir(pid, cid) / "log.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(line)


def read_log(pid: str, cid: str, tail: int = 200) -> list[str]:
    p = chapter_dir(pid, cid) / "log.txt"
    if not p.exists():
        return []
    return p.read_text(encoding="utf-8").splitlines()[-tail:]


def _iter_upload(name: str, data: bytes):
    """Yield (filename, bytes) image entries from an uploaded file (image or zip/cbz)."""
    ext = Path(name).suffix.lower()
    if ext in {".zip", ".cbz"}:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if Path(n).suffix.lower() in IMAGE_EXTS and not n.startswith("__MACOSX")]
            for n in sorted(names, key=_natural_key):
                yield Path(n).name, z.read(n)
    elif ext in IMAGE_EXTS:
        yield Path(name).name, data


def create_chapter(pid: str, title: str, files: list[tuple[str, bytes]], number: float | None = None) -> Chapter:
    """Create a chapter from uploaded images and/or CBZ/ZIP archives."""
    with _lock:
        project = load_project(pid)
        base = slugify(title or (f"chapter-{number:g}" if number is not None else "chapter"), "chapter")
        cid, n = base, 2
        while chapter_dir(pid, cid).exists():
            cid, n = f"{base}-{n}", n + 1
        src = chapter_dir(pid, cid) / "source"
        src.mkdir(parents=True)

        entries: list[tuple[str, bytes]] = []
        for name, data in files:
            entries.extend(_iter_upload(name, data))
        if not entries:
            shutil.rmtree(chapter_dir(pid, cid))
            raise ValueError("no images found in upload")
        entries.sort(key=lambda e: _natural_key(e[0]))

        pages = []
        for i, (_, data) in enumerate(entries):
            img = Image.open(io.BytesIO(data))
            img = img.convert("RGB")
            fname = f"{i + 1:04d}.png"
            img.save(src / fname)
            pages.append(Page(index=i, filename=fname, width=img.width, height=img.height))

        ch = Chapter(id=cid, title=title or cid, number=number, pages=pages)
        save_chapter(pid, ch)
        project.chapter_ids.append(cid)
        save_project(project)
        return ch


def delete_chapter(pid: str, cid: str) -> None:
    with _lock:
        project = load_project(pid)
        project.chapter_ids = [c for c in project.chapter_ids if c != cid]
        save_project(project)
        shutil.rmtree(chapter_dir(pid, cid), ignore_errors=True)


def export_cbz(pid: str, cid: str) -> bytes:
    ch = load_chapter(pid, cid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for page in ch.pages:
            p = out_path(pid, cid, page)
            if not p.exists():
                p = source_path(pid, cid, page)
            z.write(p, page.filename)
    return buf.getvalue()


def ordered_chapters(pid: str) -> list[Chapter]:
    """Chapters in reading order: by chapter number, upload order as tie-break."""
    project = load_project(pid)
    chs = []
    for pos, cid in enumerate(project.chapter_ids):
        try:
            chs.append((pos, load_chapter(pid, cid)))
        except FileNotFoundError:
            continue
    chs.sort(key=lambda t: (t[1].number if t[1].number is not None else float("inf"), t[0]))
    return [c for _, c in chs]


def previous_summaries(pid: str, cid: str, limit: int = 60) -> list[tuple[str, str]]:
    """Summaries of every chapter before `cid` in reading order, oldest first.

    This is the series' running memory: each chapter's summary is written by
    Claude when it translates that chapter and stored in its chapter.json.
    """
    chs = ordered_chapters(pid)
    ids = [c.id for c in chs]
    if cid not in ids:
        return []
    before = chs[: ids.index(cid)]
    return [(c.title, c.summary) for c in before if c.summary][-limit:]


def earlier_untranslated(pid: str, cid: str) -> list[str]:
    """Titles of earlier chapters with no summary yet (their context is missing)."""
    chs = ordered_chapters(pid)
    ids = [c.id for c in chs]
    if cid not in ids:
        return []
    return [c.title for c in chs[: ids.index(cid)] if not c.summary]
