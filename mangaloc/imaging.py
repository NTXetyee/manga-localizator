"""Image work: bubble detection, text removal, typesetting.

Claude gives us rough boxes. Here we turn them into exact masks:
  * if the box sits in a closed light region (a speech bubble or caption box),
    flood that region -> bubble interior. Erase = repaint it in its own color.
    The bubble shape is also the typesetting area, so English text follows the
    oval instead of a rectangle.
  * otherwise (text on art) we find the stroke pixels in the box and inpaint.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .models import Block, Page, Settings

FONT_DIR = Path(__file__).parent / "fonts"


# ---------------------------------------------------------------- detection


@dataclass
class Region:
    bubble: bool
    interior: np.ndarray  # bool mask (full page) - where text may go
    erase: np.ndarray  # bool mask (full page) - pixels to clear
    bg: tuple[int, int, int]  # fill color for bubbles
    bbox: tuple[int, int, int, int]  # x0, y0, x1, y1 of interior


def _clip_box(box, w, h):
    x0, y0, x1, y1 = box
    x0, x1 = sorted((max(0, min(w - 1, int(x0))), max(0, min(w, int(x1)))))
    y0, y1 = sorted((max(0, min(h - 1, int(y0))), max(0, min(h, int(y1)))))
    return x0, y0, max(x1, x0 + 1), max(y1, y0 + 1)


def _solidity(mask: np.ndarray) -> float:
    """Area / convex-hull area. Speech bubbles are close to convex (~0.9+)."""
    pts = cv2.findNonZero(mask)
    if pts is None:
        return 0.0
    hull = cv2.convexHull(pts)
    ha = cv2.contourArea(hull)
    return float(mask.sum()) / ha if ha else 0.0


def _cut_leaks(comp: np.ndarray, box, L: int) -> np.ndarray:
    """Detach the bubble from white areas it touches through gaps (an open
    tail, a bubble running into the panel border or page edge).

    Works on the bubble's outline (text holes filled, so a column of vertical
    text is never mistaken for a gap). If the outline isn't bubble-shaped
    (not close to convex), apply stronger and stronger morphological openings
    until the piece under the text box is, then grow it back to its edge.
    """
    x0, y0, x1, y1 = box
    contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    solid = np.zeros_like(comp)
    cv2.drawContours(solid, contours, -1, 1, thickness=cv2.FILLED)
    if _solidity(solid) >= 0.88:
        return comp
    for frac in (0.12, 0.25, 0.4, 0.6, 0.8):
        k = max(5, int(L * frac)) | 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        opened = cv2.morphologyEx(solid, cv2.MORPH_OPEN, kernel)
        n, labels = cv2.connectedComponents(opened, connectivity=4)
        sub = labels[y0:y1, x0:x1]
        ids, counts = np.unique(sub[sub > 0], return_counts=True)
        if not len(ids):
            break  # cut too hard: the bubble itself vanished
        piece = (labels == ids[np.argmax(counts)]).astype(np.uint8)
        piece = cv2.dilate(piece, kernel) & solid
        if _solidity(piece) >= 0.85:
            return piece & comp
    return comp


BUBBLE_KINDS = {"speech", "thought", "narration"}


# Cutting off less than this share of a white region is just shaving a sliver
# (a tail tip, a gap in the outline); more means it was carved out of a
# bigger white area, which needs the stricter coverage check below.
TRIM_RATIO = 0.9


def find_region(img: np.ndarray, gray: np.ndarray, box: list[int], allow_bubble: bool = True) -> Region:
    h, w = gray.shape
    x0, y0, x1, y1 = _clip_box(box, w, h)
    bw, bh = x1 - x0, y1 - y0
    box_mask = np.zeros_like(gray, dtype=bool)
    box_mask[y0:y1, x0:x1] = True

    # --- bubble attempt: light connected region that contains the box
    light = (gray > 190).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(light, connectivity=4)
    sub = labels[y0:y1, x0:x1]
    ids, counts = np.unique(sub[sub > 0], return_counts=True)
    if allow_bubble and len(ids) and counts.max() > 0.15 * bw * bh:
        lab = int(ids[np.argmax(counts)])
        L = max(bw, bh)
        comp = (labels == lab).astype(np.uint8)
        before = int(comp.sum())
        # Detach white areas joined through thin gaps before judging the size.
        comp = _cut_leaks(comp, (x0, y0, x1, y1), L)
        trimmed = comp.sum() < TRIM_RATIO * before
        cx, cy, cw, ch = cv2.boundingRect(comp)
        area = int(comp.sum())
        # Vertical Japanese text is a narrow column inside a much wider bubble,
        # so compare against the box's longer side; reject regions that are
        # really panel/page background.
        reasonable = (
            area > 0
            and cw <= L * 3 + 60
            and ch <= L * 3 + 60
            and area <= bw * bh * 12
            and area <= 0.15 * w * h  # bigger than any real bubble: it's background
        )
        if reasonable:
            # Bubble-shaped, and what it encloses is text, not artwork.
            contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            outline = np.zeros_like(comp)
            cv2.drawContours(outline, contours, -1, 1, thickness=cv2.FILLED)
            enclosed = float(outline.sum() - area) / max(1, int(outline.sum()))
            # A bubble contains its text. Reader boxes can be a bit off, so be
            # lenient - unless we carved this region out of a bigger white area,
            # where leaving text outside it would leave Japanese on the page.
            covers = outline[y0:y1, x0:x1].mean()
            reasonable = _solidity(outline) >= 0.7 and enclosed <= 0.4 and covers >= (0.85 if trimmed else 0.5)
        if reasonable:
            contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            filled = np.zeros_like(comp)
            cv2.drawContours(filled, contours, -1, 1, thickness=cv2.FILLED)
            # Interior without the inked border.
            k = max(2, int(min(cw, ch) * 0.01))
            inner = cv2.erode(filled, np.ones((2 * k + 1, 2 * k + 1), np.uint8))
            erase = inner.astype(bool)
            # Remove text that touched the border (it's in `filled`, not `comp`).
            pix = img[comp.astype(bool)]
            bg = tuple(int(v) for v in np.median(pix, axis=0)) if len(pix) else (255, 255, 255)
            ys, xs = np.nonzero(inner)
            if len(xs):
                return Region(True, inner.astype(bool), erase, bg, (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))

    # --- text on art: stroke pixels inside the box
    crop = gray[y0:y1, x0:x1]
    thr, binr = cv2.threshold(crop, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    dark_frac = (binr == 0).mean()
    strokes = (binr == 0) if dark_frac < 0.5 else (binr == 255)
    strokes = cv2.dilate(strokes.astype(np.uint8), np.ones((5, 5), np.uint8), iterations=2).astype(bool)
    erase = np.zeros_like(box_mask)
    erase[y0:y1, x0:x1] = strokes
    return Region(False, box_mask, erase, (255, 255, 255), (x0, y0, x1, y1))


def clean_page(src: Path, dst: Path, page: Page, settings: Settings) -> None:
    """Erase original text for every block that will be replaced."""
    img = np.array(Image.open(src).convert("RGB"))
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    inpaint_mask = np.zeros(gray.shape, np.uint8)

    for b in page.blocks:
        if b.skip or not b.en.strip():
            continue
        if b.kind == "sfx" and settings.sfx_mode != "replace":
            continue
        r = find_region(img, gray, b.box, allow_bubble=b.kind in BUBBLE_KINDS)
        b.bubble = r.bubble
        b.bubble_box = list(r.bbox)
        if r.bubble:
            img[r.erase] = r.bg
        else:
            inpaint_mask[r.erase] = 255

    if inpaint_mask.any():
        bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
        bgr = cv2.inpaint(bgr, inpaint_mask, 6, cv2.INPAINT_TELEA)
        img = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)

    dst.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(img).save(dst)


# ---------------------------------------------------------------- typesetting


@lru_cache(maxsize=256)
def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    p = Path(name)
    if not p.is_absolute():
        p = FONT_DIR / name
    return ImageFont.truetype(str(p), size)


def _row_spans(mask: np.ndarray) -> list[tuple[int, int] | None]:
    """For each row: (left, right) of the mask's longest run, or None."""
    spans: list[tuple[int, int] | None] = []
    for row in mask:
        xs = np.flatnonzero(row)
        if len(xs) == 0:
            spans.append(None)
            continue
        # split into runs, keep the widest
        breaks = np.flatnonzero(np.diff(xs) > 1)
        starts = np.concatenate(([xs[0]], xs[breaks + 1]))
        ends = np.concatenate((xs[breaks], [xs[-1]]))
        i = int(np.argmax(ends - starts))
        spans.append((int(starts[i]), int(ends[i]) + 1))
    return spans


