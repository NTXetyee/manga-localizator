"""MCP server: lets a Claude session (Claude Code, Claude Desktop, or the
app's own headless `claude -p` run) act as the localizer.

Served over HTTP at http://127.0.0.1:<port>/mcp by the app, or over stdio
with `python -m mangaloc mcp`.
"""

from __future__ import annotations

import json
from typing import Optional

from mcp.server.mcpserver import Image, MCPServer
from pydantic import BaseModel

from . import pipeline, prompts, storage
from .imaging import page_for_claude
from .models import (
    BlockKind,
    BlockTranslation,
    ChapterTranslation,
    CharacterUpdate,
    Emphasis,
    GlossaryEntry,
    PageReading,
    ReadBlock,
    SpeakerFix,
)

INSTRUCTIONS = """Manga Localizator: you are the lead Japanese -> English localizer.

Work on chapters in chapter order (list_work lists them that way): each chapter's
summary feeds the next chapter's brief, so translating out of order loses context.

Workflow for a chapter (project_id + chapter_id from list_work):
1. get_brief - read the style guide and series context (characters, glossary, story so far). Follow it.
   If it has no SERIES BACKGROUND, research the series on the web first (title, author, genre/tags,
   status, premise, main cast with official English names, terminology) and save it with
   save_series_background. This keeps names and tone consistent across chapters.
2. For each page: view_page, then submit_page_text with every text block (normalized 0-1000 boxes, reading order).
3. get_script - the whole chapter's Japanese with block ids. Read it all before translating.
4. submit_translation - English for every block id, plus speaker fixes, new glossary entries, character notes and a chapter summary.
5. render - typesets the pages. It reports blocks whose text did not fit even at the minimum font size; rephrase only those more compactly
   with fix_block (keep the full meaning and natural sentences - do not clip them into fragments) and render again.
6. view_rendered_page on a few pages (and every page with problems) to check the lettering. Fix with fix_block, re-render.
Finish by calling mark_done."""

mcp = MCPServer("mangaloc", instructions=INSTRUCTIONS)


class TextBlockIn(BaseModel):
    kind: BlockKind
    x0: int
    y0: int
    x1: int
    y1: int
    jp: str
    speaker: str = ""
    emphasis: Emphasis = "normal"


class TranslationIn(BaseModel):
    id: str
    en: str
    note: str = ""
    emphasis: Emphasis = "normal"


@mcp.tool()
def list_work() -> dict:
    """List series and chapters with their status. Chapters with status
    'waiting_for_session' are queued for you."""
    out = []
    for p in storage.list_projects():
        chapters = []
        for ch in storage.ordered_chapters(p.id):
            chapters.append(
                {
                    "chapter_id": ch.id,
                    "title": ch.title,
                    "number": ch.number,
                    "status": ch.status,
                    "has_summary": bool(ch.summary),
                    "pages": len(ch.pages),
                    "pages_read": sum(pg.read for pg in ch.pages),
                    "blocks": sum(len(pg.blocks) for pg in ch.pages),
                    "translated_blocks": sum(1 for pg in ch.pages for b in pg.blocks if b.en),
                }
            )
        out.append({"project_id": p.id, "name": p.name, "chapters": chapters})
    return {"projects": out}


@mcp.tool()
def get_brief(project_id: str, chapter_id: str) -> str:
    """Style guide + series context for a chapter. Read before working on it."""
    settings = storage.load_settings()
    project = storage.load_project(project_id)
    ch = storage.load_chapter(project_id, chapter_id)
    return "\n\n".join(
        [
            prompts.style_guide(settings, project),
            prompts.context_block(project, ch, storage.previous_summaries(project_id, chapter_id)),
            "HOW TO READ A PAGE (for submit_page_text):\n" + prompts.READ_INSTRUCTIONS,
            "HOW TO TRANSLATE (for submit_translation):\n" + prompts.TRANSLATE_INSTRUCTIONS,
            f"The chapter has {len(ch.pages)} pages (page_index 0..{len(ch.pages) - 1}).",
        ]
    )


@mcp.tool()
def save_series_background(project_id: str, background: str, sources: Optional[list[str]] = None) -> str:
    """Store a researched background brief for the series (identity, genre/tone,
    premise, main characters with official English names, terminology, official
    release conventions). It is included in every later brief."""
    pipeline.save_background(project_id, background, sources or [])
    return "saved"


@mcp.tool()
def view_page(project_id: str, chapter_id: str, page_index: int) -> Image:
    """The original page image (page_index is 0-based)."""
    ch = storage.load_chapter(project_id, chapter_id)
    png, _, _ = page_for_claude(storage.source_path(project_id, chapter_id, ch.pages[page_index]))
    return Image(data=png, format="png")


