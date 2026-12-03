"""Adapter (ports.GlyphShapes): which character a single printed glyph LOOKS like — its shape compared with the
shapes of candidate characters drawn by reference fonts installed on this machine (STIX, Times, Arial Unicode;
none installed = no evidence). Evidence only, beside the one-character OCR (pipeline.glyphs): independent of it, so
when both agree the glyph is settled without the reviewer.

A shape = the glyph's ink, cropped to its box, centred in a square (aspect kept: a minus is not a bar), resized to
SIZE×SIZE, and compared by correlation."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np

SIZE = 24
FONT_DIRS = (Path('/System/Library/Fonts/Supplemental'), Path('/System/Library/Fonts'), Path('/Library/Fonts'),
             Path('/usr/share/fonts'), Path.home() / 'Library' / 'Fonts')
FONT_FILES = ('STIXTwoText.ttf', 'STIXTwoText-Italic.ttf', 'STIXGeneral.otf', 'STIXGeneralItalic.otf',
              'Times New Roman.ttf', 'Times New Roman Italic.ttf', 'Arial Unicode.ttf', 'DejaVuSerif.ttf',
              'DejaVuSerif-Italic.ttf', 'DejaVuSans.ttf')
CANDIDATES = ('αβγδεζηθικλμνξοπρστυφχψωςϑϕϵ' 'ΓΔΘΛΞΠΣΦΨΩ'
              '+−=×÷±∓°′″→←↔⇌⇀↑↓⇒<>≤≥≈≠≡∼∝·•∞∂∫√∑∏Å†‡§‖|/\\()[]{}*~^'
              'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')


POSITION_WEIGHT = 0.6     # how much a different place in the line (° high and small, O full height) costs


def _place(ink: np.ndarray, top: float, bottom: float) -> tuple[float, float] | None:
    """Where the ink sits in the font's line box [top, bottom) (pixels): its top and bottom as fractions."""
    ys = np.nonzero(ink.any(axis=1))[0]
    if not len(ys) or bottom <= top:
        return None
    h = bottom - top
    return ((ys.min() - top) / h, (ys.max() + 1 - top) / h)


def _fonts() -> list[Path]:
    out = []
    for name in FONT_FILES:
        for d in FONT_DIRS:
            p = d / name
            if p.exists():
                out.append(p)
                break
    return out


def shape(ink: np.ndarray) -> np.ndarray | None:
    """Boolean ink image -> normalised SIZE×SIZE shape vector (None: no ink)."""
    ys, xs = np.nonzero(ink)
    if not len(ys):
        return None
    g = ink[ys.min():ys.max() + 1, xs.min():xs.max() + 1].astype(np.float32)
    h, w = g.shape
    n = max(h, w)
    sq = np.zeros((n, n), np.float32)
    sq[(n - h) // 2:(n - h) // 2 + h, (n - w) // 2:(n - w) // 2 + w] = g
    from PIL import Image
    v = np.asarray(Image.fromarray((sq * 255).astype(np.uint8)).resize((SIZE, SIZE), Image.BILINEAR), np.float32).ravel()
    v -= v.mean()
    nrm = np.linalg.norm(v)
    return v / nrm if nrm else None


@lru_cache(maxsize=1)
def _references() -> list[tuple[str, np.ndarray, tuple | None]]:
    from PIL import ImageFont
    refs = []
    for path in _fonts():
        try:
            font = ImageFont.truetype(str(path), 96)
        except OSError:
            continue
        missing = {_draw(font, c).tobytes() for c in ('\ue000', '\U0010fffd')}   # how this font draws «no glyph»
        asc, desc = font.getmetrics()                 # the line box of the reference text (drawn at y = 10)
        for ch in CANDIDATES:
            a = _draw(font, ch)
            if not a.any() or a.tobytes() in missing:
                continue                              # the font has no such character (.notdef box)
            v = shape(a)
            if v is not None:
                refs.append((ch, v, _place(a, 10, 10 + asc + desc)))
    return refs


def _draw(font, ch: str) -> np.ndarray:
    from PIL import Image, ImageDraw
    img = Image.new('L', (160, 160), 0)
    ImageDraw.Draw(img).text((30, 10), ch, fill=255, font=font)
    return np.asarray(img) > 127


def available() -> bool:
    return bool(_fonts())


def classify(png: Path, top: int = 3, line_box: bool = True) -> list[list] | None:
    """[[char, score], …] best first (score = best correlation over the reference fonts, less a cost for sitting
    elsewhere in the line when the image is the glyph's line box), or None (no fonts/ink)."""
    refs = _references()
    if not refs:
        return None
    from PIL import Image
    a = np.asarray(Image.open(png).convert('L'), np.float32)
    ink = a < 128
    v = shape(ink)
    if v is None:
        return None
    pos = _place(ink, 0, ink.shape[0]) if line_box else None      # the crop IS the glyph's line box (PDF char box)
    best: dict[str, float] = {}
    for ch, r, rp in refs:
        s = float(v @ r)
        if pos and rp:
            s -= POSITION_WEIGHT * (abs(pos[0] - rp[0]) + abs(pos[1] - rp[1]))
        if s > best.get(ch, -1.0):
            best[ch] = s
    return [[c, round(s, 3)] for c, s in sorted(best.items(), key=lambda kv: -kv[1])[:top]]
