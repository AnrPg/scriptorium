"""Stage: reading-flow annotation for linear outputs.

Every block gets a `flow` role:
  main       body text (paragraphs, headings)
  insert     content placed INTO the text flow: figures, tables, equations, excerpts, and every caption
             (a caption follows its figure's role; one without a figure, or of a group, is an insert by default)
Visual content is ALWAYS an insert by default: a figure/chart/table/equation kind, a segment the reviewer
categorised as one (an entity type of the 'insert' family: figure, table, equation…) and an untranscribed
excerpt. A TEXT segment (paragraph, list item, heading…) stays body text even while its output is an image
(unreadable, image only, OCR pending): it is still part of the argument and may continue a paragraph.
The reviewer's set_flow overrides any of these.
EQUATIONS are the exception (user, 2026-12-06): a segment read as an equation in ANY way — its kind, an engine
label (Marker 'Equation', Docling 'formula'), an equation entity, a member of an «Εξίσωση με επεξήγηση» group — is
part of the sentence around it, never an insert of its own: it INHERITS the role and the box of the text around it
(the text before it; the text after it when nothing comes before). In the course text it is course text; inside a
box or an excursus it belongs to that box. Only an equation in the margin (a sidenote) keeps the insert default.
  furniture  running headers/footers/page numbers (not part of the argument of the text)
and body paragraphs that the page layout split (a sentence interrupted by an insert or a page break) are linked
with relations.continues_in / relations.continues_from, so a linear reader knows exactly where the interrupted
text resumes. Detection is script-independent: the first part does not end a sentence and the second part
starts in lowercase (or the first ends with a hyphenation).

The reviewer may say WHICH paragraph a segment continues (set_continuation with a target, `continues_target`):
then the link is made whatever the strands, and the segment READS IN ITS TARGET'S STRAND — it takes the target's
role and box (a paragraph of a box cut by the page break is still that box's paragraph, even where the next page
shows no box). «It continues» without a target links the last paragraph of the segment's own strand; when that
one ends its sentence (or there is none) and exactly ONE other strand has an open paragraph (no sentence end) on
the same or the previous page, that one is meant (open_elsewhere). The same single open paragraph is offered as a
HINT (`continue_hint`) on a segment that starts like a continuation but has nothing to continue in its strand.
"""
from __future__ import annotations

import re

from ..core.model import CAPTIONABLE_KINDS, EQUATION_KINDS

INSERT_KINDS = CAPTIONABLE_KINDS | EQUATION_KINDS | {'excerpt'}
_SENTENCE_END = re.compile(r'[.;!?·:»"\')\]]\s*$|[.;!?·]\**\s*$')


def role(b: dict, by_id: dict | None = None, inserts: frozenset = frozenset()) -> str:
    if b.get('excluded'):                              # furniture CONFIRMED by pipeline.furniture (or the reviewer);
        return 'furniture'                             # an engine label alone does not take print out of the text
    if b.get('flow_override') in ('main', 'insert'):   # the reviewer's decision (set_flow)
        return b['flow_override']
    if b.get('opener_for'):                            # a chapter's label (pipeline.openers) reads with its title
        owner = (by_id or {}).get(b['opener_for'])
        return role(owner, by_id, inserts) if owner is not None and owner is not b else 'main'
    if b['kind'] == 'caption':                         # travels with its figure (inherits its role); a caption
        owner = (by_id or {}).get(b['relations'].get('caption_for'))   # of a group, or still unlinked: an insert
        r = role(owner, by_id, inserts) if owner is not None and owner is not b and owner['kind'] != 'caption' else None
        return r if r in ('main', 'insert') else 'insert'
    if b['kind'] == 'excerpt':                         # an excerpt the reviewer transcribed is text; else an image
        return 'main' if b['chosen']['type'] == 'text' else 'insert'
    if b['kind'] in INSERT_KINDS or b['id'] in inserts:     # visual kind, or categorised as visual by the reviewer
        return 'insert'
    return 'main'                                      # text segments: even when shown as an image for now


EQUATION_LABELS = re.compile(r':(?:equation|formula)\b', re.I)        # engine labels: marker:Equation, docling:formula
EQUATION_TYPES = {'equation', 'chemical_equation'}


def is_equation(b: dict, equations: frozenset = frozenset()) -> bool:
    """Read as an equation in any way (module doc); `equations`: ids categorised so (reviewer or groups)."""
    return b['kind'] in EQUATION_KINDS or b['id'] in equations or bool(EQUATION_LABELS.search(b.get('engine_label') or '')) \
        or any(e.get('type') in EQUATION_TYPES for e in b.get('entities') or [])


