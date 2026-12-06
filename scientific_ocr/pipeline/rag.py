"""Stage (publish): the RAG serialisation — the reading model (pipeline.reading) shaped for retrieval by a
TEXT-ONLY LLM agent, under the book's output profile (core.profiles; the profile's exclusions are already in the
canonical model: pipeline.profile).

Two outputs from one list of UNITS (heading | text | equation | table | caption):
  markdown(c, profile)  minimal Markdown: '#' headings down to the profile's depth — EVERY title the engines read
                        stays a heading, a deeper one is flattened to the profile's depth (H4-H6 -> H3) — paragraphs, '- ' lists, Markdown tables, $…$/$$…$$ formulas, captions as
                        «Εικόνα 1-4: …» paragraphs. No HTML, no images, no emphasis, no ids, no page numbers.
  chunks(c, profile)    structure-aligned chunks (a heading always opens a new chunk; long sections split at
                        paragraph, then sentence, boundaries; tiny tails merge back), each prefixed by its real
                        heading path. Metadata: breadcrumb, pages (for citation), content types, figure labels,
                        key terms (the book's own bold terms).
What a text-only reader cannot use never appears: pictures (their captions stay), untranscribed crops (the
profile made them reviewable as TEXT_ONLY_LOSS; what the reviewer kept as an image is listed by omissions()).
A picture's caption (the picture itself never travels) goes to the END OF ITS SECTION, right before the next
title, so it never interrupts the text; a table's or an equation's caption stays with it. Trailing credit notes of captions are dropped (the
profile's caption_credits hints). Unicode is NFC; soft hyphens and line-break hyphens are repaired; the words
are the book's own (nothing is rephrased).
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from ..core.model import in_reader_output
from ..core.text import MATH_SPAN, MAX_TERM_WORDS, emphasis_terms, strip_emphasis
from . import glossary, reading, tables

_BR = re.compile(r'<br\s*/?>', re.I)
_TABLE = re.compile(r'<table\b.*?</table>', re.I | re.S)
_SUP = re.compile(r'<sup>(.*?)</sup>', re.I | re.S)
_SUB = re.compile(r'<sub>(.*?)</sub>', re.I | re.S)
_EMPH_FORMULA = re.compile(r'\*{1,2}((?<!\\)\$[^$\n]+?(?<!\\)\$)\*{1,2}')
_LINE_HYPHEN = re.compile(r'(\w)[-‐]\n(\w)')
_HEADING_MARKS = re.compile(r'^#+\s*')
_SENTENCE_END = re.compile(r'(?<=[.;!?·…])\s+(?=[«"(\[]?[A-ZΑ-ΩΆΈΉΊΌΎΏ0-9])')
# headings that label a box or element (pipeline.sections: «Ερώτηση 1-2», a box's sub-heading) are not sections:
# they stay headings in the output but never close a section (picture captions) or rank in the heading path
BOX_LABEL_SOURCES = reading.BOX_LABEL_SOURCES


# ---------------------------------------------------------------- text
def clean(text: str, strip: bool = True) -> tuple[str, list[str]]:
    """(plain text, bold terms). Formula spans are kept verbatim; HTML emphasis and Markdown emphasis removed;
    <sup>/<sub> become LaTeX scripts; NFC; soft hyphens and hyphenated line breaks repaired."""
    terms: list[str] = []
    out = []
    # an HTML table INSIDE a text (an engine read a table into a paragraph): a Markdown table, never raw HTML
    text = _TABLE.sub(lambda m: '\n' + table_text(m.group(0)) + '\n', text or '')
    text = _EMPH_FORMULA.sub(r'\1', text or '') if strip else text     # «2*$^{n}$*»: a formula in italics
    for i, part in enumerate(MATH_SPAN.split(unicodedata.normalize('NFC', text or ''))):
        if i % 2:
            out.append(part)
            continue
        x = part.replace('­', '')
        x = _BR.sub('\n', x)
        x = _SUP.sub(lambda m: f'$^{{{m.group(1).strip()}}}$', x)
        x = _SUB.sub(lambda m: f'$_{{{m.group(1).strip()}}}$', x)
        terms += emphasis_terms(x)
        if strip:
            x = strip_emphasis(x)                         # core.text: one definition of "styling"
        x = _LINE_HYPHEN.sub(lambda m: m.group(1) + m.group(2) if m.group(2).islower() else m.group(0), x)
        out.append(x)
    s = ''.join(out)
    if strip:
        s = plain_scripts(s)
    s = '\n'.join(' '.join(ln.split()) for ln in s.split('\n'))
    s = re.sub(r'\n{3,}', '\n\n', s).strip()
    return s, list(dict.fromkeys(terms))


# ---------------------------------------------------------------- scripts of a word, written plainly
# A word with sub/superscripts (a formula «Fe2+», «H2O», «CO2», a symbol «Kd», «Mr», «P50», a footnote mark
# «(human)†») is written as its characters side by side: what a text-only reader expects, and what the book's own
# readers say. A POWER stays LaTeX: a numeric exponent of a number or of a single-letter variable («10$^{-3}$»,
# «x$^{2}$», «e$^{-1}$») changes the meaning if flattened. Display formulas and real expressions are never touched.
_MINUS_POWER = re.compile(r'(\d+(?:[.,]\d+)?)\s*[−-]\$\^\{?(\d{1,3})\}?\$')   # the minus read outside the script
_DISPLAY_MATH = re.compile(r'(?<!\\)\$\$(.+?)(?<!\\)\$\$', re.S)
_INLINE_MATH = re.compile(r'(?<![\\$])\$(?!\$)([^$\n]+?)(?<!\\)\$(?!\$)')
_WRAP = re.compile(r'\\(?:mathrm|text|textrm|mathit|textit|mathbf|textbf|operatorname)\s*\{')
_SCRIPT_TOKEN = re.compile(r"(?:[A-Za-z0-9()\[\]·.+\-−′'†‡§*\u0370-\u03ff°ℓħÅ]|[_^](?:\{[^{}]{1,10}\}|[A-Za-z0-9+\-−′'†‡§*°\u0370-\u03ff]))+")
_ONE_SCRIPT = re.compile(r'([_^])(?:\{([^{}]{1,10})\}|(.))')
_EXPONENT = re.compile(r'[\-−+]?(?:\d+(?:[.,]\d+)?|[a-z])')     # 2, -3, 1.5, x, -x … (not a charge «2+», not «d»)
_EXPONENT_LETTERS = set('xyzntkab')
_USUAL_EXPONENT = re.compile(r'[\-−]?(?:[1-4]|[a-z])|1/2|½')


_GREEK_NAMES = ('alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau '
                'upsilon phi chi psi omega').split()
_TEX_CHARS = {**{n: chr(0x3b1 + i + (1 if i >= 17 else 0)) for i, n in enumerate(_GREEK_NAMES)},
              **{n.capitalize(): chr(0x391 + i + (1 if i >= 17 else 0)) for i, n in enumerate(_GREEK_NAMES)},
              'varepsilon': 'ε', 'vartheta': 'ϑ', 'varphi': 'φ', 'varsigma': 'ς', 'varrho': 'ρ',
              'circ': '°', 'degree': '°', 'prime': '′', 'cdot': '·', 'pm': '±', 'mp': '∓', 'times': '×',
              'rightarrow': '→', 'to': '→', 'leftarrow': '←', 'leftrightarrow': '↔', 'rightleftharpoons': '⇌',
              'infty': '∞', 'ell': 'ℓ', 'hbar': 'ħ', 'AA': 'Å', 'angstrom': 'Å'}
_GREEK_CMD = re.compile(r'\\(' + '|'.join(n for n in _TEX_CHARS if n.lower().rstrip('s') in _GREEK_NAMES
                                           or n.startswith('var')) + r')(?![A-Za-z])\s*')
_TEX_CMD = re.compile(r'\\([A-Za-z]+)(?![A-Za-z])\s*')


def _tex_chars(x: str) -> str:
    """\\Delta G -> ΔG: named letters and simple symbols as their characters (other commands stay)."""
    return _TEX_CMD.sub(lambda m: _TEX_CHARS.get(m.group(1), m.group(0)), x)


def _unwrap(x: str) -> str:
    """\\mathrm{H_{3}PO_{4}} -> H_{3}PO_{4} (balanced braces)."""
    while (m := _WRAP.search(x)):
        depth, i = 1, m.end()
        while i < len(x) and depth:
            depth += {'{': 1, '}': -1}.get(x[i], 0)
            i += 1
        if depth:
            break
        x = x[:m.start()] + x[m.end():i - 1] + x[i:]
    return x


def _plain_token(inner: str, before: str) -> str | None:
    """The juxtaposed form of an inline formula that is a word with scripts, or None (keep the LaTeX)."""
    x = _unwrap(inner.replace('\\,', '').replace('\\ ', ''))
    named = _tex_chars(x)
    x = named.replace(' ', '')
    if not x or '\\' in x or not _SCRIPT_TOKEN.fullmatch(x):
        return None
    if '_' not in x and '^' not in x and named == _unwrap(inner):
        return None                                    # a plain formula with nothing to write differently
    if x[0] in '_^':                                   # only a script: it belongs to the word right before it
        prev = re.search(r'[\w)\]]+$', before or '')
        if not prev:                                   # attached to nothing: a small-capital label («the $^{D}$
            val = _ONE_SCRIPT.sub(lambda m: m.group(2) if m.group(2) is not None else m.group(3), x)   # isomer»)
            return val if val.isalpha() else None
        base = prev.group(0)
    else:
        base = re.split(r'[_^]', x, 1)[0]
    for m in _ONE_SCRIPT.finditer(x):
        val = m.group(2) if m.group(2) is not None else m.group(3)
        # A POWER: a number with an exponent (10^-14, 2^n), or one lowercase letter (a Greek one too) with an
        # exponent of the usual kind (x², r³, s⁻¹, πr²). Anything else is a label written beside its letter: the
        # subscripts an engine reads as superscripts (cytochrome b6, V0, N5, Ka, P50, ΔG1, ΔG°′).
        number = re.fullmatch(r'[\d.,]+', base) and _EXPONENT.fullmatch(val or '') \
            and (not val[-1:].isalpha() or val[-1] in _EXPONENT_LETTERS)
        letter = re.search(r'[a-z\u03b1-\u03c9]$', base) and len(re.sub(r'[\u0370-\u03ff]', '', base)) <= 1 \
            and base[:1] not in 'Δ∆' and _USUAL_EXPONENT.fullmatch(val or '')
        if m.group(1) == '^' and (number or letter):
            return None                                # a power: 10^-3, x^2, e^-x
    return _ONE_SCRIPT.sub(lambda m: m.group(2) if m.group(2) is not None else m.group(3), x).replace('{', '').replace('}', '')


def greek_letters(latex: str) -> str:
    """Every named Greek letter of a formula as the letter itself (\\Delta G -> ΔG, \\alpha -> α): the book's notation;
    KaTeX and any reader take the character. The rest of the LaTeX is untouched."""
    return _GREEK_CMD.sub(lambda g: _TEX_CHARS[g.group(1)], latex or '')


def plain_scripts(text: str) -> str:
    """Inline formulas that are a word with scripts, written side by side (see above); everything else verbatim."""
    def one(m):
        out = _plain_token(m.group(1), text[:m.start()])
        if out is not None:
            return out
        # a real formula stays LaTeX, but its Greek letters are the letters themselves («$ΔH = 5$»): the book's
        # notation, never «\\Delta» for a text reader
        return '$' + greek_letters(m.group(1)) + '$'
    text = _MINUS_POWER.sub(lambda m: f'${m.group(1)}^{{-{m.group(2)}}}$', text or '')   # «10−$^{14}$»: 10^-14
    out = _INLINE_MATH.sub(one, text)
    return _DISPLAY_MATH.sub(lambda m: '$$' + greek_letters(m.group(1)) + '$$', out)


def definition_text(term: str, definition: str) -> str:
    """A glossary entry as the RAG writes it: term and definition, each introduced by name (pipeline.glossary) —
    plain text, like everything the RAG writes (no Markdown styling)."""
    lt, ld = glossary.labels(f'{term} {definition}')
    return f'{lt}: {term}\n{ld}: {definition}'


def words(s: str) -> int:
    return len(re.findall(r'\w+', s))


_words = words


# ---------------------------------------------------------------- chunk size: words or tokens
# The tool that embeds the chunks limits them in TOKENS of its own model, and tokenizers differ enormously on Greek
# (measured on Alberts: an English-centric BPE spends ~6 tokens per Greek word, a multilingual one far fewer).
# Exact counts need that model's tokenizer (application.exports loads a tokenizer.json, offline); without it a
# CONSERVATIVE estimate is used and stated as such.
EST_CHARS_PER_TOKEN = {'greek': 1.2, 'latin': 3.5}     # pessimistic for an English-centric tokenizer: never too big
_GREEK = re.compile(r'[\u0370-\u03ff\u1f00-\u1fff]')
_LATIN = re.compile(r'[A-Za-z\u00c0-\u024f]')


def estimate_tokens(text: str, chars_per_token: dict | None = None) -> int:
    """Upper-bound-ish token count without a tokenizer: letters by script at their chars/token, every other
    non-space character (digits, punctuation, LaTeX) one token."""
    cpt = {**EST_CHARS_PER_TOKEN, **(chars_per_token or {})}
    g, l = len(_GREEK.findall(text)), len(_LATIN.findall(text))
    other = len(re.sub(r'\s', '', text)) - g - l
    return int(-(-g // cpt['greek']) + -(-l // cpt['latin'])) + max(other, 0)


def sizing(profile: dict, override: dict | None = None, count=None, tokenizer_label: str | None = None) -> dict:
    """The chunk size settings: the profile's (words) unless the book's RAG export settings say otherwise
    (unit 'words'|'tokens', target/max/min in that unit). `count`: a token counter (exact) for unit 'tokens'."""
    cfg = profile.get('chunk') or {}
    s = {'unit': 'words', 'target': int(cfg.get('target_words', 220)), 'max': int(cfg.get('max_words', 380)),
         'min': int(cfg.get('min_words', 40))}
    o = override or {}
    if o.get('unit') in ('words', 'tokens'):
        s['unit'] = o['unit']
        for k in ('target', 'max', 'min'):
            if isinstance(o.get(k), int) and o[k] > 0:
                s[k] = o[k]
    if s['unit'] == 'tokens':
        s['counter'] = tokenizer_label if count else 'estimate'
        s['size'] = count or (lambda t: estimate_tokens(t, o.get('chars_per_token')))
    else:
        s['size'] = words
    s['min'] = min(s['min'], s['target'])
    s['max'] = max(s['max'], s['target'])
    return s


# ---------------------------------------------------------------- tables
def table_text(html_or_text: str) -> str:
    """An engine table (HTML) as Markdown, EVERY cell kept. Spanned cells are spread over the cells they cover
    (pipeline.tables.matrix); leading rows that are one cell across the width are the table's title (a line of their
    own); the leading <th> rows are the header (a column's label joins its header cells: «Πυρήνας / Z»). With a
    header: a pipe table up to 8 columns whose body has no spanned cell, else one line per row 'Header: value; …'
    where a cell spanning columns is said once under their joined labels ('A / B: x'); without a header: 'a: b'
    for two columns, cells joined by ' | ' else."""
    if '<t' not in (html_or_text or '').lower():
        return clean(html_or_text)[0]
    g = tables.grid(html_or_text)
    if g is None:
        return clean(re.sub(r'<[^>]+>', ' ', html_or_text))[0]
    m = [[(clean(t)[0].replace('|', '/'), th) for t, th in r] for r in tables.matrix(g)]
    n_rows = len(m)
    titles = []
    while len(m) > 1 and len(m[0]) > 1 and len({t for t, _ in m[0]}) == 1 and m[0][0][0]:
        titles.append(m.pop(0)[0][0])
    nh = 0
    while nh < len(m) - 1 and all(th for _, th in m[nh]) and any(t for t, _ in m[nh]):
        nh += 1
    width = len(m[0]) if m else 0
    head = [' / '.join(dict.fromkeys(m[r][c][0] for r in range(nh) if m[r][c][0])) for c in range(width)] if nh else None
    body = [[t for t, _ in r] for r in m[nh:]]
    first_body = n_rows - len(body)                    # grid row of the first body row (titles + header above it)
    body_spans = any(r >= first_body and cs > 1 for (r, _), (_, cs) in g.span_of.items())
    if head and width <= 8 and not body_spans:
        lines = ['| ' + ' | '.join(head) + ' |', '|' + '---|' * width] + ['| ' + ' | '.join(r) + ' |' for r in body]
    elif head:
        def pairs(r):                                  # neighbouring columns with one (spanned) value: said once
            out, c = [], 0
            while c < width:
                e = c
                while e + 1 < width and r[e + 1] == r[c]:
                    e += 1
                hs = ' / '.join(dict.fromkeys(h for h in head[c:e + 1] if h))
                if r[c]:
                    out.append(f'{hs}: {r[c]}' if hs else r[c])
                c = e + 1
            return out
        lines = ['- ' + '; '.join(pairs(r)) for r in body if any(r)]
    elif width == 2:
        lines = [f'- {r[0]}: {r[1]}' if r[0] and r[1] else '- ' + (r[0] or r[1]) for r in body if r[0] or r[1]]
    else:
        lines = ['- ' + ' | '.join(x for x in r if x) for r in body if any(r)]
    return '\n'.join(titles + lines)


# ---------------------------------------------------------------- units
def _caption(cap: dict, credits: list[re.Pattern], strip: bool) -> tuple[str, list[str]]:
    text, terms = clean(cap['text'], strip)
    label = clean(cap.get('label') or '', True)[0]
    if label and text.startswith(label):
        rest = text[len(label):].lstrip(' .:—–-')
        text = f'{label}: {rest}' if rest else label
    for rx in credits:
        text = rx.sub('', text).rstrip()
    return text, terms


def _caption_above(n: dict) -> bool:
    """Every caption of a figure node is printed above its element (on its page): a table's title, mostly."""
    blocks = n.get('blocks') or []
    if not blocks or not blocks[0].get('geometry'):
        return False
    el = blocks[0]
    caps = [b for b in blocks[1:] if b.get('geometry')]
    return bool(caps) and all(c['page'] == el['page'] and c['geometry']['bbox'][3] <= el['geometry']['bbox'][1] + 2
                              for c in caps)


def _is_table(n: dict, text: str) -> bool:
    """A table by its kind OR by what the engine read: a region of any kind read as an HTML table (e.g. a «picture»
    that is a table) is written as a table — never as raw HTML in the text."""
    return n.get('kind') == 'table' or '<table' in (text or '').lower()


def units(c: dict, profile: dict, pages: set | None = None) -> list[dict]:
    """The reading model as RAG units: {'t': heading|subheading|text|list|equation|table|caption, 'text', 'level'?,
    'pages', 'ids', 'terms', 'labels'}. Pictures and untranscribed crops never appear."""
    strip = profile.get('strip_emphasis', True)
    credits = [re.compile(p, re.I) for p in profile.get('caption_credits') or ()]
    depth = int(profile.get('heading_depth') or 6)
    nodes = reading.nodes(c, pages)
    out: list[dict] = []
    held: dict[str, list[dict]] = {}       # picture id -> its caption units, waiting for the end of the section
    gl = {'in': False, 'label': ((c.get('glossary') or {}).get('label') or '')}   # inside the glossary (pipeline.glossary)

    def ids(n) -> list[str]:                      # the segments a unit comes from (views select/show them)
        return [b['id'] for b in n.get('blocks') or []]

    def pages(n) -> list[int]:
        return sorted({b['page'] for b in n.get('blocks') or []})

    def kept_terms(n) -> list[str]:
        return [t for b in n.get('blocks') or [] for t in b.get('emphasis_terms') or []]

    def flush_held(all_=True):
        for fid in list(held):
            out.extend(held.pop(fid, []))

    def put(u: dict) -> None:
        out.append(u)

    def glossary_title(n) -> None:
        """Entering the glossary: its title (the running head's; the book prints no heading) opens its section."""
        if not gl['in']:
            flush_held(all_=True)
            gl['name'] = gl['label'] or ('Γλωσσάριο' if glossary.labels(n.get('text') or '')[0] == 'Όρος' else 'Glossary')
            out.append({'t': 'heading', 'level': 1, 'text': gl['name'], 'pages': pages(n), 'ids': [], 'terms': [], 'labels': [], 'generated': True})
            gl['in'] = True

    for i, n in enumerate(nodes):
        t = n['t']
        first = (n.get('blocks') or [{}])[0]
        if first.get('glossary_letter'):                  # «Α», «Γ / C / G»: a section of the glossary
            glossary_title(n)
            title = clean(_HEADING_MARKS.sub('', n['text']), True)[0]
            if title:
                out.append({'t': 'heading', 'level': 2, 'text': title, 'pages': pages(n), 'ids': ids(n), 'terms': [], 'labels': []})
            continue
        if t == 'para' and any(b.get('glossary') for b in n.get('blocks') or []):
            glossary_title(n)
            terms = [x for b in n['blocks'] for x in (b.get('glossary') or {}).get('terms', [])]
            head, pairs = glossary.split(n['text'], terms)
            head = clean(head, strip)[0] if head else ''
            if head and out and out[-1]['t'] == 'definition':   # the rest of the previous entry (next column/page)
                d = out[-1]
                d['definition'] = (d['definition'] + ' ' + head).strip()
                d['text'] = definition_text(d['term'], d['definition'])
                d['ids'] = list(dict.fromkeys(d['ids'] + ids(n)))
                d['pages'] = sorted(set(d['pages']) | set(pages(n)))
            elif head:
                put({'t': 'text', 'text': head, 'pages': pages(n), 'ids': ids(n), 'terms': [], 'labels': []})
            for term, d in pairs:
                term, d = clean(term, True)[0], clean(d, strip)[0]
                put({'t': 'definition', 'term': term, 'definition': d, 'glossary': gl['name'],
                     'text': definition_text(term, d), 'pages': pages(n), 'ids': ids(n), 'terms': [term], 'labels': []})
            continue
        if t == 'box_start' and n.get('excursus'):        # an excursus at the end of its section (pipeline.reading):
            flush_held(all_=True)                         # the section's picture captions come before it
            continue
        if t == 'heading' and gl['in']:
            gl['in'] = False                              # a title of the book again: the glossary has ended
        if t == 'heading':
            title = clean(_HEADING_MARKS.sub('', n['text']), True)[0]
            if not title:
                continue
            # every title the engines read stays a heading (the user's rule): one deeper than the profile's depth
            # is SHOWN at that depth (H4-H6 -> H3) but kept as a 'subheading' (its real level orders the chunks'
            # breadcrumb under the section it belongs to); a box's label never ends the section
            src = ((n.get('blocks') or [{}])[0]).get('heading_level_source')
            if src not in BOX_LABEL_SOURCES:
                flush_held(all_=True)                     # the section ends: its picture captions, then the title
            if n.get('level', 1) <= depth and src not in BOX_LABEL_SOURCES:
                out.append({'t': 'heading', 'level': n.get('level', 1), 'text': title, 'pages': pages(n), 'ids': ids(n), 'terms': [], 'labels': []})
            else:
                out.append({'t': 'subheading', 'level': n.get('level', depth + 1), 'shown': depth, 'text': title,
                            'pages': pages(n), 'ids': ids(n), 'terms': [], 'labels': []})
        elif t == 'para':
            text, terms = (table_text(n['text']), []) if '<table' in n['text'].lower() else clean(n['text'], strip)
            if not text:
                continue
            put({'t': 'text', 'text': text, 'pages': pages(n), 'ids': ids(n), 'terms': list(dict.fromkeys(terms + kept_terms(n))),
                        'labels': []})
        elif t == 'equation':
            put({'t': 'equation', 'text': f'$$ {greek_letters(n["latex"].strip())} $$', 'pages': pages(n), 'ids': ids(n), 'terms': [], 'labels': []})
        elif t in ('figure', 'group_caption'):
            caps, terms, labels = [], [], []
            for cap in n.get('captions') or []:
                s, tt = _caption(cap, credits, strip)
                if s:
                    caps.append(s)
                    terms += tt
                    if cap.get('label'):
                        labels.append(clean(cap['label'], True)[0])
            body = n.get('body') if t == 'figure' else None
            body_units = []
            if body and 'latex' in body:
                body_units.append({'t': 'equation', 'text': f'$$ {greek_letters(body["latex"].strip())} $$', 'pages': pages(n), 'ids': ids(n), 'terms': [], 'labels': labels})
            elif body and body.get('items'):                  # a table read as a list (pipeline.tables)
                lst = tables.clean_list(body['list'], lambda s: clean(s, strip)[0])
                if lst:
                    flat = [x for x in lst['items'] if isinstance(x, str)]
                    body_units.append({'t': 'list', 'text': tables.markdown(lst), 'list': lst, 'pages': pages(n), 'ids': ids(n),
                                       'terms': [x for x in flat if len(x.split()) <= MAX_TERM_WORDS], 'labels': labels})
            elif body and body.get('text'):
                kind = 'table' if _is_table(n, body['text']) else 'text'
                txt = table_text(body['text']) if kind == 'table' else clean(body['text'], strip)[0]
                if txt:
                    body_units.append({'t': kind, 'text': txt, 'pages': pages(n), 'ids': ids(n), 'terms': [], 'labels': labels})
            unit = {'t': 'caption', 'text': '\n\n'.join(caps), 'pages': pages(n), 'ids': ids(n), 'terms': terms, 'labels': labels} if caps else None
            fig = (n.get('blocks') or [{}])[0]
            if unit and not body:                         # a picture's caption: at the end of its section
                held.setdefault(fig.get('id') or f'n{i}', []).append(unit)
                unit = None
            # a table's / equation's caption stays with it, where it is printed: above it (a table's title) or below
            first = [unit] if unit and _caption_above(n) else []
            for u in first + body_units + ([unit] if unit and not first else []):
                put(u)
        # 'image' (an untranscribed crop the reviewer kept as an image), box_start/box_end: nothing for a text reader
    flush_held(all_=True)
    return out


def expected(c: dict, profile: dict) -> list[tuple[str, int, str]]:
    """What the RAG output must contain, piece by piece: (segment id, page, text as the RAG shapes it). The same
    reading model and cleaning as units(), WITHOUT its arrangement (held captions, chunking) — the audit
    (pipeline.audit.rag_export) checks the arrangement against this: nothing the reader keeps may get lost."""
    strip = profile.get('strip_emphasis', True)
    credits = [re.compile(p, re.I) for p in profile.get('caption_credits') or ()]
    out: list[tuple[str, int, str]] = []

    def add(n_or_b, text):
        b = n_or_b if 'chosen' in n_or_b else ((n_or_b.get('blocks') or [None])[0])
        if b is not None and (text or '').strip():
            out.append((b['id'], b['page'], text))

    def cells(html_text):                            # a table: every cell, as table_text writes it
        g = tables.grid(html_text)
        return [clean(t)[0].replace('|', '/') for r in g.rows for t, _ in r] if g else [table_text(html_text)]

    for n in reading.nodes(c):
        t = n['t']
        if t == 'heading' and not n.get('generated'):
            add(n, clean(_HEADING_MARKS.sub('', n['text']), True)[0])
        elif t == 'para' and any(b.get('glossary') for b in n.get('blocks') or []):
            head, pairs = glossary.split(n['text'], [x for b in n['blocks'] for x in (b.get('glossary') or {}).get('terms', [])])
            for x in [head] + [y for p in pairs for y in p]:
                add(n, clean(x, strip)[0] if x else '')
        elif t == 'para':
            for x in (cells(n['text']) if '<table' in n['text'].lower() else [clean(n['text'], strip)[0]]):
                add(n, x)
        elif t == 'equation':
            add(n, n['latex'].strip())
        elif t in ('figure', 'group_caption'):
            body = n.get('body') if t == 'figure' else None
            if body and 'latex' in body:
                add(n, body['latex'].strip())
            elif body and body.get('items'):
                lst = tables.clean_list(body['list'], lambda s: clean(s, strip)[0])
                for x in tables.texts(lst) if lst else []:
                    add(n, x)
            elif body and body.get('text'):
                for x in (cells(body['text']) if _is_table(n, body['text']) else [clean(body['text'], strip)[0]]):
                    add(n, x)
            caps = n.get('captions') or []
            cap_blocks = [b for b in n.get('blocks') or [] if b.get('kind') == 'caption'] or n.get('blocks') or []
            for i, cap in enumerate(caps):
                add(cap_blocks[min(i, len(cap_blocks) - 1)] if cap_blocks else n, _caption(cap, credits, strip)[0])
    return out


# ---------------------------------------------------------------- outputs
def html(c: dict, profile: dict, pages: set | None = None) -> str:
    """The RAG output as the reviewer sees it in «Αποτέλεσμα»: the SAME units as the export (titles to the
    profile's depth, deeper ones shown at that depth, picture captions at the end of their section, tables as
    rows), each element carrying the segment it comes from (data-seg: click selects, loops show it)."""
    from html import escape

    from .inline import inline_html, list_html
    out = []
    for u in units(c, profile, pages):
        seg = (u.get('ids') or [''])[0]
        a = (f' class="pv-seg" data-seg="{escape(seg)}" data-segs="{escape(" ".join(u["ids"]))}"'
             f' data-page="{(u.get("pages") or [""])[0]}"') if seg else ''
        t, text = u['t'], u['text']
        lines = text.split('\n')
        if t in ('heading', 'subheading'):
            lv = max(1, min(6, u.get('shown') or u.get('level') or 1))
            out.append(f'<h{lv}{a}>{inline_html(text)}</h{lv}>')
        elif t == 'equation':
            out.append(f'<div{a}><div class="pv-math">{escape(text)}</div></div>')
        elif t == 'table' and text.startswith('|'):
            out.append(f'<div{a}><pre class="pv-text pv-rag-table">{escape(text)}</pre></div>')
        elif t == 'list' and u.get('list'):
            out.append(f'<div{a}>{list_html(u["list"])}</div>')
        elif t == 'definition':                          # a glossary entry: term (bold) and definition, named
            lt, ld = glossary.labels(f'{u["term"]} {u["definition"]}')
            out.append(f'<div{a}><dl class="pv-def"><dt><span class="pv-def-l">{lt}:</span> <b>{inline_html(u["term"])}</b></dt>'
                       f'<dd><span class="pv-def-l">{ld}:</span> {inline_html(u["definition"])}</dd></dl></div>')
        elif all(x.startswith('- ') for x in lines if x.strip()) and any(x.strip() for x in lines):
            items = ''.join(f'<li>{inline_html(x[2:])}</li>' for x in lines if x.strip())
            out.append(f'<div{a}><ul class="pv-text pv-items">{items}</ul></div>')
        else:
            cls = 'pv-cap' if t == 'caption' else 'pv-text'
            body = '<br>'.join(inline_html(x) for x in lines)
            out.append(f'<div{a}><p class="{cls}">{body}</p></div>')
    return '\n'.join(out)


def markdown(c: dict, profile: dict, pages: set | None = None, with_ids: bool = False):
    """The RAG Markdown; with_ids: as pieces {'text', 'ids', 'page'} (the in-app Markdown view)."""
    depth = int(profile.get('heading_depth') or 6)
    out = []
    for u in units(c, profile, pages):
        if u['t'] in ('heading', 'subheading'):        # every title is a heading, flattened to the depth
            out.append(('#' * max(1, min(u['level'], depth)) + ' ' + u['text'], u))
        else:
            out.append((u['text'], u))
    if with_ids:
        return [{'text': t, 'ids': list(u.get('ids') or ()), 'page': (u.get('pages') or [None])[0]} for t, u in out]
    return '\n\n'.join(t for t, _ in out) + '\n'


_CLAUSE_END = re.compile(r'(?<=[,;:·])\s+|\s+(?=[–—]\s)')


def _by_words(text: str, limit: int, size) -> list[str]:
    """Last resort for one clause over the limit: consecutive words (never inside a word or a formula)."""
    out, cur = [], ''
    for w in re.split(r'(\$[^$]*\$|\s+)', text):
        if not w or w.isspace():
            cur += w or ''
            continue
        if cur.strip() and size(cur + w) > limit:
            out.append(cur.strip())
            cur = ''
        cur += w
    return out + ([cur.strip()] if cur.strip() else [])


def _split_long(text: str, max_words: int, lines: bool = False, size=words) -> list[str]:
    """A unit longer than max_words (in `size` units), split at sentence ends (never inside a sentence) — or, for
    tables, lists and captions (lines=True), at line ends; a pipe table repeats its header row in every part. A
    single sentence longer than the limit stays whole (it is never cut)."""
    words = size                                         # noqa: F811 (the measure of this split)
    if words(text) <= max_words:
        return [text]
    if lines:                                            # a single line over the limit (a long caption, a list item):
        out = []                                         # its sentences; a table row is never cut
        for ln in text.split('\n'):
            out += [ln] if words(ln) <= max_words or ln.lstrip().startswith('|') else _split_long(ln, max_words, size=size)
        text_lines = out
    if not lines:                                        # a sentence over the limit: at clause marks, then words —
        seps = []                                        # the indexing tool would otherwise cut it anywhere
        for sent in _SENTENCE_END.split(text):
            if words(sent) <= max_words:
                seps.append(sent)
                continue
            for cl in _CLAUSE_END.split(sent):
                seps += [cl] if words(cl) <= max_words else _by_words(cl, max_words, words)
    else:
        seps = text_lines
    head = seps[:2] if lines and len(seps) > 2 and seps[0].startswith('|') and seps[1].startswith('|-') else []
    parts, cur = [], '\n'.join(head)
    glue = '\n' if lines else ' '
    for s in seps[len(head):]:
        if cur and words(cur) + words(s) > max_words and cur != '\n'.join(head):
            parts.append(cur)
            cur = glue.join(head + [s]) if head else s
        else:
            cur = (cur + glue + s).strip() if cur else s
    return parts + ([cur] if cur else [])


def chunks(c: dict, profile: dict, title: str = '', context: dict | None = None, size: dict | None = None) -> list[dict]:
    """Structure-aligned chunks with their heading path. context: optional {chunk id: situating sentence} made
    by a local model (application.rag_context); stored apart from the book's text, never mixed into it.
    `size` (sizing()): the unit and limits; the heading path that prefixes a chunk counts inside its maximum, so a
    tool that limits chunks to that size never has to cut one again."""
    sz = size or sizing(profile)
    measure = sz['size']
    target, max_w, min_w = sz['target'], sz['max'], sz['min']
    words = measure                                      # noqa: F811 (every size below is in this unit)
    depth = int(profile.get('heading_depth') or 6)
    path: list[tuple[int, str]] = []
    sub: list[tuple[int, str]] = []
    out: list[dict] = []
    cur: dict | None = None

    def crumbs() -> list[str]:
        return [t for _, t in path] + [t for _, t in sub]

    def whole(crumb_list, body: str) -> int:
        """The size of a chunk as written (heading path + text): what the embedding tool measures."""
        crumb = ' › '.join(crumb_list)
        return words((crumb + '\n\n' if crumb else '') + body)

    def room(crumb_list) -> int:
        """Text that fits in one chunk under this heading path (never below a useful minimum)."""
        slack = 4 if sz['unit'] == 'tokens' else 0          # tokens of joined texts are not exactly additive (BPE)
        return max(max_w - whole(crumb_list, '') - slack, min(max_w, 50))

    def close():
        nonlocal cur
        if cur and cur['parts']:
            body = '\n\n'.join(cur['parts'])
            if out and words(body) < min_w and out[-1]['_path'] == cur['path'] and not cur.get('term') \
                    and not out[-1].get('term') \
                    and whole(out[-1]['breadcrumb'], out[-1]['_body'] + '\n\n' + body) <= max_w:
                prev = out[-1]                              # a tiny tail goes back into the previous chunk
                prev['_body'] += '\n\n' + '\n\n'.join(cur['parts'])
                for k in ('pages', 'types', 'figure_refs', 'key_terms'):
                    prev[k] = list(dict.fromkeys(prev[k] + cur[k]))
            else:
                out.append({'_path': cur['path'], 'breadcrumb': cur['crumbs'], '_body': '\n\n'.join(cur['parts']),
                            'pages': cur['pages'], 'types': cur['types'], 'figure_refs': cur['figure_refs'],
                            'key_terms': cur['key_terms'], **({'term': cur['term'], 'glossary': cur['glossary']} if cur.get('term') else {})})
        cur = None

    def start():
        nonlocal cur
        cur = {'path': tuple(t for _, t in path), 'crumbs': crumbs(), 'parts': [], 'pages': [], 'types': [],
               'figure_refs': [], 'key_terms': []}

    for u in units(c, profile):
        if u['t'] == 'heading':
            close()
            path = [x for x in path if x[0] < u['level']] + [(u['level'], u['text'])]
            sub = []
            continue
        if u['t'] == 'subheading':
            sub = [x for x in sub if x[0] < u['level']] + [(u['level'], u['text'])]
            if cur and cur['parts'] and words(' '.join(cur['parts'])) >= min_w:
                close()                                     # a deep title is a good place to cut
            elif cur and cur['parts']:
                cur['parts'].append(u['text'])              # too short to cut: the title stays in the chunk's text
            continue
        if u['t'] == 'definition':                         # a glossary entry: ONE chunk of its own, never cut
            close()                                         # (a longer one in sentence parts, each with its term)
            for piece in _split_long(u['definition'], max(room(crumbs()) - words(u['term']) - 2, 50), size=words):
                start()
                cur.update(term=u['term'], glossary=u.get('glossary') or '', parts=[definition_text(u['term'], piece)],
                           pages=list(u['pages']), types=['definition'], key_terms=[u['term']])
                close()
            continue
        pieces = _split_long(u['text'], room(crumbs()), lines=u['t'] != 'text' or '\n- ' in u['text'] or u['text'].startswith('- '),
                             size=words)
        for piece in pieces:
            if cur is None:
                start()
            elif cur['parts'] and (words('\n\n'.join(cur['parts'] + [piece])) > target
                                   or whole(cur['crumbs'], '\n\n'.join(cur['parts'] + [piece])) > max_w):
                close()
                start()
            cur['parts'].append(piece)
            cur['pages'] = sorted(set(cur['pages']) | set(u['pages']))
            cur['types'] = list(dict.fromkeys(cur['types'] + [u['t']]))
            cur['figure_refs'] = list(dict.fromkeys(cur['figure_refs'] + u['labels']))
            cur['key_terms'] = list(dict.fromkeys(cur['key_terms'] + u['terms']))
    close()
    sha = (c.get('source') or {}).get('sha256', '')
    result, seen = [], {}
    for i, ch in enumerate(out):
        crumb = ' › '.join(ch['breadcrumb'])
        body = ch.pop('_body')
        ch.pop('_path')
        key = f'{sha}|{crumb}|{body}'                     # content-addressed; a repeated chunk gets its occurrence
        seen[key] = seen.get(key, 0) + 1
        cid = hashlib.sha1(f'{key}|{seen[key]}'.encode()).hexdigest()[:16]
        text = (crumb + '\n\n' if crumb else '') + body
        rec = {'id': cid, 'n': i, 'book': title, 'text': text, **ch, 'words': _words(body)}
        if sz['unit'] == 'tokens':
            rec['tokens'] = measure(text)                 # the whole chunk as written (heading path included)
        if context and context.get(cid):
            rec['context'] = context[cid]
        result.append(rec)
    return result


def _file_slug(text: str) -> str:
    return re.sub(r'[^\w]+', '-', unicodedata.normalize('NFC', text or '')).strip('-')[:60] or 'text'


def _body(rec: dict) -> str:
    crumb = ' › '.join(rec.get('breadcrumb') or [])
    return rec['text'][len(crumb) + 2:] if crumb and rec['text'].startswith(crumb + '\n\n') else rec['text']


def _front(meta: dict) -> str:
    """YAML front matter (JSON values are valid YAML): for tools that read metadata from it."""
    return '---\n' + ''.join(f'{k}: {json.dumps(v, ensure_ascii=False)}\n' for k, v in meta.items()) + '---\n\n'


def files(records: list[dict], granularity: str = 'chunk', level: int = 1, front_matter: bool = False) -> list[dict]:
    """The chunks as FILES, for tools that only ingest files and chunk them on their own:
      'chunk'    one file per chunk (its heading path on top): with chunks under the tool's size limit, the tool
                 never cuts one;
      'section'  one file per section at heading depth `level` (1 = chapter): its text with the headings below it
                 as Markdown headings ('#'), for tools that split by headings or at blank lines.
    -> [{'name', 'text', 'ids', 'breadcrumb', 'pages'}] in reading order."""
    out = []
    if granularity == 'chunk':
        for r in records:
            crumb = r.get('breadcrumb') or []
            meta = {'id': r['id'], 'breadcrumb': crumb, 'pages': r.get('pages') or []}
            out.append({'name': f"{r['n'] + 1:04d}-{_file_slug(crumb[-1] if crumb else r.get('book') or '')}.md",
                        'text': (_front(meta) if front_matter else '') + r['text'] + '\n', 'ids': [r['id']],
                        'breadcrumb': crumb, 'pages': r.get('pages') or []})
        return out
    groups: list[tuple[tuple, list[dict]]] = []
    for r in records:
        key = tuple((r.get('breadcrumb') or [])[:level])
        if groups and groups[-1][0] == key:
            groups[-1][1].append(r)
        else:
            groups.append((key, [r]))
    for i, (key, rs) in enumerate(groups):
        lines, shown = [], []
        for r in rs:
            crumb = r.get('breadcrumb') or []
            common = 0
            while common < min(len(shown), len(crumb)) and shown[common] == crumb[common]:
                common += 1
            for d in range(common, len(crumb)):              # the headings that open here (Markdown depth ≤ 6)
                lines.append('#' * min(d + 1, 6) + ' ' + crumb[d])
            shown = list(crumb)
            lines.append(_body(r))
        pages = sorted({p for r in rs for p in r.get('pages') or []})
        meta = {'ids': [r['id'] for r in rs], 'breadcrumb': list(key), 'pages': pages}
        out.append({'name': f'{i + 1:04d}-{_file_slug(key[-1] if key else "text")}.md',
                    'text': (_front(meta) if front_matter else '') + '\n\n'.join(lines) + '\n',
                    'ids': meta['ids'], 'breadcrumb': list(key), 'pages': pages})
    return out


def jsonl(records: list[dict]) -> str:
    return ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in records)