def _band(spans, top: int, bottom: int):
    """Horizontal span available across rows [top, bottom)."""
    lo, hi = -10**9, 10**9
    if top < 0 or bottom > len(spans):
        return None
    for s in spans[top:bottom]:
        if s is None:
            return None
        lo, hi = max(lo, s[0]), min(hi, s[1])
    return (lo, hi) if hi > lo else None


@dataclass
class Layout:
    size: int
    lines: list[tuple[str, int, int]]  # text, center x, top y
    fits: bool


def _hyphenate(word: str, fnt, avail: float) -> tuple[str, str]:
    """Split a long word as 'recommen-' + 'dations!' so the head fits in avail.
    Keeps at least 3 letters on each side; ('', '') when it can't."""
    if "-" in word.strip("-"):
        # Already hyphenated: break after an existing hyphen.
        for i in range(len(word) - 2, 0, -1):
            if word[i] == "-" and fnt.getlength(word[: i + 1]) <= avail:
                return word[: i + 1], word[i + 1:]
        return "", ""
    if len(word) < 7:
        return "", ""
    fits = [
        cut
        for cut in range(len(word) - 3, 2, -1)
        if word[cut - 1].isalpha() and word[cut].isalpha() and fnt.getlength(word[:cut] + "-") <= avail
    ]
    if not fits:
        return "", ""
    # Prefer breaking between two consonants (recom-mendations), the way
    # English is usually hyphenated; otherwise the longest head that fits.
    vowels = set("aeiouyAEIOUY")
    good = [c for c in fits if word[c - 1] not in vowels and word[c] not in vowels and c >= len(word) // 3]
    cut = (good or fits)[0]
    return word[:cut] + "-", word[cut:]


def _wrap_into(words, spans, size, fnt, cy, mask_h, offset_y, pad, cap=None, hyphen=False):
    lh = int(size * 1.12)
    for n in range(1, 40):
        total = n * lh
        if total > mask_h:
            return None
        top = int(cy - total / 2) - offset_y
        ws = list(words)
        lines, i = [], 0
        ok = True
        for li in range(n):
            band = _band(spans, top + li * lh, top + (li + 1) * lh)
            if band is None:
                ok = False
                break
            avail = band[1] - band[0] - 2 * pad
            if cap is not None:
                avail = min(avail, cap)
            if avail <= size:
                ok = False
                break
            line = []
            while i < len(ws):
                cand = " ".join(line + [ws[i]])
                if fnt.getlength(cand) <= avail:
                    line.append(ws[i])
                    i += 1
                else:
                    break
            if not line and i < len(ws):
                # One word wider than the line: hyphenate it, like a letterer.
                head, tail = _hyphenate(ws[i], fnt, avail) if hyphen else ("", "")
                if not head:
                    ok = False
                    break
                ws[i:i + 1] = [head, tail]
                line.append(head)
                i += 1
            lines.append((" ".join(line), (band[0] + band[1]) // 2, top + li * lh + offset_y))
            if i >= len(ws):
                break
        if ok and i >= len(ws):
            # Recenter vertically for the real line count.
            # Only if every line still fits where it lands: in a bubble with
            # a waist, shifting can push a line into the narrow neck.
            real = len(lines) * lh
            shift = (total - real) // 2
            moved = []
            for t, _, y in lines:
                band = _band(spans, y + shift - offset_y, y + shift - offset_y + lh)
                if band is None or fnt.getlength(t) > band[1] - band[0] - 2 * pad:
                    return lines
                moved.append((t, (band[0] + band[1]) // 2, y + shift))
            return moved
        if not ok and n > 1 and i == 0:
            return None
    return None


def _balance(res, words, spans, size, fnt, cy, mask_h, y0, hyphen=False):
    """Same number of lines, but evenly filled (no one-word last line)."""
    n = len(res)
    if n < 2:
        return res
    total = fnt.getlength(" ".join(words))
    cap = total / n
    longest = max(fnt.getlength(t) for t, _, _ in res)
    while cap < longest:
        alt = _wrap_into(words, spans, size, fnt, cy, mask_h, y0, pad=1, cap=cap, hyphen=hyphen)
        if alt and len(alt) == n:
            return alt
        cap *= 1.06
    return res


def layout_text(text: str, mask: np.ndarray, bbox, settings: Settings, fnt_name: str, max_size: int) -> Layout:
    x0, y0, x1, y1 = bbox
    sub = mask[y0:y1, x0:x1]
    # Keep text off the bubble edge.
    margin = max(2, int(min(sub.shape) * 0.06))
    sub = cv2.erode(sub.astype(np.uint8), np.ones((2 * margin + 1, 2 * margin + 1), np.uint8)).astype(bool)
    if not sub.any():
        sub = mask[y0:y1, x0:x1]
    spans = _row_spans(sub)
    ys = [i for i, s in enumerate(spans) if s]
    if not ys:
        return Layout(settings.min_font_size, [(text, (x0 + x1) // 2, y0)], False)
    cy = (ys[0] + ys[-1]) / 2 + y0
    mask_h = ys[-1] - ys[0] + 1
    words = text.split()
    spans_abs = [(s[0] + x0, s[1] + x0) if s else None for s in spans]

    # Whole words at any size first; hyphenate only when nothing else fits.
    for hyphen in (False, True):
        for size in range(max_size, settings.min_font_size - 1, -1):
            fnt = font(fnt_name, size)
            # Centered first; then slide the block up/down, so text in a bubble
            # with a waist can sit in its wide part instead of shrinking.
            step = max(4, size // 2)
            for off in sorted(range(-mask_h // 2, mask_h // 2 + 1, step), key=abs):
                c = cy + off
                res = _wrap_into(words, spans_abs, size, fnt, c, mask_h, y0, pad=1, hyphen=hyphen)
                if res:
                    return Layout(size, _balance(res, words, spans_abs, size, fnt, c, mask_h, y0, hyphen), True)
    # Doesn't fit: render at min size anyway, plain greedy wrap on the bbox.
    size = settings.min_font_size
    fnt = font(fnt_name, size)
    width = max(size * 3, x1 - x0)
    lines, cur = [], ""
    for w_ in words:
        cand = (cur + " " + w_).strip()
        if fnt.getlength(cand) <= width or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w_
    if cur:
        lines.append(cur)
    lh = int(size * 1.12)
    top = int(cy - len(lines) * lh / 2)
    return Layout(size, [(t, (x0 + x1) // 2, top + i * lh) for i, t in enumerate(lines)], False)


def _style_for(b: Block, settings: Settings):
    if b.kind == "sfx":
        return settings.font_sfx
    if b.kind == "thought":
        return settings.font_thought
    return settings.font


def _max_size(b: Block, bbox, settings: Settings) -> int:
    if b.font_size:
        return b.font_size
    bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    cap = settings.max_font_size
    if b.emphasis == "shout":
        cap = int(cap * 1.3)
    elif b.emphasis == "whisper":
        cap = int(cap * 0.7)
    if b.kind == "sfx" and settings.sfx_mode == "gloss":
        cap = min(cap, round(settings.max_font_size * 0.6))
    return max(settings.min_font_size, min(cap, int(min(bw, bh) * 0.45)))


REFERENCE_PAGE_HEIGHT = 1300  # font sizes in Settings are for a page this tall


def scaled_settings(settings: Settings, page_height: int) -> Settings:
    """Scale font size limits to the page resolution."""
    f = max(0.6, min(3.0, page_height / REFERENCE_PAGE_HEIGHT))
    return settings.model_copy(
        update={"min_font_size": max(8, round(settings.min_font_size * f)), "max_font_size": round(settings.max_font_size * f)}
    )


def _bubble_shapes(arr: np.ndarray, gray: np.ndarray, page: Page) -> dict[str, tuple]:
    """Lettering area for every block in a bubble: {id: (mask, bbox, bg)}.

    Detected on the cleaned page, where the interior is solid, so the mask is
    exact. Connected bubbles (two lobes joined by a neck) and bubbles holding
    several text blocks come out as one white region; it is split between its
    blocks, each pixel going to the nearest block box, so lines never overlap
    and each line uses its own lobe."""
    shapes: dict[str, tuple] = {}
    for b in page.blocks:
        if b.skip or not b.en.strip() or not (b.bubble and b.bubble_box):
            continue
        r = find_region(arr, gray, b.box, allow_bubble=b.kind in BUBBLE_KINDS)
        mask = r.interior if r.bubble else np.zeros_like(gray, bool)
        if not mask.any():
            x0, y0, x1, y1 = b.bubble_box
            mask = np.zeros_like(gray, bool)
            mask[y0:y1, x0:x1] = True
        shapes[b.id] = (mask, tuple(b.bubble_box), r.bg)

    ids = list(shapes)
    groups: list[list[str]] = []
    for i in ids:
        for g in groups:
            if any((shapes[i][0] & shapes[j][0]).sum() > 0.5 * min(shapes[i][0].sum(), shapes[j][0].sum()) for j in g):
                g.append(i)
                break
        else:
            groups.append([i])

    by_id = {b.id: b for b in page.blocks}
    for g in groups:
        if len(g) < 2:
            continue
        union = np.zeros_like(gray, bool)
        for i in g:
            union |= shapes[i][0]
        dists = []
        for i in g:
            x0, y0, x1, y1 = by_id[i].box
            seed = np.ones_like(gray, np.uint8)
            seed[max(0, y0):y1, max(0, x0):x1] = 0
            dists.append(cv2.distanceTransform(seed, cv2.DIST_L2, 3))
        owner = np.argmin(np.stack(dists), axis=0)
        for k, i in enumerate(g):
            part = union & (owner == k)
            # keep a small gap between neighbours
            part = cv2.erode(part.astype(np.uint8), np.ones((7, 7), np.uint8)).astype(bool) if part.sum() > 2000 else part
            ys, xs = np.nonzero(part)
            if len(xs):
                shapes[i] = (part, (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1), shapes[i][2])
    return shapes


def render_page(clean: Path, dst: Path, page: Page, settings: Settings) -> list[str]:
    """Typeset English onto the cleaned page. Returns ids of blocks that overflowed."""
    settings = scaled_settings(settings, page.height)
    base = Image.open(clean).convert("RGB")
    arr = np.array(base)
    gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    draw = ImageDraw.Draw(base)
    overflow: list[str] = []
    h, w = gray.shape

    shapes = _bubble_shapes(arr, gray, page)

    for b in sorted(page.blocks, key=lambda x: x.order):
        text = b.en.strip()
        if b.skip or not text:
            continue
        if settings.all_caps:
            text = text.upper()
        fnt_name = _style_for(b, settings)

        if b.kind == "sfx" and settings.sfx_mode == "leave":
            continue
        if b.kind == "sfx" and settings.sfx_mode == "gloss":
            # Small caption tucked against the original SFX.
            x0, y0, x1, y1 = _clip_box(b.box, w, h)
            size = _max_size(b, (x0, y0, x1, y1), settings)
            fnt = font(fnt_name, size)
            tw = fnt.getlength(text)
            tx = min(max(0, x0), w - int(tw) - 2)
            ty = min(y1 + 2, h - size - 4)
            draw.text((tx, ty), text, font=fnt, fill=(0, 0, 0), stroke_width=max(2, size // 7), stroke_fill=(255, 255, 255))
            continue

        if b.id in shapes:
            mask, bbox, bg = shapes[b.id]
        else:
            bbox = _clip_box(b.box, w, h)
            mask = np.zeros_like(gray, bool)
            mask[bbox[1]:bbox[3], bbox[0]:bbox[2]] = True
            bg = None

        lay = layout_text(text, mask, bbox, settings, fnt_name, _max_size(b, bbox, settings))
        if not lay.fits:
            overflow.append(b.id)
        fnt = font(fnt_name, lay.size)

        on_art = not b.bubble
        dark_bg = bg is not None and sum(bg) / 3 < 110
        fill = (255, 255, 255) if dark_bg else (0, 0, 0)
        stroke = max(2, lay.size // 7) if on_art else 0
        for line, cx, ty in lay.lines:
            draw.text(
                (cx, ty),
                line,
                font=fnt,
                fill=fill,
                anchor="ma",
                stroke_width=stroke,
                stroke_fill=(255, 255, 255),
            )

    dst.parent.mkdir(parents=True, exist_ok=True)
    base.save(dst)
    return overflow


# ---------------------------------------------------------------- helpers for Claude


def page_for_claude(src: Path, max_side: int = 1568) -> tuple[bytes, int, int]:
    """PNG bytes downscaled for vision input (coordinates are normalized anyway)."""
    img = Image.open(src).convert("RGB")
    scale = min(1.0, max_side / max(img.size))
    if scale < 1.0:
        img = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue(), img.width, img.height


def norm_to_px(v: int, size: int) -> int:
    return int(round(max(0, min(1000, v)) / 1000 * size))
