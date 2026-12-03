"""Stage logic shared by every engine.

The API engine calls these in-process. The MCP tools (used by Claude Code
sessions) call the same functions, so all three ways of working produce the
same chapter.json and the same rendered pages.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import storage
from .imaging import clean_page, norm_to_px, render_page
from .models import (
    Block,
    Chapter,
    ChapterTranslation,
    Character,
    GlossaryEntry,
    PageReading,
    Project,
    Settings,
)

_chapter_locks: dict[tuple[str, str], threading.RLock] = {}
_locks_guard = threading.Lock()


def chapter_lock(pid: str, cid: str) -> threading.RLock:
    with _locks_guard:
        return _chapter_locks.setdefault((pid, cid), threading.RLock())


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- apply results


def apply_reading(pid: str, cid: str, page_index: int, reading: PageReading) -> Chapter:
    """Store Claude's reading of one page as Blocks (pixel coordinates)."""
    with chapter_lock(pid, cid):
        ch = storage.load_chapter(pid, cid)
        page = ch.pages[page_index]
        blocks = []
        for i, rb in enumerate(reading.blocks):
            x0, x1 = sorted((norm_to_px(rb.x0, page.width), norm_to_px(rb.x1, page.width)))
            y0, y1 = sorted((norm_to_px(rb.y0, page.height), norm_to_px(rb.y1, page.height)))
            blocks.append(
                Block(
                    id=f"p{page_index + 1:03d}-b{i + 1:02d}",
                    order=i,
                    kind=rb.kind,
                    box=[x0, y0, max(x1, x0 + 4), max(y1, y0 + 4)],
                    jp=rb.jp.strip(),
                    speaker=rb.speaker.strip() or None,
                    emphasis=rb.emphasis,
                )
            )
        page.blocks = blocks
        page.read = True
        page.rendered = False
        storage.save_chapter(pid, ch)
        return ch


def _merge_glossary(project: Project, entries: list[GlossaryEntry]) -> int:
    known = {g.jp for g in project.glossary}
    added = 0
    for e in entries:
        if e.jp and e.en and e.jp not in known:
            project.glossary.append(e)
            known.add(e.jp)
            added += 1
    return added


def _merge_characters(project: Project, updates) -> int:
    by_jp = {c.name_jp: c for c in project.characters}
    n = 0
    for u in updates:
        if not u.name_jp or not u.name_en:
            continue
        if u.name_jp in by_jp:
            c = by_jp[u.name_jp]
            c.name_en = u.name_en or c.name_en
            c.description = u.description or c.description
            c.voice = u.voice or c.voice
        else:
            c = Character(name_jp=u.name_jp, name_en=u.name_en, description=u.description, voice=u.voice)
            project.characters.append(c)
            by_jp[u.name_jp] = c
        n += 1
    return n


def apply_translation(pid: str, cid: str, tr: ChapterTranslation) -> dict:
    """Write translations into blocks and grow the series memory."""
    with chapter_lock(pid, cid):
        ch = storage.load_chapter(pid, cid)
        by_id = {b.id: b for p in ch.pages for b in p.blocks}
        missing, unknown = set(by_id) - {t.id for t in tr.translations}, []
        for t in tr.translations:
            b = by_id.get(t.id)
            if not b:
                unknown.append(t.id)
                continue
            b.en = t.en.strip()
            b.note = t.note.strip()
            b.emphasis = t.emphasis
        for s in tr.speakers:
            if s.id in by_id and s.speaker:
                by_id[s.id].speaker = s.speaker
        if tr.summary:
            ch.summary = tr.summary.strip()
        for p in ch.pages:
            p.rendered = False
        ch.status = "translated"
        storage.save_chapter(pid, ch)

        project = storage.load_project(pid)
        g = _merge_glossary(project, tr.new_glossary)
        c = _merge_characters(project, tr.character_updates)
        storage.save_project(project)

    # Only blocks still without English (partial re-submissions are fine).
    missing = sorted(b for b in missing if not by_id[b].skip and not by_id[b].en)
    storage.log(pid, cid, f"translation applied: {len(tr.translations)} lines, +{g} glossary, {c} character notes")
    if missing:
        storage.log(pid, cid, f"warning: no translation for {', '.join(missing)}")
    return {"translated": len(tr.translations), "missing": missing, "unknown_ids": unknown, "glossary_added": g, "characters_updated": c}


