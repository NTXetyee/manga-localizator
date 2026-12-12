"""End-to-end pipeline tests with a fake Claude (no API calls)."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import httpx2 as httpx
import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent))
from fixtures import make_page  # noqa: E402

from mangaloc import jobs, pipeline, storage  # noqa: E402
from mangaloc.models import (  # noqa: E402
    BlockTranslation,
    ChapterTranslation,
    CharacterUpdate,
    GlossaryEntry,
    PageReading,
    ReadBlock,
    RefitResult,
    Settings,
)

W, H = 900, 1300


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MANGALOC_HOME", str(tmp_path / "ws"))
    return tmp_path


@pytest.fixture
def page_png(tmp_path):
    p = tmp_path / "page.png"
    blocks = make_page(p)
    return p, blocks


def reading_from(blocks) -> PageReading:
    out = []
    for b in blocks:
        x0, y0, x1, y1 = b["box"]
        out.append(
            ReadBlock(
                kind=b["kind"], jp=b["jp"], speaker="", emphasis="normal",
                x0=round(x0 / W * 1000), y0=round(y0 / H * 1000), x1=round(x1 / W * 1000), y1=round(y1 / H * 1000),
            )
        )
    return PageReading(blocks=out)


EN = {
    "ねえ、先輩！待って": "Hey, Senpai! Wait up!",
    "なんだよ田中さん": "What now, Tanaka-san?",
    "その日の放課後": "Later that day, after school...",
    "どうしようかな…": "What should I do...?",
    "ドン": "BAM",
    "立入禁止": "KEEP OUT",
}


class FakeEngine:
    """Stands in for ApiEngine; records the context it was given."""

    calls: list[dict] = []

    def __init__(self, settings):
        self.settings = settings
        self._blocks = None

    def read_page(self, image, project):
        return reading_from(FakeEngine.page_blocks)

    def translate(self, project, chapter, images, summaries):
        FakeEngine.calls.append({"chapter": chapter.id, "summaries": list(summaries), "glossary": [g.jp for g in project.glossary]})
        tr = []
        for p in chapter.pages:
            for b in p.blocks:
                tr.append(BlockTranslation(id=b.id, en=EN.get(b.jp, "?"), note="", emphasis=b.emphasis))
        return ChapterTranslation(
            translations=tr,
            speakers=[],
            new_glossary=[GlossaryEntry(jp="先輩", en="Senpai", note="")],
            character_updates=[CharacterUpdate(name_jp="田中", name_en="Tanaka", description="kouhai", voice="eager")],
            summary=f"Summary of {chapter.title}.",
        )

    def refit(self, project, items):
        return RefitResult(lines=[])

    def research(self, project, sample_jp=""):
        return "BACKGROUND: test series", ["https://example.org/series"]


@pytest.fixture
def fake_engine(monkeypatch, page_png):
    import mangaloc.engine_api as ea

    FakeEngine.calls = []
    FakeEngine.page_blocks = page_png[1]
    monkeypatch.setattr(ea, "ApiEngine", FakeEngine)
    return FakeEngine


def _chapter(pid, png: Path, title, number):
    return storage.create_chapter(pid, title, [("p1.png", png.read_bytes())], number)


def test_full_chapter_run(home, page_png, fake_engine):
    png, _ = page_png
    p = storage.create_project("Test Series")
    ch = _chapter(p.id, png, "Chapter 1", 1)
    pipeline.run_api(p.id, ch.id, ["read", "translate", "render"], threading.Event())

    ch = storage.load_chapter(p.id, ch.id)
    assert ch.status == "done"
    assert ch.summary == "Summary of Chapter 1."
    page = ch.pages[0]
    assert page.read and page.rendered
    assert [b.en for b in page.blocks][:2] == ["Hey, Senpai! Wait up!", "What now, Tanaka-san?"]
    assert page.overflow == []
    # bubbles detected as bubbles, sign as text-on-art
    kinds = {b.jp: b.bubble for b in page.blocks}
    assert kinds["ねえ、先輩！待って"] and kinds["なんだよ田中さん"] and kinds["その日の放課後"]
    assert not kinds["立入禁止"]
    # the Japanese is gone from the cleaned bubble: interior is near-white
    clean = np.array(Image.open(storage.clean_path(p.id, ch.id, page)).convert("L"))
    assert clean[110:280, 205:280].min() > 200
    # series memory grew, research ran before the first translation
    proj = storage.load_project(p.id)
    assert proj.background.startswith("BACKGROUND") and proj.background_sources
    assert [g.jp for g in proj.glossary] == ["先輩"]
    assert proj.characters[0].name_en == "Tanaka"


def test_summaries_flow_in_chapter_order(home, page_png, fake_engine):
    png, _ = page_png
    p = storage.create_project("Order Test")
    # uploaded out of order on purpose
    c3 = _chapter(p.id, png, "Chapter 3", 3)
    c1 = _chapter(p.id, png, "Chapter 1", 1)
    c2 = _chapter(p.id, png, "Chapter 2", 2)

    storage.save_settings(Settings(engine="api"))
    job = jobs.start_series(p.id)
    job.thread.join(timeout=120)

    order = [c["chapter"] for c in fake_engine.calls]
    assert order == [c1.id, c2.id, c3.id]
    ctx = {c["chapter"]: c for c in fake_engine.calls}
    assert ctx[c1.id]["summaries"] == []
    assert ctx[c2.id]["summaries"] == [("Chapter 1", "Summary of Chapter 1.")]
    assert [t for t, _ in ctx[c3.id]["summaries"]] == ["Chapter 1", "Chapter 2"]
    # glossary learned in ch1 is available to ch2
    assert ctx[c2.id]["glossary"] == ["先輩"]
    assert all(storage.load_chapter(p.id, c.id).status == "done" for c in (c1, c2, c3))


def test_session_mode_queues(home, page_png):
    png, _ = page_png
    p = storage.create_project("Session Test")
    c = _chapter(p.id, png, "Chapter 1", 1)
    storage.save_settings(Settings(engine="session"))
    jobs.start(p.id, c.id, ["read", "translate", "render"])
    assert storage.load_chapter(p.id, c.id).status == "waiting_for_session"


def test_overflow_reported_and_override(home, page_png, fake_engine):
    png, blocks = page_png
    p = storage.create_project("Overflow")
    ch = _chapter(p.id, png, "Chapter 1", 1)
    pipeline.apply_reading(p.id, ch.id, 0, reading_from(blocks))
    bid = storage.load_chapter(p.id, ch.id).pages[0].blocks[0].id
    pipeline.update_block(p.id, ch.id, bid, en=" ".join(["Supercalifragilistic"] * 200))
    res = pipeline.render(p.id, ch.id)
    assert bid in res[0]


def test_claude_code_command():
    cmd = jobs.claude_code_command(Settings(claude_cli="claude", claude_code_model="opus", claude_code_effort="medium"), "do it")
    assert cmd[1:3] == ["-p", "do it"]
    cfg = json.loads(cmd[cmd.index("--mcp-config") + 1])
    assert cfg["mcpServers"]["mangaloc"]["type"] == "http"
    assert "mcp__mangaloc" in cmd and "--strict-mcp-config" in cmd
    assert cmd[cmd.index("--model") + 1] == "opus"
    assert cmd[cmd.index("--effort") + 1] == "medium"


def test_api_request_shape(monkeypatch, page_png):
    """The real ApiEngine builds a valid request (captured, not sent)."""
    import anthropic

    from mangaloc.engine_api import ApiEngine, EngineError
    from mangaloc.models import Project

    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = json.loads(request.content)
        seen["beta"] = request.headers.get("anthropic-beta")
        return httpx.Response(400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "captured"}})

    eng = ApiEngine(Settings(api_key="sk-test"))
    eng.client = anthropic.Anthropic(api_key="sk-test", http_client=httpx.Client(transport=httpx.MockTransport(handler)), max_retries=0)
    with pytest.raises(EngineError):
        eng.read_page(page_png[0], Project(id="x", name="X"))
    body = seen["body"]
    assert body["model"] == "claude-opus-5-5"
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"]["effort"] == "high"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["fallbacks"] == "default"
    assert "server-side-fallback" in seen["beta"]
    assert body["messages"][0]["content"][0]["type"] == "image"


def test_font_sizes_scale_with_resolution():
    from mangaloc.imaging import scaled_settings

    base = Settings(min_font_size=11, max_font_size=40)
    big = scaled_settings(base, 2600)
    assert big.min_font_size == 22 and big.max_font_size == 80


def _region_for(img, box):
    import cv2

    from mangaloc.imaging import find_region

    arr = np.array(img)
    return find_region(arr, cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY), box)


def test_bubble_leaking_into_white_area_is_cut():
    """A bubble open through a thin gap into white space must not swallow it."""
    from PIL import ImageDraw

    img = Image.new("RGB", (1400, 2000), (90, 140, 90))
    d = ImageDraw.Draw(img)
    d.ellipse([200, 100, 600, 500], fill="white", outline="black", width=5)
    d.rectangle([0, 700, 1400, 1000], fill="white")  # white area below
    d.rectangle([390, 480, 410, 720], fill="white")  # thin gap joining them
    for y in range(200, 400, 30):  # "text"
        d.rectangle([380, y, 420, y + 18], fill="black")
    r = _region_for(img, [370, 190, 430, 410])
    assert r.bubble
    assert r.bbox[3] < 560, r.bbox  # stays inside the bubble


def test_tall_vertical_text_bubble_fully_erased():
    """Vertical text running almost the full bubble height, near its edge."""
    from PIL import ImageDraw

    img = Image.new("RGB", (1400, 2000), (120, 120, 120))
    d = ImageDraw.Draw(img)
    d.ellipse([100, 100, 400, 700], fill="white", outline="black", width=5)
    for y in range(150, 650, 25):  # column close to the left edge
        d.rectangle([170, y, 210, y + 16], fill="black")
    r = _region_for(img, [165, 145, 215, 655])
    assert r.bubble
    x0, _, x1, _ = r.bbox
    assert x0 < 140 and x1 > 360, r.bbox  # whole bubble width, both sides of the column
    assert r.erase[300, 190]  # the text pixels get erased


def test_logo_on_art_is_never_a_bubble():
    from mangaloc.imaging import BUBBLE_KINDS

    assert BUBBLE_KINDS == {"speech", "thought", "narration"}
    img = Image.new("RGB", (400, 400), (40, 120, 40))
    from PIL import ImageDraw

    ImageDraw.Draw(img).ellipse([100, 100, 300, 300], fill="white")
    import cv2

    from mangaloc.imaging import find_region

    arr = np.array(img)
    r = find_region(arr, cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY), [150, 150, 250, 250], allow_bubble=False)
    assert not r.bubble


def test_page_margin_is_not_a_bubble():
    """Text in a big white margin full of art must not be treated as a bubble."""
    from PIL import ImageDraw

    img = Image.new("RGB", (1400, 2000), "white")
    d = ImageDraw.Draw(img)
    for x in range(300, 1300, 40):  # artwork lines inside the white area
        d.line([(x, 100), (x + 200, 900)], fill="black", width=6)
    r = _region_for(img, [50, 200, 110, 700])
    assert not r.bubble


def test_style_guide_favors_natural_sentences():
    from mangaloc.prompts import refit_instructions, style_guide

    g = style_guide(Settings())
    assert "shortest phrasing" not in g and "complete" in g
    assert "60-70%" not in refit_instructions([])


def test_all_caps_lettering(home, page_png, fake_engine):
    png, _ = page_png
    p = storage.create_project("Caps")
    ch = _chapter(p.id, png, "Chapter 1", 1)
    pipeline.run_api(p.id, ch.id, ["read", "translate"], threading.Event())
    plain = pipeline.render(p.id, ch.id, settings=Settings())
    a = np.array(Image.open(storage.out_path(p.id, ch.id, storage.load_chapter(p.id, ch.id).pages[0])))
    pipeline.render(p.id, ch.id, settings=Settings(all_caps=True))
    b = np.array(Image.open(storage.out_path(p.id, ch.id, storage.load_chapter(p.id, ch.id).pages[0])))
    assert plain[0] == [] and (a != b).any()
    # stored text is untouched; caps is a lettering choice only
    assert storage.load_chapter(p.id, ch.id).pages[0].blocks[0].en == "Hey, Senpai! Wait up!"


def _two_lobe_bubble():
    """Two white lobes joined by a narrow waist, like connected speech bubbles."""
    from PIL import ImageDraw

    img = Image.new("RGB", (900, 1300), (110, 110, 110))
    d = ImageDraw.Draw(img)
    d.ellipse([350, 100, 650, 500], fill="white", outline="black", width=4)
    d.ellipse([250, 440, 550, 900], fill="white", outline="black", width=4)
    d.rectangle([420, 470, 520, 520], fill="white")
    return img


def test_lines_stay_inside_a_bubble_with_a_waist():
    import cv2

    from mangaloc.imaging import font, layout_text, scaled_settings

    gray = cv2.cvtColor(np.array(_two_lobe_bubble()), cv2.COLOR_RGB2GRAY)
    _, labels = cv2.connectedComponents((gray > 200).astype(np.uint8), connectivity=4)
    mask = labels == labels[300, 500]
    ys, xs = np.nonzero(mask)
    bbox = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
    st = scaled_settings(Settings(), 1300)
    text = "Sex with an alpha male doesn't count as anything at all, you know"
    lay = layout_text(text, mask, bbox, st, st.font, 40)
    assert lay.fits and lay.size >= 18
    f = font(st.font, lay.size)
    for line, cx, ty in lay.lines:
        w = f.getlength(line)
        for y in (ty + 2, ty + lay.size - 2):
            assert mask[y, int(cx - w / 2)] and mask[y, int(cx + w / 2)], line


def test_blocks_sharing_a_bubble_get_separate_areas():
    import cv2

    from mangaloc.imaging import _bubble_shapes
    from mangaloc.models import Block, Page

    arr = np.array(_two_lobe_bubble())
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    blocks = [
        Block(id="p001-b01", order=0, kind="speech", box=[470, 200, 540, 400], jp="a", en="Damn right I am!", bubble=True, bubble_box=[250, 100, 650, 900]),
        Block(id="p001-b02", order=1, kind="speech", box=[360, 600, 440, 800], jp="b", en="I'm her husband!", bubble=True, bubble_box=[250, 100, 650, 900]),
    ]
    page = Page(index=0, filename="p.png", width=900, height=1300, blocks=blocks)
    shapes = _bubble_shapes(arr, gray, page)
    a, b = shapes["p001-b01"][0], shapes["p001-b02"][0]
    assert not (a & b).any()
    assert shapes["p001-b01"][1][3] < 620 and shapes["p001-b02"][1][1] > 400  # each in its own lobe


def test_hyphenation_is_a_last_resort():
    from mangaloc.imaging import _hyphenate, font

    f = font("ComicNeue-Bold.ttf", 14)
    head, tail = _hyphenate("recommendations!", f, f.getlength("recommendations!") * 0.7)
    assert head.endswith("-") and head[:-1] + tail == "recommendations!"
    assert _hyphenate("wife-stealer,", f, f.getlength("wife-stealer,") * 0.6) == ("wife-", "stealer,")
    assert _hyphenate("short", f, 1) == ("", "")