@mcp.tool()
def submit_page_text(project_id: str, chapter_id: str, page_index: int, blocks: list[TextBlockIn]) -> dict:
    """Store every text block on a page, in reading order. Boxes are tight around
    the text, normalized 0-1000 (0,0 = top-left). Replaces earlier blocks on the page."""
    reading = PageReading(blocks=[ReadBlock(**b.model_dump()) for b in blocks])
    ch = pipeline.apply_reading(project_id, chapter_id, page_index, reading)
    page = ch.pages[page_index]
    storage.log(project_id, chapter_id, f"[session] page {page_index + 1}: {len(page.blocks)} block(s)")
    return {"page_index": page_index, "block_ids": [b.id for b in page.blocks]}


@mcp.tool()
def get_script(project_id: str, chapter_id: str) -> str:
    """The chapter's Japanese script as JSON: pages -> blocks with ids, kind, speaker, jp.
    Existing English (if any) is included as 'en'."""
    ch = storage.load_chapter(project_id, chapter_id)
    pages = []
    for p in ch.pages:
        pages.append(
            {
                "page_index": p.index,
                "blocks": [
                    {"id": b.id, "kind": b.kind, "speaker": b.speaker or "", "emphasis": b.emphasis, "jp": b.jp, "en": b.en}
                    for b in sorted(p.blocks, key=lambda x: x.order)
                    if not b.skip
                ],
            }
        )
    return json.dumps(pages, ensure_ascii=False, indent=1)


@mcp.tool()
def submit_translation(
    project_id: str,
    chapter_id: str,
    translations: list[TranslationIn],
    summary: str,
    speaker_fixes: Optional[list[SpeakerFix]] = None,
    new_glossary: Optional[list[GlossaryEntry]] = None,
    character_updates: Optional[list[CharacterUpdate]] = None,
) -> dict:
    """Store the English for the chapter. Can be called more than once (e.g. in
    batches of pages); later calls overwrite the same ids. `summary` is a 3-6
    sentence recap used as context for later chapters."""
    tr = ChapterTranslation(
        translations=[BlockTranslation(**t.model_dump()) for t in translations],
        speakers=speaker_fixes or [],
        new_glossary=new_glossary or [],
        character_updates=character_updates or [],
        summary=summary,
    )
    return pipeline.apply_translation(project_id, chapter_id, tr)


@mcp.tool()
def render(project_id: str, chapter_id: str, page_indexes: Optional[list[int]] = None) -> dict:
    """Erase the Japanese and letter the English. Omit page_indexes for all pages.
    Returns overflowing block ids per page (text that didn't fit at a readable size)."""
    res = pipeline.render(project_id, chapter_id, pages=page_indexes)
    ch = storage.load_chapter(project_id, chapter_id)
    by_id = {b.id: b for p in ch.pages for b in p.blocks}
    over = {str(k): [{"id": i, "en": by_id[i].en} for i in v] for k, v in res.items() if v}
    return {"rendered_pages": sorted(res), "overflow": over}


@mcp.tool()
def view_rendered_page(project_id: str, chapter_id: str, page_index: int) -> Image:
    """The lettered English page, to check your work."""
    ch = storage.load_chapter(project_id, chapter_id)
    page = ch.pages[page_index]
    path = storage.out_path(project_id, chapter_id, page)
    if not path.exists():
        raise ValueError("page not rendered yet - call render first")
    png, _, _ = page_for_claude(path)
    return Image(data=png, format="png")


@mcp.tool()
def fix_block(
    project_id: str,
    chapter_id: str,
    block_id: str,
    en: Optional[str] = None,
    kind: Optional[BlockKind] = None,
    emphasis: Optional[Emphasis] = None,
    speaker: Optional[str] = None,
    font_size: Optional[int] = None,
    skip: Optional[bool] = None,
) -> dict:
    """Change one block (shorter English, different kind, fixed font size, or
    skip=true to leave the original untouched). Re-render its page afterwards."""
    b = pipeline.update_block(
        project_id, chapter_id, block_id, en=en, kind=kind, emphasis=emphasis, speaker=speaker, font_size=font_size, skip=skip
    )
    return b.model_dump(include={"id", "en", "kind", "emphasis", "speaker", "font_size", "skip"})


@mcp.tool()
def mark_done(project_id: str, chapter_id: str, notes: str = "") -> str:
    """Mark the chapter finished. `notes` go to the chapter log for the editor."""
    pipeline.set_status(project_id, chapter_id, "done")
    storage.log(project_id, chapter_id, "[session] done" + (f": {notes}" if notes else ""))
    return "ok"


def run_stdio() -> None:
    import anyio

    anyio.run(mcp.run_stdio_async)