def _inherit(blocks, by_id, inserts, boxes, equations, aside) -> dict[str, str]:
    """Equations take the role and the box of the text around them (module doc). Mutates `boxes` (an equation
    leaves a box its neighbour is not in, and joins the neighbour's). Returns {equation id: role}."""
    eq = [i for i, b in enumerate(blocks) if is_equation(b, equations) and b['kind'] not in ('caption', 'heading')
          and b.get('flow_override') not in ('main', 'insert') and b['id'] not in aside and not b.get('excluded')]
    ids = {blocks[i]['id'] for i in eq}

    def text(b) -> bool:
        return not b.get('excluded') and b['id'] not in ids and b['kind'] not in NEVER_CONTINUES | {'caption'}

    out = {}
    for i in eq:
        b = blocks[i]
        n = next((x for x in reversed(blocks[:i]) if text(x)), None) or next((x for x in blocks[i + 1:] if text(x)), None)
        if n is None:
            continue
        boxes.pop(b['id'], None)
        if n['id'] in boxes:
            boxes[b['id']] = boxes[n['id']]
        out[b['id']] = role(n, by_id, inserts | frozenset(boxes))
    return out


def _text(b) -> str:
    return re.sub(r'<[^>]+>|\$[^$]*\$', ' ', b['chosen'].get('text') or '').strip()


_MID_SENTENCE_TOKEN = re.compile(r'^(?:[A-ZΑ-Ω]{2,5}\b(?!\s+[A-ZΑ-Ω]{2,})|\d|[(\[])')   # an acronym, not a capitalised title
_LATIN_WORD = re.compile(r'^[A-Za-z]')


def _greek(t: str) -> bool:
    return any('\u0370' <= ch <= '\u03ff' or '\u1f00' <= ch <= '\u1fff' for ch in t)


def continues(prev: str, nxt: str) -> bool:
    prev, nxt = prev.rstrip(), nxt.lstrip(' *_"«(')
    if not prev or not nxt:
        return False
    if prev.endswith(('-', '‐')) and nxt[0].isalpha() and nxt[0].islower():
        return True                                    # hyphenated word split across the break (its rest is
                                                       # lowercase: «νημα-» + «Αυτό» is a dash, not a split word)
    if _SENTENCE_END.search(prev):
        return False
    # an open sentence continues with a lowercase word — or with a token that never starts a sentence by its form:
    # an acronym («DNA ligase»), a number, a bracket, a Latin word inside Greek text («(Hooke)», «το Golgi»)
    return (nxt[0].isalpha() and nxt[0].islower()) or bool(_MID_SENTENCE_TOKEN.match(nxt)) \
        or (prev[-1:].isalpha() and _greek(prev[-12:]) and _LATIN_WORD.match(nxt) is not None)


def starts_mid_sentence(nxt: str) -> bool:
    """The text opens like the rest of a sentence (lowercase word, or a token that never starts one by its form)."""
    nxt = nxt.lstrip(' *_"«(')
    return bool(nxt) and ((nxt[0].isalpha() and nxt[0].islower()) or bool(_MID_SENTENCE_TOKEN.match(nxt)))


def _closed(a: dict) -> bool:
    """The paragraph ends its sentence (nothing can continue it, except where the reviewer says so)."""
    t = _text(a).rstrip()
    return not t or (bool(_SENTENCE_END.search(t)) and not t.endswith(('-', '‐')))


def open_elsewhere(b: dict, key: str, last: dict) -> tuple[dict, int] | None:
    """The ONE paragraph of another strand that is still open (no sentence end) on b's page or the page before —
    a page break that cut a box's paragraph and opened the next page outside the box. None when none or several."""
    cands = [v for k, v in last.items() if k != key and not _closed(v[0]) and v[0]['page'] >= b['page'] - 1]
    return cands[0] if len(cands) == 1 else None


def _target(b: dict, by_id: dict, pos: dict, i: int) -> dict | None:
    """The paragraph the reviewer says b continues (set_continuation with a target), when it is still a text
    segment BEFORE b in reading order; otherwise b is marked `continues_target_broken` (the plain «continues» then
    applies)."""
    t = b.get('continues_target') if b.get('continues_override') else None
    if not t:
        return None
    a = by_id.get(t)
    if a is None or pos[t] >= i or a.get('flow') == 'furniture' or (a['kind'] in NEVER_CONTINUES and a['kind'] != 'excerpt'):
        b['continues_target_broken'] = True
        return None
    return a


NEVER_CONTINUES = INSERT_KINDS | {'caption', 'heading'}
BOX_LABELS = {'labelled_element', 'box_heading'}      # pipeline.sections: titles of boxes and their sub-headings


def strand_of(b: dict, boxes: dict) -> str:
    """The CONTEXT a text continues in: 'main' (the course text), 'x:<id>' (an excursus, pipeline.excursus) or the
    box it is categorised in ('g:<group>' / 'e:<entity>'). The reviewer's 'main text' takes a segment out of its box,
    not out of its excursus."""
    box = boxes.get(b['id']) if b.get('flow_override') != 'main' else None
    if box:
        return box
    return f'x:{b.get("excursus_root") or b["excursus"]}' if b.get('excursus') else 'main'   # parts: one strand