def update_block(pid: str, cid: str, block_id: str, **fields) -> Block:
    allowed = {"en", "note", "kind", "speaker", "emphasis", "skip", "font_size", "box", "jp"}
    with chapter_lock(pid, cid):
        ch = storage.load_chapter(pid, cid)
        for p in ch.pages:
            for b in p.blocks:
                if b.id == block_id:
                    for k, v in fields.items():
                        if k in allowed and v is not None:
                            setattr(b, k, v)
                    p.rendered = False
                    storage.save_chapter(pid, ch)
                    return b
    raise KeyError(block_id)


def add_block(pid: str, cid: str, page_index: int, box: list[int], kind: str = "speech") -> Block:
    with chapter_lock(pid, cid):
        ch = storage.load_chapter(pid, cid)
        page = ch.pages[page_index]
        used = {b.id for b in page.blocks}
        n = len(page.blocks) + 1
        while f"p{page_index + 1:03d}-b{n:02d}" in used:
            n += 1
        b = Block(id=f"p{page_index + 1:03d}-b{n:02d}", order=len(page.blocks), kind=kind, box=box)
        page.blocks.append(b)
        page.rendered = False
        storage.save_chapter(pid, ch)
        return b


def delete_block(pid: str, cid: str, block_id: str) -> None:
    with chapter_lock(pid, cid):
        ch = storage.load_chapter(pid, cid)
        for p in ch.pages:
            before = len(p.blocks)
            p.blocks = [b for b in p.blocks if b.id != block_id]
            if len(p.blocks) != before:
                p.rendered = False
        storage.save_chapter(pid, ch)


# ---------------------------------------------------------------- render


def render(pid: str, cid: str, pages: list[int] | None = None, settings: Settings | None = None) -> dict[int, list[str]]:
    """Clean + typeset. Returns {page_index: [overflowing block ids]}."""
    settings = settings or storage.load_settings()
    result: dict[int, list[str]] = {}
    with chapter_lock(pid, cid):
        ch = storage.load_chapter(pid, cid)
        targets = [p for p in ch.pages if pages is None or p.index in pages]
        for page in targets:
            src = storage.source_path(pid, cid, page)
            clean = storage.clean_path(pid, cid, page)
            out = storage.out_path(pid, cid, page)
            clean_page(src, clean, page, settings)
            page.overflow = render_page(clean, out, page, settings)
            page.rendered = True
            result[page.index] = page.overflow
        if all(p.rendered for p in ch.pages) and ch.status in ("translated", "rendering", "done"):
            ch.status = "done"
        storage.save_chapter(pid, ch)
    over = sum(len(v) for v in result.values())
    storage.log(pid, cid, f"rendered {len(result)} page(s); {over} block(s) overflow")
    return result


# ---------------------------------------------------------------- series research


def sample_japanese(pid: str, limit: int = 15) -> str:
    """A few lines of Japanese from the series, to help identify it online."""
    project = storage.load_project(pid)
    lines: list[str] = []
    for cid in project.chapter_ids:
        try:
            ch = storage.load_chapter(pid, cid)
        except FileNotFoundError:
            continue
        for p in ch.pages:
            for b in p.blocks:
                if b.jp and b.kind != "sfx":
                    lines.append(b.jp)
                if len(lines) >= limit:
                    return "\n".join(lines)
    return "\n".join(lines)


def save_background(pid: str, background: str, sources: list[str]) -> Project:
    project = storage.load_project(pid)
    project.background = background.strip()
    project.background_sources = sources
    storage.save_project(project)
    return project


