"""Book rules: user-defined, previewed, undoable token corrections (data, never hard-coded per book).

A rule replaces an ISOLATED token (a letter/digit end not adjacent to letters/digits; a symbol end anywhere) — or, with `regex`, whatever its regular expression
matches (the replacement may use \\1, \\g<name>) — optionally only in sentences matching a context regex and only on
a page range (`pages` [first, last]; none = the whole book), minus individually excluded occurrences ("<block_id>#<n>"). Typical use: a book prints DNA
bases or variables in a script the OCR keeps "translating". Rules apply to machine text before checks run,
are logged per block, and never override a human edit.
"""
from __future__ import annotations

import re

from .text import fold, sentence_around


class RuleError(ValueError):
    pass


def validate(rule: dict) -> dict:
    if not rule.get('id') or not isinstance(rule.get('find'), str) or not rule['find'].strip():
        raise RuleError('rule needs id and non-empty find')
    if not isinstance(rule.get('replace'), str):
        raise RuleError('rule needs replace')
    if rule.get('context'):
        try:
            re.compile(rule['context'])
        except re.error as exc:
            raise RuleError(f'invalid context regex: {exc}')
    regex = bool(rule.get('regex'))
    if regex:
        try:
            rx = re.compile(rule['find'])
        except re.error as exc:
            raise RuleError(f'invalid regex: {exc}')
        if rx.search(''):
            raise RuleError('the regex matches the empty text')
        names = {i: n for n, i in rx.groupindex.items()}
        dummy = re.compile(''.join(f'(?P<{names[i]}>)' if i in names else '()' for i in range(1, rx.groups + 1)))
        try:                                            # a bad back-reference fails here, not in a build
            dummy.match('').expand(rule['replace'])
        except (re.error, IndexError) as exc:
            raise RuleError(f'invalid replacement: {exc}')
    pages = rule.get('pages')
    if pages:
        try:
            a, z = int(pages[0]), int(pages[-1])
        except (TypeError, ValueError, IndexError):
            raise RuleError('pages: [first, last]')
        if a < 1 or z < a:
            raise RuleError('pages: first >= 1 and last >= first')
        pages = [a, z]
    out = {'id': rule['id'], 'find': rule['find'], 'replace': rule['replace'],
           'context': rule.get('context') or '', 'exclude': list(rule.get('exclude') or []),
           'note': rule.get('note') or ''}
    if regex:
        out['regex'] = True
    if pages:
        out['pages'] = pages
    return out


def on_page(rule: dict, page: int | None) -> bool:
    """The rule applies on this page (its range, or the whole book)."""
    pg = rule.get('pages')
    return not pg or page is None or pg[0] <= page <= pg[1]


def _pattern(rule: dict) -> re.Pattern:
    """A plain token must not be glued to letters/digits — checked only at an end that IS a letter/digit, so a
    symbol (`\\`, `$`, `*`) is found wherever it occurs (`\\` in `$\\Delta`), while `G` still skips `GTP`."""
    if rule.get('regex'):
        return re.compile(rule['find'])
    f = rule['find']
    word = re.compile(r'\w')
    return re.compile((r'(?<!\w)' if word.match(f[0]) else '') + re.escape(f)
                      + (r'(?!\w)' if word.match(f[-1]) else ''))


def matches(text: str, rule: dict) -> list[dict]:
    text = text or ''
    ctx = re.compile(rule['context'], re.I) if rule.get('context') else None
    out = []
    for n, m in enumerate(_pattern(rule).finditer(text)):
        if m.end() == m.start():
            continue
        if ctx and not ctx.search(sentence_around(text, m.start(), m.end())):
            continue
        out.append({'n': n, 'start': m.start(), 'end': m.end(), 'match': m.group(0),
                    'to': m.expand(rule['replace']) if rule.get('regex') else rule['replace'],
                    'context': text[max(0, m.start() - 40):m.end() + 40]})
    return out


def _confirmed_by_second_reading(text: str, second: str, rule: dict) -> set[int]:
    """Start offsets of `find` tokens that an independent engine ALSO read as `find` (aligned position).
    Evidence that the page really prints that glyph there, so the rule must not 'correct' it."""
    from difflib import SequenceMatcher
    a = [(m.group(0), m.start()) for m in re.finditer(r'\w+|[^\w\s]', text)]
    b = [m.group(0) for m in re.finditer(r'\w+|[^\w\s]', second)]
    fa, fb = [fold(t) for t, _ in a], [fold(t) for t in b]
    target = fold(rule['find'])
    keep = set()
    for op, i1, i2, j1, j2 in SequenceMatcher(None, fa, fb, autojunk=False).get_opcodes():
        if op == 'equal':
            keep |= {a[i][1] for i in range(i1, i2) if fa[i] == target}
    return keep


def apply(text: str, rules: list[dict], block_id: str, second_text: str = '', page: int | None = None
          ) -> tuple[str, list[dict]]:
    """Apply rules to machine text (those whose page range holds `page`). Occurrences of a plain token confirmed by
    an independent reading are left alone (a regex says itself where it applies)."""
    changes = []
    for rule in rules:
        if not on_page(rule, page):
            continue
        excluded = set(rule.get('exclude') or [])
        hits = [h for h in matches(text, rule) if f'{block_id}#{h["n"]}' not in excluded]
        if not hits:
            continue                                   # (the costly cross-check only where the rule matches)
        lookalike = rule.get('regex') or fold(rule['find']) == fold(rule['replace'])   # Α->A: pixels cannot tell
        confirmed = _confirmed_by_second_reading(text, second_text, rule) if second_text and not lookalike else set()
        hits = [h for h in hits if h['start'] not in confirmed]
        for h in reversed(hits):
            text = text[:h['start']] + h['to'] + text[h['end']:]
        changes += [{'rule': rule['id'], 'from': h['match'], 'to': h['to'], 'n': h['n'],
                     'context': h['context']} for h in hits]
    return text, changes
