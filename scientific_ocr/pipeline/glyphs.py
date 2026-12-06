"""Stage (page): SYMBOL-FONT GLYPHS — letters a born-digital PDF draws with a symbol font whose codes are not the
characters printed. Typical: Greek letters inside English text («α-helix», «(α1→4) linkage») set in a «Pi» font
that draws α for the code \\x01 and → for 'n'. Marker reads such books from the PDF's text layer, so it writes
«*-* helix», «( 1n4)» or nothing — a silent loss that every engine agreeing on the rest of the sentence hides.

Evidence and hint (core rule: a hint needs a check):
  * hint     the PDF's own text layer says WHERE: a glyph in a symbol font (name: «…Pi…», Symbol, Math, Greek,
             Dingbats) whose code is plain ASCII, or a control / private-use / replacement code in any font
             (adapters.pdf.symbol_text). Its position is exact.
  * check    the glyph's own pixels on a few pages: a one-character OCR (psm 10) and a shape comparison; when they
             read the code itself (a Times digit «4» read as «4») the hint is cleared for that glyph (identity).
A glyph is settled AUTOMATICALLY by evidence alone (see proposal): a standard glyph name («alpha», «uni0394»), or
its pixels — its shape compared with reference characters (adapters.glyph_shapes) and a one-character OCR agree, or
the shape alone is unanimous and sure on several pages (→, ×, −, °, which OCR has no model for). The
reviewer decides the rest ONCE per glyph (font + glyph name) for the whole book, and may override an automatic one (event glyph_map; Κανόνες → Σύμβολα): from then
on every occurrence is repaired in the machine text and in the engines' readings (the original stays in
candidate['text_raw']). Until then, a segment holding an undecided glyph is a REQUIRED review (GLYPH_UNMAPPED,
source crop shown): text was lost, whatever the book's engine policy. A decided glyph that cannot be placed in the
reading (its neighbours were read differently) is required as well.

Repair: the glyph's neighbours in the text layer (left and right context, other glyphs already replaced) are found
in the engine text; whatever the engine wrote between them («*-*», «n», nothing) becomes the glyph's character.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import unicodedata
import uuid
from collections import Counter

from ..core.model import origin
from ..core.reasons import flag

_PI_FONT = re.compile(r'Pi(?=[A-Z0-9_-]|$)')
_SYMBOL_FONT = re.compile(r'symbol|dingbat|greek|math', re.I)
PLACEHOLDER = '￼'
VOTES = 6                          # one-character OCR readings per glyph (from different pages) for the proposal
CONTEXTS = (16, 10, 6, 4)          # context lengths tried, longest first; the match must be unique
CACHE_VERSION = 'glyph-v5'
VOTE_VERSION = 'vote-v5'          # Greek model first, then English (measured on Lehninger's Pi fonts)
TEXT_KINDS_SKIP = {'figure', 'molecular_structure', 'chart', 'table'}


def suspicious(font: str, c: str) -> bool:
    if not c or c.isspace():
        return False
    o = ord(c)
    if o < 32 or 0xE000 <= o <= 0xF8FF or c == '�':
        return True
    return o < 128 and bool(_PI_FONT.search(font) or _SYMBOL_FONT.search(font))


def key(font: str, code: str, name: str | None = None) -> str:
    """A glyph of the book: its font and its NAME in the font when the PDF gives one (stable across the font's
    subsets, whose codes differ), else its code."""
    return f'{font}|/{name}' if name else f'{font}|{ord(code):04x}'


def code_label(code: str) -> str:
    """How the text layer names the code (control codes shown as \\x01)."""
    return code if code.isprintable() else f'\\x{ord(code):02x}'


def _h(*parts) -> str:
    return hashlib.sha1('|'.join(map(str, parts)).encode()).hexdigest()[:12]


# ---------------------------------------------------------------- the page's text layer (cached)
def page_layer(ctx) -> list[dict]:
    fn = getattr(ctx.imaging, 'symbol_text', None)
    if fn is None:
        return []
    f = ctx.out / 'cache' / 'glyphs' / f'p{ctx.page:04d}.json'
    k = [*origin(ctx.doc_sha, ctx.page), CACHE_VERSION]
    try:
        hit = json.loads(f.read_text())
        if hit.get('key') == k:
            return hit['blocks']
    except (OSError, ValueError):
        pass
    try:
        blocks = fn(ctx.pdf, ctx.page, suspicious)
    except Exception:                                # no text layer, unreadable PDF: no evidence
        blocks = []
    _write(f, {'key': k, 'blocks': blocks})
    return blocks


def _write(f, obj) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + f'.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False))
    tmp.replace(f)


# ---------------------------------------------------------------- one-character OCR votes (the check)
def _vote_dir(ctx, k: str):
    return ctx.out / 'cache' / 'glyphs' / 'votes' / _h(vote_key(k), VOTE_VERSION)


def _records(out, k: str) -> list[dict]:
    d = out / 'cache' / 'glyphs' / 'votes' / _h(vote_key(k), VOTE_VERSION)
    got = []
    for f in sorted(d.glob('*.json')) if d.exists() else ():
        try:
            got.append(json.loads(f.read_text()))
        except (OSError, ValueError):
            continue
    return got


def votes(out, k: str) -> list[str]:
    """The one-character OCR readings of a glyph (one per page it was checked on)."""
    return [r['read'] for r in _records(out, k) if r.get('read')]


def _normal(read: str | None) -> str | None:
    """A one-character OCR answer as a proposal: a Greek letter when there is one (accents dropped), else the answer
    when it is one character; nothing else (several letters = the neighbours were read too)."""
    if not read:
        return None
    s = ''.join(ch for ch in unicodedata.normalize('NFKD', read.strip()) if not unicodedata.combining(ch))   # µ -> μ
    s = unicodedata.normalize('NFC', s)
    greek = [ch for ch in s if 'Ͱ' <= ch <= 'Ͽ']
    if greek:
        return greek[0]
    s = s.strip(' .,;:')
    return s if len(s) == 1 else None


def _vote(ctx, g: dict, k: str) -> None:
    """Check this occurrence's pixels once (cached per glyph and page) while the glyph has fewer than VOTES: a
    one-character OCR and the shape comparison (two independent readings of the same image, cropped to the glyph's
    own box so no neighbour is in it)."""
    if ctx.quick_ocr is None and ctx.glyph_shape is None:
        return
    d = _vote_dir(ctx, k)
    f = d / f'p{ctx.page:04d}.json'
    if f.exists() or (d.exists() and len(list(d.glob('*.json'))) >= VOTES):
        return
    png = ctx.out / 'cache' / 'glyphs' / 'img' / f'{_h(k, origin(ctx.doc_sha, ctx.page)[1], g["bbox"])}.png'
    greek = latin = read = shape = None
    try:
        ctx.imaging.crop(ctx.pdf, ctx.page, g['bbox'], png, pad=0.0, zoom=8.0)
        if ctx.quick_ocr is not None:
            greek = ctx.quick_ocr(png, 'ell', psm=10)       # one character: the Greek model reads α β γ δ Δ best
            read = _normal(greek)
            if read is None or not ('\u0370' <= read <= '\u03ff'):
                latin = ctx.quick_ocr(png, 'eng', psm=10)   # not a Greek letter: what the Latin model sees
                read = _normal(latin) or read
        if ctx.glyph_shape is not None:
            shape = ctx.glyph_shape(png, 3)
    except Exception:
        pass
    _write(f, {'read': read, 'raw': [greek, latin], 'shape': shape, 'code': g['code']})


# Auto-decision (no reviewer), from the glyph's own pixels on AUTO_MIN_VOTES pages or more — two independent
# readings: the shape comparison (adapters.glyph_shapes) and a one-character OCR:
#   * shape and OCR name the same character (one class: the dashes; a Latin twin of a Greek letter), or
#   * the shape alone is sure (median score >= SHAPE_SURE, clear of the next candidate) on 2/3 of the pages: symbols
#     the OCR has no model for (→, ×, −, °), or
#   * the OCR is unanimous on >= OCR_ALONE pages on a Greek letter nothing else looks like, and the shape is sure of
#     nothing else.
# Never a plain ASCII letter or digit: a symbol font draws what text fonts cannot (θ is not «0»); that answer, and
# anything else, stays a proposal for the reviewer (one decision per glyph for the whole book).
AUTO_MIN_VOTES = 3
OCR_ALONE = 4
SHAPE_SURE = 0.78
SHAPE_MARGIN = 0.08
SHAPE_AGREE = 0.45          # a shape this close is enough when the OCR names the same character
SAFE_OCR = set('αβγδεζηθλμξπσςφψωΓΔΘΛΞΠΣΨΩ')     # not: ο χ ι τ ρ κ ν υ (Latin/symbol twins), capitals like Latin
_DASHES = set('-‐‑–—−')
_TWINS = dict(zip('ypvkowuitxXPBEHKMNTZAIOϕϵϑ', 'γρνκοωυιτχΧΡΒΕΗΚΜΝΤΖΑΙΟφεθ'))


def _klass(ch: str | None) -> str | None:
    """One class for characters that are the same thing in print: the dashes (a Pi font's dash is the minus)."""
    return '−' if ch in _DASHES else ch


def _greekish(ch: str | None) -> str | None:
    """A shape read as the Latin twin of a Greek letter, inside a symbol font: the Greek letter."""
    return _TWINS.get(ch, ch)


PRIVATE_NAME = re.compile(r'[A-Za-z]{1,3}\d{3,}')   # a font family's own glyph numbering («H9252»): one glyph
                                                     # in every font of the family (roman, italic, other sizes)


def vote_key(k: str) -> str:
    """Whose checks a glyph shares: a privately named glyph pools them with the same name in the family's other fonts."""
    name = k.split('|/', 1)[1] if '|/' in k else None
    return f'name:{name}' if name and PRIVATE_NAME.fullmatch(name) else k


def proposal(out, k: str, code: str) -> dict:
    """{'char', 'n', 'of', 'shape', 'shape_score', 'identity', 'auto'} of a glyph from its checked occurrences."""
    from statistics import median
    recs = _records(out, k)
    ocr = [_klass(r['read']) for r in recs if r.get('read')]
    shp = [(_klass(_greekish(r['shape'][0][0])), r['shape'][0][1],
            r['shape'][0][1] - (r['shape'][1][1] if len(r['shape']) > 1 else 0)) for r in recs if r.get('shape')]
    o_ch, o_n = Counter(ocr).most_common(1)[0] if ocr else (None, 0)
    s_ch, s_n = Counter(c for c, _, _ in shp).most_common(1)[0] if shp else (None, 0)
    mine = [(sc, mg) for c, sc, mg in shp if c == s_ch]
    s_med = round(median(sc for sc, _ in mine), 3) if mine else 0.0
    m_med = median(mg for _, mg in mine) if mine else 0.0
    others_sure = any(sc >= SHAPE_SURE for c, sc, _ in shp if c != s_ch)
    agree = s_ch is not None and s_ch == o_ch and s_n >= AUTO_MIN_VOTES and o_n * 2 > len(ocr) \
        and min(sc for sc, _ in mine) >= SHAPE_AGREE
    sure = s_ch is not None and s_n >= AUTO_MIN_VOTES and s_n * 3 >= 2 * len(shp) and s_med >= SHAPE_SURE \
        and m_med >= SHAPE_MARGIN and not others_sure
    # the shape contradicts a lone OCR when it is sure of something else, or sees a symbol (a dash, an arrow) at all
    contradicts = s_ch != o_ch and (s_med >= SHAPE_SURE or (s_ch is not None and not s_ch.isalpha()))
    ocr_alone = o_ch in SAFE_OCR and o_n == len(ocr) >= OCR_ALONE and not contradicts
    char = s_ch if (sure or agree) else o_ch if ocr_alone else (s_ch if s_med >= SHAPE_AGREE else o_ch) or o_ch
    identity = char == code and (agree or sure or (o_n >= 2 and o_n * 2 > len(ocr)))
    plain = char is not None and char.isascii() and char.isalnum()       # never an automatic «0» for θ
    return {'char': char, 'n': o_n, 'of': len(ocr), 'shape': s_ch, 'shape_score': s_med, 'shape_n': s_n,
            'shape_of': len(shp), 'identity': identity,
            'auto': bool(agree or sure or ocr_alone) and not identity and not plain}


_GREEK = ('alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon '
          'phi chi psi omega').split()
STANDARD_NAMES = {**{n: chr(0x3b1 + i + (i >= 17)) for i, n in enumerate(_GREEK)},
                  **{n.capitalize(): chr(0x391 + i + (i >= 17)) for i, n in enumerate(_GREEK)},
                  'sigma1': 'ς', 'theta1': 'ϑ', 'phi1': 'ϕ', 'omega1': 'ϖ', 'Upsilon1': 'ϒ',
                  'arrowright': '→', 'arrowleft': '←', 'arrowboth': '↔', 'arrowup': '↑', 'arrowdown': '↓',
                  'arrowdblright': '⇒', 'arrowdblboth': '⇔', 'minus': '−', 'plusminus': '±', 'multiply': '×',
                  'divide': '÷', 'degree': '°', 'minute': '′', 'second': '″', 'prime': '′', 'lessequal': '≤',
                  'greaterequal': '≥', 'notequal': '≠', 'approxequal': '≈', 'infinity': '∞', 'bullet': '•',
                  'periodcentered': '·', 'dotmath': '⋅', 'partialdiff': '∂', 'integral': '∫', 'radical': '√',
                  'summation': '∑', 'product': '∏', 'proportional': '∝', 'equivalence': '≡', 'element': '∈',
                  'angstrom': 'Å', 'Aring': 'Å', 'micro': 'μ', 'endash': '–', 'emdash': '—', 'similar': '∼',
                  'congruent': '≅', 'perpendicular': '⊥', 'therefore': '∴', 'nabla': '∇', 'dagger': '†',
                  'daggerdbl': '‡', 'section': '§', 'paragraph': '¶', 'harpoonrightleft': '⇌'}


def standard_char(name: str | None) -> str | None:
    """The character a STANDARD glyph name says (Adobe Glyph List conventions: «alpha», «arrowright», «uni03B1»,
    «u1D6FC»). Only a non-ASCII answer counts: a symbol font that names its arrow «n» says nothing."""
    if not name:
        return None
    base = name.split('.')[0]
    ch = STANDARD_NAMES.get(base)
    if ch is None and (m := re.fullmatch(r'uni([0-9A-Fa-f]{4})', base) or re.fullmatch(r'u([0-9A-Fa-f]{4,6})', base)):
        try:
            ch = chr(int(m.group(1), 16))
        except ValueError:
            ch = None
    return ch if ch and ord(ch) >= 128 and ch.isprintable() else None


def automatic(p: dict, code: str, name: str | None = None) -> str | None:
    """The character a glyph gets without a decision, from evidence alone: a standard glyph name, its code (its
    pixels read as it: identity), or a unanimous one-character reading of an unmistakable letter/symbol; else None."""
    return standard_char(name) or (code if p.get('identity') else p['char'] if p.get('auto') else None)


# ---------------------------------------------------------------- repair
def _pat(s: str) -> str:
    out, prev_space = [], False
    for ch in s:
        if ch.isspace():
            if not prev_space:
                out.append(r'\s*')
            prev_space = True
            continue
        prev_space = False
        out.append(re.escape(ch))
    return r'(?:[*_]{1,2}|-\s*|\s+)?'.join(out)   # emphasis marks, a line-end hyphen or a stray space between them


@functools.lru_cache(maxsize=65536)
def _context_rx(L: str, R: str) -> re.Pattern:
    """The glyph's neighbours as a pattern (compiled once: the same contexts recur on every rebuild)."""
    return re.compile((_pat(L) if L else '') + r'(\s*.{0,6}?\s*)' + (_pat(R) if R else ''), re.S)


AMBIGUOUS_MARGIN = 0.15     # several places fit the neighbours: the one at the glyph's relative place wins by this


def _by_position(ms: list, where: float, length: int):
    """Of several places with the same neighbours (a phrase repeated in the paragraph: «Keq ≫ 1, ΔG …» twice),
    the one at the glyph's relative position in the text layer — only when it is clearly the nearest."""
    if len(ms) < 2 or not length:
        return None
    d = sorted(((abs(m.start(1) / length - where), i) for i, m in enumerate(ms)))
    return ms[d[0][1]] if d[1][0] - d[0][0] >= AMBIGUOUS_MARGIN else None


_MARKUP = re.compile(r'<[^<>]{1,40}>|\*+|\\[,;!: ]|[$]')     # tags, emphasis, LaTeX spacing, formula marks


def _plain_view(text: str) -> tuple[str, list[int]]:
    """The text without the engine's styling and markup (HTML tags <sup>/<b>…, Markdown emphasis, $ of formulas,
    LaTeX spacing), and for each of its characters the position it has in the text. The glyph's neighbours are
    found in this view — the PDF's text layer has no markup — and the change is made at the mapped place
    («-*G*<sup>1</sup>» against the layer's «￼G1»)."""
    out, pos, i = [], [], 0
    for m in _MARKUP.finditer(text):
        for j in range(i, m.start()):
            out.append(text[j]); pos.append(j)
        i = m.end()
    for j in range(i, len(text)):
        out.append(text[j]); pos.append(j)
    return ''.join(out), pos


def _place_by_alignment(text: str, layer: str, runs: list[tuple[int, int, str]]) -> tuple[str, int]:
    """Second pass for glyphs whose neighbours are other glyphs or too short («ΔG° = ΔH − TΔS»): the text layer
    (decided glyphs filled in, the runs still to place as placeholders) is aligned character by character with the
    engine's plain text; a run that falls in a stretch where the layer has ONLY glyphs and spaces takes the place of
    whatever the engine has there (nothing, «-», «*-*»…). Anything less clear stays unplaced (reviewed)."""
    from difflib import SequenceMatcher
    marked = list(layer)
    for fa, fz, _ in runs:
        marked[fa:fz] = [PLACEHOLDER] * (fz - fa)
    marked = ''.join(marked)
    plain, pos = _plain_view(text)
    want = {fa: (fz, val) for fa, fz, val in runs}
    edits, placed = [], set()
    for op, i1, i2, j1, j2 in SequenceMatcher(None, marked, plain, autojunk=False).get_opcodes():
        if op not in ('replace', 'delete'):
            continue
        seg = marked[i1:i2]
        if PLACEHOLDER not in seg or seg.replace(PLACEHOLDER, '').strip():
            continue                                   # the layer has more than glyphs here: not clear enough
        starts = [fa for fa in want if i1 <= fa < i2]
        if not starts or any(want[fa][0] > i2 for fa in starts):
            continue
        out, k = [], i1
        for fa in sorted(starts):
            out.append(seg[k - i1:fa - i1])
            out.append(want[fa][1])
            k = want[fa][0]
        out.append(seg[k - i1:])
        o0 = pos[j1] if j1 < len(pos) else len(text)
        o1 = pos[j2 - 1] + 1 if j2 > j1 else o0
        if j2 == j1 and j1 > 0:                        # an insertion: right after the previous character
            o0 = o1 = pos[j1 - 1] + 1
        edits.append((o0, o1, ''.join(out).replace(PLACEHOLDER, '')))
        placed |= set(starts)
    for o0, o1, new in sorted(edits, reverse=True):
        text = text[:o0] + new + text[o1:]
    return text, sum(want[fa][0] - fa for fa in want if fa not in placed)


def _groups(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in re.finditer(PLACEHOLDER + '+', text)]


def repair(engine_text: str, layer_text: str, chars: list[str | None]) -> tuple[str, int]:
    """Put the glyphs' characters into the engine's text. `chars`: per placeholder of `layer_text`, the decided
    character (None = undecided: left alone). Returns (text, glyphs that could not be placed)."""
    filled, k = [], 0
    for ch in layer_text:
        if ch == PLACEHOLDER:
            filled.append(chars[k] if chars[k] is not None else PLACEHOLDER)
            k += 1
        else:
            filled.append(ch)
    # positions of decided glyph runs in the layer text with every decided glyph filled in
    layer = ''.join(filled)
    text, missed, idx, runs = engine_text, 0, 0, []
    for a, z in _groups(layer_text):
        val = chars[idx:idx + z - a]
        idx += z - a
        if all(v is not None for v in val):
            runs.append((a, z, ''.join(val)))
    offset, left_over = 0, []
    for a, z, val in runs:
        fa = a + offset
        offset += len(val) - (z - a)
        fz = fa + len(val)
        left = layer[:fa].split(PLACEHOLDER)[-1]       # earlier glyphs are already in the text: part of the context
        right = layer_text[z:].split(PLACEHOLDER)[0]   # later ones are not yet: the context stops at them
        sp_l, sp_r = left[-1:].isspace(), right[:1].isspace()
        placed = False
        plain, pos = _plain_view(text)                 # the engine's styling and markup are not in the text layer
        for n in CONTEXTS:
            L, R = _plain_view(left)[0][-n:].strip(), _plain_view(right)[0][:n].strip()
            if len(L) + len(R) < 3:
                continue
            ms = list(_context_rx(L, R).finditer(plain))
            m = ms[0] if len(ms) == 1 else _by_position(ms, fa / max(len(layer), 1), len(plain))
            if m is not None:                         # the engine's text between the neighbours is replaced
                s0, s1 = m.span(1)
                o0 = pos[s0] if s0 < len(pos) else len(text)
                o1 = pos[s1 - 1] + 1 if s1 > s0 else o0
                if s1 == s0 and s0 > 0:               # an insertion goes right after the previous character, before
                    o0 = o1 = pos[s0 - 1] + 1         # any markup that opens the next word («Δ***G***», not «***Δ G»)
                while s1 > s0 and o0 > 0 and o1 < len(text) and text[o0 - 1] == text[o1] == '*':
                    o0, o1 = o0 - 1, o1 + 1               # emphasis wrapping only the junk («*-*») goes with it
                if '*' in text[o0:o1]:                    # a loss mark tangled with emphasis («*-* »): all of it
                    while o0 > 0 and text[o0 - 1] == '*':
                        o0 -= 1
                put = (' ' if sp_l and L else '') + val + (' ' if sp_r and R else '')
                text = text[:o0] + put + text[o1:]
                placed = True
                break
        if not placed:
            left_over.append((fa, fz, val))
    if left_over:                                      # what the neighbours could not place: the whole alignment
        text, missed = _place_by_alignment(text, layer, left_over)
    return text, missed


# ---------------------------------------------------------------- the page stage
def _inside(bbox, box, tol: float = 1.0) -> bool:
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    return box[0] - tol <= cx <= box[2] + tol and box[1] - tol <= cy <= box[3] + tol


def apply(ctx, seq: list[dict]) -> None:
    """Mutates the page's segments: decided glyphs repaired in the machine text and the engines' readings,
    undecided ones flagged (module doc); every text segment with glyphs records them in blk['glyphs']."""
    layer = page_layer(ctx)
    if not layer:
        return
    decided = getattr(ctx, 'glyph_map', None) or {}
    first_of_key: set = set()
    for lb in layer:
        for g in lb['glyphs']:
            g['key'] = key(g['font'], g['code'], g.get('name'))
            if g['key'] not in first_of_key:          # the check: OCR of the glyph's own pixels (a few pages)
                first_of_key.add(g['key'])
                _vote(ctx, g, g['key'])
    auto = {}
    for k in first_of_key:
        g0 = next(g for lb in layer for g in lb['glyphs'] if g['key'] == k)
        auto[k] = automatic(proposal(ctx.out, k, g0['code']), g0['code'], g0.get('name'))
    for b in seq:
        ch = b.get('chosen') or {}
        if ch.get('type') != 'text' or b['kind'] in TEXT_KINDS_SKIP:
            continue
        box = (b.get('geometry') or {}).get('bbox')
        if not box:
            continue
        mine = [(lb, g) for lb in layer for g in lb['glyphs'] if _inside(g['bbox'], box)]
        if not mine:
            continue
        records, undecided = [], 0
        for lb, g in mine:
            val = decided.get(g['key'])
            if val is None:
                val = auto.get(g['key'])               # the check alone settles it (see proposal)
            records.append({'key': g['key'], 'font': g['font'], 'code': code_label(g['code']), 'name': g.get('name'), 'bbox': g['bbox'],
                            'char': val, 'auto': val is not None and g['key'] not in decided})
            undecided += val is None
        b['glyphs'] = records
        missed = 0
        for lb in {id(lb): lb for lb, _ in mine}.values():
            chars = []
            for g in lb['glyphs']:
                v = decided.get(g['key'])
                if v is None:
                    v = auto.get(g['key'])
                chars.append(v if _inside(g['bbox'], box) else None)
            if not any(v is not None for v in chars):
                continue
            text, m = repair(b['chosen']['text'], lb['text'], chars)
            missed += m
            if text != b['chosen']['text']:
                b['chosen'] = {**b['chosen'], 'text': text,
                               'provenance': (b['chosen'].get('provenance') or '') + ' + symbol glyphs'}
            for c in b.get('candidates') or ():
                if c.get('engine') == 'marker' and c.get('text'):
                    t2, _ = repair(c['text'], lb['text'], chars)
                    if t2 != c['text']:
                        c.setdefault('text_raw', c['text'])
                        c['text'] = t2
        if undecided or missed:
            flag(b, 'GLYPH_UNMAPPED', undecided=undecided, unplaced=missed,
                 glyphs=sorted({r['key'] for r in records if r['char'] is None}))
        elif any(r['char'] is not None for r in records):
            flag(b, 'GLYPH_MAPPED')


# ---------------------------------------------------------------- the book's table (Κανόνες → Σύμβολα)
def summary(out, blocks: list[dict], decided: dict, crop) -> list[dict]:
    """One row per glyph (font + code) of the book's text: where it is, how often, the decision, the proposal and a
    few pictures of it. `crop(page, bbox, name)` -> crop record (the glyph's image, from the original page)."""
    rows: dict[str, dict] = {}
    for b in blocks:
        for r in b.get('glyphs') or ():
            row = rows.setdefault(r['key'], {'key': r['key'], 'font': r['font'], 'code': r['code'], 'name': r.get('name'), 'count': 0,
                                             'pages': [], 'examples': [], 'segments': 0})
            row['count'] += 1
            if b['page'] not in row['pages']:
                row['pages'].append(b['page'])
                if len(row['examples']) < 6:
                    try:
                        rec = crop(b['page'], r['bbox'], 'glyph_' + _h(r['key'], b['page'], r['bbox']))
                    except Exception:
                        rec = None
                    row['examples'].append({'page': b['page'], 'block': b['id'], 'crop': rec and rec.get('path')})
            row['segments'] += 1
    out_rows = []
    for k, row in rows.items():
        code = row['code'] if not row['code'].startswith('\\x') else chr(int(row['code'][2:], 16))
        row['proposal'] = proposal(out, k, code)
        row['automatic'] = automatic(row['proposal'], code, row.get('name'))
        row['char'] = decided.get(k)
        row['pages'] = sorted(row['pages'])
        out_rows.append(row)
    return sorted(out_rows, key=lambda r: (r['char'] is not None or r['automatic'] is not None, -r['count']))


# ---------------------------------------------------------------- without a text layer (scans): the second reading
# An OCR engine may drop a Greek letter inside Latin text («-helix», «G» for «ΔG») or leave a mark of the loss
# («*-*»). Independent evidence of the letter: the OTHER engine read the same word WITH it — the two readings differ
# by Greek letters only (nothing else in the word changes). Then the letter is restored (the engine's original stays in
# candidate['text_raw']); a loss mark nothing explains stays a required review (GLYPH_UNMAPPED).
_GREEK_CH = re.compile('[Ͱ-Ͽ]')
LOSS_MARK = re.compile(r'\*-\*')
SECOND_ENGINES = ('docling', 'tesseract')


def _bare(tok: str) -> str:
    return LOSS_MARK.sub('', _GREEK_CH.sub('', tok)).strip('*_')


def restore_from_second_reading(text: str, second: str) -> tuple[str, int]:
    """(text with the Greek letters the second reading proves, how many words were restored)."""
    from difflib import SequenceMatcher
    a = [(m.group(0), m.start(), m.end()) for m in re.finditer(r'\S+', text)]
    b = [m.group(0) for m in re.finditer(r'\S+', second or '')]
    if not a or not b:
        return text, 0
    key = lambda t: _bare(t).lower()
    edits = []                                     # (start, end, new) on `text`
    sm = SequenceMatcher(None, [key(t) for t, _, _ in a], [key(t) for t in b], autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == 'equal':
            for i, j in zip(range(i1, i2), range(j1, j2)):
                t, d = a[i][0], b[j]
                if _GREEK_CH.search(d) and not _GREEK_CH.search(t) and _bare(d) == _bare(t) \
                        and _GREEK_CH.sub('', d) == LOSS_MARK.sub('', t).replace('*', ''):
                    edits.append((a[i][1], a[i][2], d))
        elif op == 'insert' and i1 > 0 and all(_GREEK_CH.fullmatch(x) or re.fullmatch('[Ͱ-Ͽ]{1,3}', x) for x in b[j1:j2]):
            nxt = a[i1] if i1 < len(a) else None          # a lone Greek letter it dropped (and its loss mark)
            if nxt and nxt[0].startswith('*-*'):
                edits.append((a[i1 - 1][2], nxt[1] + 3, ' ' + ' '.join(b[j1:j2]) + ' '))
            else:
                edits.append((a[i1 - 1][2], a[i1 - 1][2], ' ' + ' '.join(b[j1:j2])))
    for s, e, new in sorted(edits, reverse=True):
        text = text[:s] + new + text[e:]
    return text, len(edits)


def second_reading(seq: list[dict]) -> None:
    """Mutates the page's text segments (module section above)."""
    for b in seq:
        ch = b.get('chosen') or {}
        if ch.get('type') != 'text' or b['kind'] in TEXT_KINDS_SKIP or not ch.get('text'):
            continue
        other = next((c.get('text_raw') or c.get('text') for c in b.get('candidates') or ()
                      if c.get('engine') in SECOND_ENGINES and c.get('text')), None)
        text, n = restore_from_second_reading(ch['text'], other) if other else (ch['text'], 0)
        if n:
            b['chosen'] = {**ch, 'text': text, 'provenance': (ch.get('provenance') or '') + ' + Greek letters of the second reading'}
            for c in b.get('candidates') or ():
                if c.get('engine') == 'marker' and c.get('text'):
                    t2, m = restore_from_second_reading(c['text'], other)
                    if m:
                        c.setdefault('text_raw', c['text'])
                        c['text'] = t2
            flag(b, 'GREEK_RESTORED', words=n)
        if LOSS_MARK.search(b['chosen']['text']) and 'GLYPH_UNMAPPED' not in b['reasons']:
            flag(b, 'GLYPH_UNMAPPED', loss_mark=True)
