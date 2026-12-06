"""Inline-math delimiters in machine text, repaired before review (pure; applied with the book rules in
pipeline.page._set_text, so the reviewer, every reading and every export see the repaired text).

Two fixes, each logged as a correction ({rule, from, to, n, context}) like a book rule:

  latex:balance  a stray or missing «$» (Marker: «$\\Delta G δεν…», «G$ είναι…»). The text is INVALID when its
                 lone «$» are odd in number, a «$…$» span is prose (a Greek word, two Latin words), or a LaTeX
                 command stands outside every span. A repair is one edit — drop an orphan «$» (escape any other as
                 a literal «\\$»: currency, a misread glyph), or close it right after (before) the LaTeX it opens
                 (ends) — or two such edits; it is applied only when it is the ONLY
                 smallest repair that leaves the text valid. Otherwise nothing changes and the segment is flagged
                 LATEX_DOLLARS_UNBALANCED (the reviewer decides; the source crop is shown).
  latex:word     «$RT$», «$x$», «$\\mathrm{ATP}$», «$\\alpha$» -> RT, x, ATP, α: a span that is a single word
                 (letters/digits of any script) carries no mathematics; text readers and the RAG take the word.

Display math «$$…$$» and escaped «\\$» are never touched.
"""
from __future__ import annotations

import re
from itertools import combinations

_GREEK = ('alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau '
          'upsilon phi chi psi omega').split()
_LETTER = {**{n: chr(0x3b1 + i + (1 if i >= 17 else 0)) for i, n in enumerate(_GREEK)},
           **{n.capitalize(): chr(0x391 + i + (1 if i >= 17 else 0)) for i, n in enumerate(_GREEK)},
           'varepsilon': 'ε', 'vartheta': 'ϑ', 'varphi': 'φ', 'varsigma': 'ς', 'varrho': 'ρ', 'ell': 'ℓ'}

_DISPLAY = re.compile(r'(?<!\\)\$\$.+?(?<!\\)\$\$', re.S)
_LONE = re.compile(r'(?<![\\$])\$(?!\$)')
_CMD = re.compile(r'\\[A-Za-z]+')
_TEXT_ARG = re.compile(r'\\(?:text|textrm|mathrm|operatorname)\s*\{[^{}]*\}')
_PROSE = re.compile(r'[\u03b1-\u03c9\u03ac-\u03ce\u1f00-\u1fff]{2,}'                   # a Greek word (lowercase)
                    r'|(?<![\\A-Za-z])[A-Za-z]{3,}\s+[A-Za-z]{3,}(?![A-Za-z])')         # or two Latin words
_UNIT = re.compile(r'\\[A-Za-z]+|\\[^A-Za-z\s]|\{[^{}$\n]*\}|[_^]|[A-Za-z]+|\d+(?:[.,]\d+)?'
                   r'|[+\-−=<>()\[\]/·×′\'|]|[\u0370-\u03ff]+|[ \t]+|.', re.S)
_WRAP = re.compile(r'\\(?:mathrm|text|textrm|mathit|textit|mathbf|textbf|boldsymbol|operatorname)\s*\{([^{}]*)\}')
_WORD = re.compile(r'[^\W_]+')
_MAX_PAIR_SEARCH = 12                               # lone «$» beyond which two-edit repairs are not searched


def _masked(text: str) -> str:
    """Display math blanked out (same length): its «$$» are not inline delimiters."""
    return _DISPLAY.sub(lambda m: ' ' * len(m.group(0)), text)


def _lone(text: str) -> list[int]:
    return [m.start() for m in _LONE.finditer(_masked(text))]


def _math_like(inner: str) -> bool:
    return bool(inner.strip()) and not _PROSE.search(_TEXT_ARG.sub('', inner))


def _valid(text: str) -> bool:
    pos = _lone(text)
    if len(pos) % 2:
        return False
    outside, last = [], 0
    for a, z in zip(pos[::2], pos[1::2]):
        if not _math_like(text[a + 1:z]):
            return False
        outside.append(text[last:a])
        last = z + 1
    outside.append(text[last:])
    return not _CMD.search(_masked(''.join(outside)).replace('\\$', ''))


def _accept(units: list[str], i: int, glued: bool) -> bool:
    u = units[i]
    if u.isspace():
        return True
    if re.fullmatch(r'[A-Za-z]+', u):                # a Latin word: one letter, glued to «$», or with scripts
        nxt = units[i + 1] if i + 1 < len(units) else ''
        return len(u) == 1 or glued or nxt in ('_', '^')
    if re.fullmatch(r'[\u0370-\u03ff]+', u):
        return len(u) == 1
    return bool(re.fullmatch(r'\\[A-Za-z]+|\\[^A-Za-z\s]|\{[^{}$\n]*\}|[_^]|\d+(?:[.,]\d+)?|[+\-−=<>()\[\]/·×′\'|]', u))


def _run_after(text: str, k: int) -> int:
    """End of the LaTeX that follows position k (k itself when there is none)."""
    units = _UNIT.findall(text[k:k + 200].split('$', 1)[0])
    end = k
    for i, u in enumerate(units):
        if not _accept(units, i, glued=end == k):
            break
        end += len(u)
    while end > k and text[end - 1].isspace():
        end -= 1
    return end


