"""图集引擎：用 Pillow 把要点排版成小红书原生感的竖版卡片（1080×1440）。

为什么不用 AI 生图当主力：
AI 出的图文字必崩，小红书图文的命门恰恰是"图上有字、字说得清"。
所以默认路径 = 本地排版（零成本、零抽卡、字永远正确）；
AI 生图只作为封面底图的可选增强（见 imagegen.py）。
"""
from __future__ import annotations

import re
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..config import cfg

W, H = 1080, 1440
MARGIN = 96
TOP = 200
BOTTOM = H - 200

FONT_CANDIDATES = {
    "bold": [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc",
             r"C:\Windows\Fonts\simhei.ttf",
             "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
             "/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc"],
    "regular": [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simsun.ttc",
                r"C:\Windows\Fonts\simhei.ttf",
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"],
}

PALETTES = [
    {"bg": "#FAF6F0", "ink": "#1F2328", "accent": "#E8552D", "sub": "#8A8178", "body": "#3A342E"},
    {"bg": "#111315", "ink": "#F5F2EC", "accent": "#FF6A3D", "sub": "#9A948B", "body": "#D8D2C8"},
    {"bg": "#F2F4F1", "ink": "#1B2A21", "accent": "#2F6B4F", "sub": "#7B887F", "body": "#2B3A31"},
    {"bg": "#FBF3E4", "ink": "#2A2116", "accent": "#C2410C", "sub": "#8C7B62", "body": "#3A2F20"},
]

_font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    key = (kind, size)
    if key in _font_cache:
        return _font_cache[key]
    font = None
    for path in FONT_CANDIDATES[kind]:
        if Path(path).exists():
            try:
                font = ImageFont.truetype(path, size)
                break
            except OSError:
                continue
    if font is None:
        font = ImageFont.load_default(size)
    _font_cache[key] = font
    return font


HANGING = set("，。、；：？！）」』】》%,.!?:;)")


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    """按像素宽度换行，中文友好（逐字测量），并避免行首出现标点。"""
    lines: list[str] = []
    for raw in (text or "").split("\n"):
        if not raw:
            lines.append("")
            continue
        cur = ""
        for ch in raw:
            if draw.textlength(cur + ch, font=font) <= max_w:
                cur += ch
            else:
                lines.append(cur)
                cur = ch
        if cur:
            lines.append(cur)

    # 行首标点上提：中文排版里不许逗号句号开头的行（悬挂标点）
    for i in range(1, len(lines)):
        while lines[i] and lines[i][0] in HANGING and lines[i - 1]:
            lines[i - 1] += lines[i][0]
            lines[i] = lines[i][1:]
    return [ln for ln in lines if ln != ""] or [""]


def _ellipsis(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _kicker(topic: dict) -> str:
    """封面顶栏。连载稿在这里露出系列名和集数——
    读者刷到第二集时能认出「哦这是上次那条的续」，这是连载最便宜的识别成本。
    """
    if topic.get("series"):
        from .topic import cn
        mark = f"{topic['series']} 之{cn(topic.get('part', 1))}"
        total = topic.get("part_total") or 0
        if total:
            mark = f"{mark}/{total}"
        return _ellipsis(mark, 22)
    return f"{topic.get('angle', '')}｜{_ellipsis(topic.get('keyword', ''), 12)}"


def _strip_ordinal(text: str) -> str:
    """去掉 "1. " "1、" "①" 这类序号，head 只用干净的词组。"""
    return re.sub(r"^\s*(?:\d+[\.、\)]|[①②③④⑤⑥⑦⑧⑨])\s*", "", text or "").strip()


def _draw_block(draw, items: list[tuple[str, int, str]], top: int, bottom: int, gap: float) -> None:
    """items: [(text, font_size, color)]，整块垂直居中在 top..bottom 之间。"""
    heights = [int(size * gap) for _, size, _ in items]
    total = sum(heights)
    y = max(top, top + (bottom - top - total) // 2)
    for (text, size, color), h in zip(items, heights):
        draw.text((MARGIN, y), text, font=_font("bold" if size > 60 else "regular", size), fill=color)
        y += h


def _cover(info: dict, palette: dict, out: Path, index: str) -> None:
    img = Image.new("RGB", (W, H), palette["bg"])
    draw = ImageDraw.Draw(img)
    max_w = W - MARGIN * 2

    draw.rectangle([MARGIN, MARGIN, MARGIN + 96, MARGIN + 8], fill=palette["accent"])
    draw.text((MARGIN, MARGIN + 34), _ellipsis(info.get("kicker", ""), 18),
              font=_font("regular", 34), fill=palette["sub"])

    # 标题字号自适应：最多 4 行
    title = info.get("title", "")
    size = 104
    while size >= 52:
        lines = _wrap(draw, title, _font("bold", size), max_w)
        if len(lines) <= 4:
            break
        size -= 6
    sub_lines = _wrap(draw, info.get("subtitle", ""), _font("regular", 40), max_w)[:3]

    items = [(ln, size, palette["ink"]) for ln in lines]
    items.append(("", 34, palette["sub"]))
    items += [(ln, 40, palette["sub"]) for ln in sub_lines]
    _draw_block(draw, items, TOP, BOTTOM, gap=1.26)

    foot = _font("regular", 34)
    draw.text((MARGIN, H - MARGIN - 34), info.get("handle", ""), font=foot, fill=palette["sub"])
    draw.text((W - MARGIN - 60, H - MARGIN - 34), index, font=foot, fill=palette["accent"])
    img.save(out, quality=92)


def _content(slide: dict, palette: dict, out: Path, index: str, total: str, handle: str) -> None:
    img = Image.new("RGB", (W, H), palette["bg"])
    draw = ImageDraw.Draw(img)
    max_w = W - MARGIN * 2

    draw.text((MARGIN, MARGIN - 24), index.zfill(2), font=_font("bold", 120), fill=palette["accent"])

    head = _strip_ordinal(slide.get("head", ""))[:14]
    head_lines = _wrap(draw, head, _font("bold", 78), max_w)[:2]

    # 正文从 66 往下试：文字少就把字放大填满画面，文字多才缩
    body = slide.get("body", "")
    body_size, body_lines = 66, []
    while body_size >= 34:
        body_lines = _wrap(draw, body, _font("regular", body_size), max_w)
        if len(body_lines) * body_size * 1.55 <= (BOTTOM - TOP - 200):
            break
        body_size -= 2

    items = [(ln, 78, palette["ink"]) for ln in head_lines]
    items.append(("", 30, palette["sub"]))
    items += [(ln, body_size, palette["body"]) for ln in body_lines]
    _draw_block(draw, items, TOP + 40, BOTTOM, gap=1.3)

    foot = _font("regular", 32)
    draw.text((MARGIN, H - MARGIN - 32), handle, font=foot, fill=palette["sub"])
    draw.text((W - MARGIN - 80, H - MARGIN - 32), f"{index}/{total}", font=foot, fill=palette["sub"])
    img.save(out, quality=92)


def build(draft: dict, topic: dict, account_conf: dict, out_dir: Path) -> list[str]:
    """产出图片路径列表，第一张是封面。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    style = topic.get("cover_style", "")
    # 不同封面风格用不同底色，A/B 才有可辨识的差异
    idx = {"大字报": 0, "对比卡": 2, "清单卡": 3}.get(style, random.randrange(len(PALETTES)))
    palette = PALETTES[idx % len(PALETTES)]

    slides = draft.get("slides") or [{"head": "核心结论", "body": draft.get("body", "")[:80]}]
    lo = cfg().get("content.images_min", 4)
    hi = cfg().get("content.images_max", 8)
    target = min(max(len(slides) + 1, lo), hi)

    # 署名只认 accounts[].handle（对外昵称）。没配就留空——
    # 之前拿内部键名拼成 "@main 主力号" 印在图上，既难看又暴露内部命名。
    handle = str(account_conf.get("handle") or "").strip()
    if handle and not handle.startswith("@"):
        handle = "@" + handle

    paths: list[str] = []
    cover = out_dir / "01_cover.png"
    _cover({
        "title": draft.get("title", ""),
        "subtitle": slides[0].get("body", ""),
        "kicker": _kicker(topic),
        "handle": handle,
    }, palette, cover, "01")
    paths.append(str(cover))

    for i, slide in enumerate(slides[: target - 1], start=2):
        safe = re.sub(r"[\\/:*?\"<>|\s]+", "", _strip_ordinal(slide.get("head", "point")))[:8] or "point"
        p = out_dir / f"{i:02d}_{safe}.png"
        _content(slide, palette, p, str(i), str(target), handle)
        paths.append(str(p))
    return paths
