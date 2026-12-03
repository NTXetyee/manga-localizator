"""Data model. Everything on disk is one of these, serialized as JSON."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

BlockKind = Literal["speech", "thought", "narration", "sfx", "sign", "other"]
Emphasis = Literal["normal", "shout", "whisper"]
EngineName = Literal["api", "claude_code", "session"]
SfxMode = Literal["gloss", "replace", "leave"]


# ---------------------------------------------------------------- page content


class Block(BaseModel):
    """One piece of text on a page: a bubble, a caption, an SFX, a sign."""

    id: str  # "p003-b02", stable across re-runs
    order: int  # reading order on the page (right-to-left, top-to-bottom)
    kind: BlockKind = "speech"
    box: list[int]  # [x0, y0, x1, y1] in source-image pixels
    jp: str = ""
    speaker: Optional[str] = None
    en: str = ""
    note: str = ""  # translator note (puns, cultural refs) - not rendered
    emphasis: Emphasis = "normal"
    skip: bool = False  # leave the original untouched
    font_size: Optional[int] = None  # manual override
    # Filled by the refine step (bubble interior detection).
    bubble: bool = False
    bubble_box: Optional[list[int]] = None


class Page(BaseModel):
    index: int
    filename: str
    width: int
    height: int
    blocks: list[Block] = Field(default_factory=list)
    read: bool = False  # text detected + transcribed
    rendered: bool = False
    overflow: list[str] = Field(default_factory=list)  # block ids that didn't fit


ChapterStatus = Literal[
    "new", "reading", "read", "translating", "translated", "rendering", "done", "error", "waiting_for_session"
]


class Chapter(BaseModel):
    id: str
    title: str = ""
    number: Optional[float] = None
    pages: list[Page] = Field(default_factory=list)
    status: ChapterStatus = "new"
    summary: str = ""  # Claude's summary, feeds the next chapter's context
    error: str = ""


# ---------------------------------------------------------------- series memory


class GlossaryEntry(BaseModel):
    jp: str
    en: str
    note: str = ""


class Character(BaseModel):
    name_jp: str
    name_en: str
    description: str = ""  # who they are
    voice: str = ""  # how they talk: register, quirks, what they call others


class Project(BaseModel):
    id: str
    name: str
    description: str = ""  # identifying info from the user (JP title, author...)
    background: str = ""  # researched series background, fed into every chapter
    background_sources: list[str] = Field(default_factory=list)
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    characters: list[Character] = Field(default_factory=list)
    style_notes: str = ""  # free-form series-specific rules from the user
    chapter_ids: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- settings


class Settings(BaseModel):
    engine: EngineName = "api"
    # Claude API
    api_model: str = "claude-opus-5-5"
    api_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    api_key: str = ""  # optional; falls back to ANTHROPIC_API_KEY / `ant auth login`
    api_concurrency: int = 4
    # Claude Code (headless, uses the local `claude` login / subscription)
    claude_cli: str = "claude"
    claude_code_model: str = ""  # empty = CLI default
    claude_code_effort: str = ""  # low/medium/high/xhigh/max; empty = CLI default
    # Localization
    honorifics: list[str] = Field(default_factory=lambda: ["chan", "san", "kun", "senpai"])
    sfx_mode: SfxMode = "gloss"
    # Typesetting
    font: str = "ComicNeue-Bold.ttf"
    font_sfx: str = "Bangers-Regular.ttf"
    font_thought: str = "ComicNeue-BoldItalic.ttf"
    min_font_size: int = 11
    max_font_size: int = 40
    all_caps: bool = False  # letter dialogue in capitals, like most official English releases


# ---------------------------------------------------------------- engine I/O
# These are what Claude returns. Kept flat and simple so they work as
# structured-output schemas and as MCP tool arguments.


class ReadBlock(BaseModel):
    """A text region as Claude reports it. Coordinates are 0-1000 normalized."""

    kind: BlockKind
    x0: int
    y0: int
    x1: int
    y1: int
    jp: str
    speaker: str  # best guess, "" if unknown
    emphasis: Emphasis


class PageReading(BaseModel):
    blocks: list[ReadBlock]  # in reading order


class BlockTranslation(BaseModel):
    id: str
    en: str
    note: str  # "" if none
    emphasis: Emphasis


class CharacterUpdate(BaseModel):
    name_jp: str
    name_en: str
    description: str
    voice: str


class ChapterTranslation(BaseModel):
    translations: list[BlockTranslation]
    speakers: list[SpeakerFix]  # corrections to speaker attribution
    new_glossary: list[GlossaryEntry]
    character_updates: list[CharacterUpdate]
    summary: str


class SpeakerFix(BaseModel):
    id: str
    speaker: str


class Refit(BaseModel):
    id: str
    en: str


class RefitResult(BaseModel):
    lines: list[Refit]


ChapterTranslation.model_rebuild()