# ---------------------------------------------------------------- gates and manifest
def unsettled(c: dict) -> list[dict]:
    """Segments of the RAG output that the reviewer must still check (the profile's 'review_first' policy):
    required or unresolved review among what reaches the output."""
    return [{'id': b['id'], 'page': b['page'], 'kind': b['kind'], 'reasons': b['reasons'][:3]}
            for b in c['blocks'] if in_reader_output(b) and b.get('flow') != 'furniture'
            and b['review'] in ('required', 'unresolved')]


def omissions(c: dict) -> dict:
    """What the RAG text does not contain, stated (never silent): profile exclusions, pictures, and content the
    reviewer kept only as an image."""
    blocks = [b for b in c['blocks'] if b.get('flow') != 'furniture' and not b.get('excluded')]
    prof = c.get('profile') or {}
    return {
        'profile': prof.get('name'),
        'excluded_by_profile': [{k: e.get(k) for k in ('type', 'label', 'pages', 'n', 'confirmed')} for e in prof.get('excluded') or []],
        'unconfirmed_exclusions': prof.get('pending', 0),
        'excluded_by_reviewer': sum(1 for b in blocks if b.get('omitted')),
        'pictures_dropped': sum(1 for b in blocks if in_reader_output(b) and b['kind'] in reading.FIGURE_KINDS
                                and b['chosen'].get('type') == 'image_only'),
        'kept_only_as_image': [{'page': b['page'], 'kind': b['kind']} for b in blocks if in_reader_output(b)
                               and b['kind'] not in reading.FIGURE_KINDS and b['chosen'].get('type') == 'image_only'
                               and b['kind'] != 'caption'],
    }
