"""Synthetic manga pages for tests (no copyrighted material needed)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

JP_FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
    "C:/Windows/Fonts/msgothic.ttc",
]


def jp_font(size: int):
    for p in JP_FONT_CANDIDATES:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return None


def vertical(draw, x_right, y_top, text_cols, size, font, fill=(0, 0, 0)):
    """Draw columns of vertical text, right to left."""
    for ci, col in enumerate(text_cols):
        x = x_right - ci * int(size * 1.25)
        for ri, chr_ in enumerate(col):
            draw.text((x, y_top + ri * int(size * 1.08)), chr_, font=font, fill=fill, anchor="ma")


# (box of the text as a reader would report it, in pixels) - used by tests
def make_page(path: Path) -> list[dict]:
    W, H = 900, 1300
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    f = jp_font(30)
    big = jp_font(80)
    blocks = []

    # panels
    d.rectangle([20, 20, 880, 620], outline="black", width=5)
    d.rectangle([20, 640, 440, 1280], outline="black", width=5)
    d.rectangle([460, 640, 880, 1280], outline="black", width=5)
    # "art": hatching in panel 1 bottom, grey tone in panel 3
    for x in range(30, 870, 14):
        d.line([(x, 420), (x + 120, 610)], fill=(90, 90, 90), width=2)
    d.rectangle([466, 646, 874, 1274], fill=(200, 200, 200))
    for y in range(660, 1270, 9):
        for x in range(470, 870, 9):
            d.ellipse([x, y, x + 3, y + 3], fill=(150, 150, 150))

    # bubble 1 (top right)
    d.ellipse([560, 50, 840, 380], fill="white", outline="black", width=4)
    if f:
        vertical(d, 740, 95, ["ねえ、", "先輩！", "待って"], 30, f)
    blocks.append(dict(kind="speech", box=[630, 90, 755, 300], jp="ねえ、先輩！待って"))

    # bubble 2 (top left)
    d.ellipse([90, 60, 380, 340], fill="white", outline="black", width=4)
    if f:
        vertical(d, 270, 110, ["なんだよ", "田中さん"], 30, f)
    blocks.append(dict(kind="speech", box=[200, 105, 285, 280], jp="なんだよ田中さん"))

    # narration box
    d.rectangle([50, 660, 400, 760], fill="white", outline="black", width=3)
    if f:
        d.text((70, 690), "その日の放課後", font=f, fill="black")
    blocks.append(dict(kind="narration", box=[65, 685, 285, 725], jp="その日の放課後"))

    # thought bubble on panel 2
    d.ellipse([80, 850, 400, 1150], fill="white", outline="black", width=3)
    if f:
        vertical(d, 280, 900, ["どうしよう", "かな…"], 30, f)
    blocks.append(dict(kind="thought", box=[205, 895, 295, 1080], jp="どうしようかな…"))

    # SFX on toned art
    if big:
        d.text((560, 900), "ドン", font=big, fill="black", stroke_width=4, stroke_fill="white")
    blocks.append(dict(kind="sfx", box=[555, 895, 725, 990], jp="ドン"))

    # text on art (sign)
    if f:
        d.text((520, 1150), "立入禁止", font=f, fill=(30, 30, 30))
    blocks.append(dict(kind="sign", box=[515, 1145, 645, 1185], jp="立入禁止"))

    img.save(path)
    return blocks