def _run_before(text: str, k: int) -> int:
    """Start of the LaTeX that ends at position k (k itself when there is none)."""
    seg = text[max(0, k - 200):k].rsplit('$', 1)[-1]
    units = _UNIT.findall(seg)
    start = k
    for i in range(len(units) - 1, -1, -1):
        if not _accept(units, i, glued=start == k):
            break
        start -= len(units[i])
    while start < k and text[start].isspace():
        start += 1
    return start


def _latexish(s: str) -> bool:
    return bool(re.search(r'\\[A-Za-z]|[_^{]', s))


def _orphan(text: str, k: int) -> bool:
    """A «$» glued to a word on ONE side only («G$ είναι», «δεν $x»): a delimiter whose partner was lost, safe to
    drop. Any other «$» — before a digit («$125 million»), alone («in place of $,»), inside a word («Hz$O3») —
    may be a printed sign or a misread glyph: it is kept, escaped as a literal «\\$» (nothing is lost)."""
    before = text[k - 1] if k else ' '
    after = text[k + 1] if k + 1 < len(text) else ' '
    if after.isdigit():
        return False
    return (before.isalnum() or before in ')}') != (after.isalnum() or after == '\\')


def _edits(text: str) -> list[tuple]:
    """Single edits on the lone «$»: ('del', k) or ('ins', at) — closing after / opening before its LaTeX."""
    out = []
    for k in _lone(text):
        out.append(('del', k, k + 1, '') if _orphan(text, k) else ('esc', k, k + 1, '\\$'))
        z = _run_after(text, k + 1)
        if z > k + 1 and _latexish(text[k + 1:z]):
            out.append(('ins', z, z, '$'))
        a = _run_before(text, k)
        if a < k and _latexish(text[a:k]):
            out.append(('ins', a, a, '$'))
    return list(dict.fromkeys(out))


def _apply(text: str, edits) -> str:
    for _, a, z, s in sorted(edits, key=lambda e: e[1], reverse=True):
        text = text[:a] + s + text[z:]
    return text


def balance(text: str) -> tuple[str, bool]:
    """(repaired text, resolved). Unchanged + resolved when valid already; unchanged + unresolved when no unique
    smallest repair exists."""
    if '$' not in (text or '') or _valid(text):
        return text, True
    edits = _edits(text)
    for size in (1, 2):
        if size == 2 and len(_lone(text)) > _MAX_PAIR_SEARCH:
            break
        found = {}
        for combo in combinations(edits, size):
            if len({e[1] for e in combo}) < size:          # two edits at one place
                continue
            new = _apply(text, combo)
            if _valid(new):
                found.setdefault(new, combo)
        if len(found) == 1:
            return next(iter(found)), True
        if found:
            return text, False                           # several equally small repairs: the reviewer decides
    return text, False


def _word(inner: str) -> str | None:
    x = inner.strip()
    while (m := _WRAP.fullmatch(x)):
        x = m.group(1).strip()
    x = re.sub(r'\\([A-Za-z]+)(?![A-Za-z])', lambda m: _LETTER.get(m.group(1), m.group(0)), x)
    return x if _WORD.fullmatch(x) else None


def unwrap_words(text: str) -> str:
    pos = _lone(text)
    if len(pos) % 2:
        return text
    for a, z in reversed(list(zip(pos[::2], pos[1::2]))):
        w = _word(text[a + 1:z])
        if w is not None:
            text = text[:a] + w + text[z + 1:]
    return text


def repair(text: str) -> tuple[str, list[dict], bool]:
    """(text, corrections, resolved): delimiters balanced where unambiguous, single-word spans unwrapped."""
    changes = []
    fixed, ok = balance(text)
    if fixed != text:
        changes.append(_change('latex:balance', text, fixed))
    out = unwrap_words(fixed)
    if out != fixed:
        changes += [{**c, 'rule': 'latex:word'} for c in _spans_changed(fixed, out)]
    return out, changes, ok


def _change(rule: str, a: str, b: str) -> dict:
    from difflib import SequenceMatcher
    ops = [o for o in SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if o[0] != 'equal']
    i1, i2, j1, j2 = ops[0][1], ops[-1][2], ops[0][3], ops[-1][4]
    pad_a, pad_b = max(0, i1 - 12), i2 + 12
    return {'rule': rule, 'n': 0, 'from': a[pad_a:pad_b].strip(), 'to': b[max(0, j1 - 12):j2 + 12].strip(),
            'context': a[max(0, i1 - 40):i2 + 40]}


def _spans_changed(a: str, b: str) -> list[dict]:
    out = []
    pos = _lone(a)
    for n, (s, z) in enumerate(zip(pos[::2], pos[1::2])):
        w = _word(a[s + 1:z])
        if w is not None:
            out.append({'n': n, 'from': a[s:z + 1], 'to': w, 'context': a[max(0, s - 40):z + 41]})
    return out