def research(pid: str, settings: Settings | None = None, log_to: tuple[str, str] | None = None) -> Project:
    """Look the series up on the web and store a background brief."""
    settings = settings or storage.load_settings()
    project = storage.load_project(pid)
    if settings.engine == "session":
        raise RuntimeError(
            "In connected-session mode your own Claude session does the research: ask it to "
            "'research this series and call save_series_background'."
        )
    if log_to:
        storage.log(*log_to, f"researching the series on the web ({settings.engine})")
    if settings.engine == "api":
        from .engine_api import ApiEngine

        text, sources = ApiEngine(settings).research(project, sample_japanese(pid))
        project = save_background(pid, text, sources)
    else:
        from .jobs import research_with_claude_code

        research_with_claude_code(pid, settings)
        project = storage.load_project(pid)
        if not project.background:
            raise RuntimeError("Claude Code finished without saving a background")
    if log_to:
        storage.log(*log_to, f"series background saved ({len(project.background)} chars, {len(project.background_sources)} sources)")
    return project


# ---------------------------------------------------------------- API engine run


def set_status(pid: str, cid: str, status: str, error: str = "") -> None:
    with chapter_lock(pid, cid):
        ch = storage.load_chapter(pid, cid)
        ch.status = status  # type: ignore[assignment]
        ch.error = error
        storage.save_chapter(pid, ch)


def run_api(pid: str, cid: str, stages: list[str], cancel: threading.Event) -> None:
    from .engine_api import ApiEngine

    settings = storage.load_settings()
    engine = ApiEngine(settings)
    project = storage.load_project(pid)

    def check():
        if cancel.is_set():
            raise Cancelled()

    if "read" in stages:
        set_status(pid, cid, "reading")
        ch = storage.load_chapter(pid, cid)
        todo = [p for p in ch.pages if not p.read or stages == ["read"]]
        storage.log(pid, cid, f"reading {len(todo)} page(s) with {settings.api_model}")
        with ThreadPoolExecutor(max_workers=max(1, settings.api_concurrency)) as pool:
            futs = {pool.submit(engine.read_page, storage.source_path(pid, cid, p), project): p for p in todo}
            for f in as_completed(futs):
                check()
                p = futs[f]
                reading = f.result()
                apply_reading(pid, cid, p.index, reading)
                storage.log(pid, cid, f"page {p.index + 1}: {len(reading.blocks)} text block(s)")
        set_status(pid, cid, "read")

    if "translate" in stages:
        check()
        set_status(pid, cid, "translating")
        ch = storage.load_chapter(pid, cid)
        if not any(p.blocks for p in ch.pages):
            raise RuntimeError("nothing to translate - run the read stage first")
        if not storage.load_project(pid).background:
            try:
                research(pid, settings, log_to=(pid, cid))
            except Exception as e:  # noqa: BLE001 - research is helpful, not required
                storage.log(pid, cid, f"warning: series research failed ({e}); translating without it")
            check()
        gaps = storage.earlier_untranslated(pid, cid)
        if gaps:
            storage.log(pid, cid, f"warning: earlier chapter(s) not translated yet, so their story context is missing: {', '.join(gaps)}")
        prev = storage.previous_summaries(pid, cid)
        storage.log(pid, cid, f"translating the whole chapter in one pass (context: {len(prev)} earlier chapter summaries)")
        images = [storage.source_path(pid, cid, p) for p in ch.pages]
        tr = engine.translate(storage.load_project(pid), ch, images, prev)
        apply_translation(pid, cid, tr)

    if "render" in stages:
        check()
        set_status(pid, cid, "rendering")
        res = render(pid, cid, settings=settings)
        over = [bid for ids in res.values() for bid in ids]
        if over and "translate" in stages:
            check()
            ch = storage.load_chapter(pid, cid)
            by_id = {b.id: b for p in ch.pages for b in p.blocks}
            items = [{"id": i, "jp": by_id[i].jp, "en": by_id[i].en, "speaker": by_id[i].speaker or ""} for i in over]
            storage.log(pid, cid, f"asking Claude to tighten {len(items)} overflowing line(s)")
            fit = engine.refit(storage.load_project(pid), items)
            for line in fit.lines:
                if line.id in by_id:
                    update_block(pid, cid, line.id, en=line.en)
            pages = sorted({int(i[1:4]) - 1 for i in over})
            render(pid, cid, pages=pages, settings=settings)
        set_status(pid, cid, "done")
    storage.log(pid, cid, "finished")