def annotate(blocks: list[dict], inserts: frozenset = frozenset(), boxes: dict | None = None,
             equations: frozenset = frozenset(), aside: frozenset = frozenset()):
    """Mutates blocks (in final reading order): sets b['flow'] and continuation relations.

    `boxes`: segment id -> box strand, for segments CATEGORISED as something special (an example, a question, a
    box…: reviewer groups and entities). They are inserts relative to the course text by default, and text in a
    box continues text of the same box. Continuation is decided per strand (strand_of): a course paragraph broken
    by an insert, a box, an excursus of many pages or a page break continues the last COURSE paragraph, and a
    paragraph of an excursus continues the same excursus — both may happen on the same page.
    relations.continues_strand names the context of a continuation; interrupted_by lists what lies between
    (single inserts by id; a whole box, excursus or stretch of course text once).
    `equations`: ids categorised as equations (reviewer entities, equation groups); `aside`: ids in the margin
    (sidenotes) — an equation there keeps the insert default."""
    boxes = dict(boxes or {})
    by_id = {b['id']: b for b in blocks}
    pos = {b['id']: i for i, b in enumerate(blocks)}
    inherited = _inherit(blocks, by_id, inserts, boxes, equations, aside)
    boxed = frozenset(boxes)
    last: dict[str, tuple[dict, int]] = {}
    joined: dict[str, str] = {}                        # segment -> the strand of the paragraph it continues
    strand = lambda x: joined.get(x['id']) or strand_of(x, boxes)

    def adopt(b, a) -> str:                            # b reads where a is: a's strand, role and box
        joined[b['id']] = k = strand(a)
        b['flow'] = a['flow']
        boxes.pop(b['id'], None)
        if a['id'] in boxes:
            boxes[b['id']] = boxes[a['id']]
        return k
    for i, b in enumerate(blocks):
        b['flow'] = inherited.get(b['id']) or role(b, by_id, inserts | boxed)
        for k in ('continues_in', 'continues_from', 'interrupted_by', 'continues_strand'):
            b['relations'].pop(k, None)
        for k in ('strand', 'continue_hint', 'continues_target_broken'):
            b.pop(k, None)
        if b['flow'] == 'furniture':
            continue
        target = _target(b, by_id, pos, i)
        if target is not None:                         # the reviewer named the paragraph: its strand, role, box
            key = adopt(b, target)
        elif b.get('flow_override') == 'insert' and b['id'] not in boxed and b['kind'] != 'heading':
            continue                                   # text the reviewer placed as an insert: outside every strand
        else:
            key = strand_of(b, boxes)
        if b['kind'] == 'heading' or b.get('opener_for'):
            if not (key == 'main' and b.get('heading_level_source') in BOX_LABELS):
                last.pop(key, None)                    # a heading starts new text in its own context only
            continue                                   # (a box's label «ΕΡΩΤΗΣΗ 6-2» is not a heading of the course
                                                       # text: the course paragraph it interrupts still continues)
        if b['id'] in inherited:
            continue                                   # an equation (any reading of it) is not a text part: the
                                                       # sentence runs through it, never ends or resumes in it
        if b['kind'] in NEVER_CONTINUES and not (b['kind'] == 'excerpt' and b['flow'] == 'main'):
            continue                                   # an excerpt with text in the course text IS text: the text a
                                                       # continuation resumes may be one (never skipped over)
        b['strand'] = key
        prev = (target, pos[target['id']]) if target is not None else last.get(key)
        forced = b.get('continues_override')          # the reviewer's decision (set_continuation) beats the test
        if target is None and forced is not False and (prev is None or _closed(prev[0])):
            other = open_elsewhere(b, key, last)       # its own strand has no open paragraph: another strand's?
            if other is not None and forced:
                prev, key = other, adopt(b, other[0])
                b['strand'] = key
            elif other is not None and starts_mid_sentence(_text(b)):
                b['continue_hint'] = other[0]['id']
        if prev is not None and (forced if forced is not None else continues(_text(prev[0]), _text(b))):
            a = prev[0]
            old = by_id.get(a['relations'].get('continues_in'))
            if old is not None and old is not b:       # the reviewer's link replaces the automatic one
                for k in ('continues_from', 'interrupted_by', 'continues_strand'):
                    old['relations'].pop(k, None)
            a['relations']['continues_in'] = b['id']
            b['relations']['continues_from'] = a['id']
            b['relations']['continues_strand'] = key
            breaks, seen = [], set()
            for x in blocks[prev[1] + 1:i]:
                if x.get('flow') == 'furniture':
                    continue
                k = strand(x)
                if k == key:
                    if x.get('flow') == 'insert' and x['kind'] not in EQUATION_KINDS and x['id'] not in inherited:   # a formula is part of the
                        breaks.append(x['id'])                                         # text: it interrupts nothing
                elif k not in seen:
                    seen.add(k)
                    breaks.append(('excursus:' + k[2:]) if k.startswith('x:') else ('box:' + k[2:]) if k != 'main' else 'course')
            if b['page'] != a['page']:
                breaks.append(f'page:{a["page"]}->{b["page"]}')
            if breaks:
                b['relations']['interrupted_by'] = breaks
        last[key] = (b, i)
