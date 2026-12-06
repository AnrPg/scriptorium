"""Stage: excursus (παρέκβαση) annotation and suggestions.

An excursus is a stretch of the book intercalated into the course text — a historical note, applications, an
appendix of another science — on one or several pages, or on part of a page. The reviewer states only its two
ENDS (first and last segment); every segment between them in the book's reading order belongs to it, so the
excursus survives merges, new regions and re-OCR of what lies inside.

Consequences (other stages):
  * reading flow (pipeline.flow): an excursus is its own STRAND — a paragraph of the course text interrupted by four
    pages of excursus continues the course paragraph before it, not the excursus' last text, and text inside the
    excursus continues text of the same excursus;
  * outputs (pipeline.reading): never inside the course text — at the end of its section (right before the next
    title, like a picture's caption: 'inplace'), at the end of the chapter, at the end of the book, or left out;
    the interrupted course paragraph is joined in every case;
  * parts: an excursus that course text interrupts and that resumes later (pages later, too) is marked as parts —
    each later part `continues` the previous one; they read as one (one strand, one box, the first part's
    placement), the later parts right after the first (_link_parts).

Suggestions: a course paragraph that stops mid-sentence and resumes (lowercase) only after one or more pages
whose text does not continue it marks the pages between as a likely excursus.

Automatic excursus (from_entities): an entity of a kind that IS an excursus by nature (a historical note, a
biography) becomes one — a HINT with evidence, never a guess: the reviewer verified the entity, or its boundary is
independent evidence (a drawn box, a section, an engine element) detected with high/medium confidence. It reads in
its own strand like any excursus; the reviewer's excursus always win (an automatic one overlapping them is not
made); «Δεν είναι παρέκβαση» dismisses it (its id is the dismissal key) and changing it makes it the reviewer's.
"""
from __future__ import annotations

import hashlib
import re

from ..core.decisions import page_of
from ..core.model import chosen_text, ref

PLACEMENTS = ('inplace', 'chapter_end', 'book_end', 'remove')
ENTITY_EXCURSUS = {'history': 'history', 'biography': 'biography'}     # entity type -> excursus type
EVIDENT_GRANULARITY = {'box', 'section', 'part', 'block'}
EVIDENT_CONFIDENCE = {'high', 'medium'}
_LABEL_PREFIX = re.compile(r'^\W*(?:ιστορικ\w*\s+αναδρομ\w*|βιογραφ\w*)\W*', re.I)
SUGGEST_MAX_GAP_PAGES = 6          # an excursus longer than this is not looked for (resumption too far to be sure)
TEXT_KINDS = {'paragraph', 'list_item'}


def _flowing(blocks: list[dict]) -> list[dict]:
    return [b for b in blocks if not b.get('excluded')]


def _resolve(end: str | None, merged_into: dict, by_id: dict, flow: list[dict], last: bool) -> int | None:
    """Index in `flow` of an end segment: followed into a merge; a segment that no longer exists falls back to the
    first (or last) segment of its page, so the excursus keeps its pages."""
    end = merged_into.get(end, end)
    idx = {b['id']: i for i, b in enumerate(flow)}
    if end in idx:
        return idx[end]
    page = page_of(end)
    on_page = [i for i, b in enumerate(flow) if b['page'] == page]
    return (on_page[-1] if last else on_page[0]) if on_page else None


def from_entities(blocks: list[dict], entities: list[dict], dismissed: set) -> list[dict]:
    """The automatic excursus of the book's entities (module doc): first and last member in book order."""
    pos = {b['id']: i for i, b in enumerate(_flowing(blocks))}
    out = []
    for e in entities or []:
        xtype = ENTITY_EXCURSUS.get(e.get('type'))
        if not xtype:
            continue
        evident = e.get('verified') or (e.get('granularity') in EVIDENT_GRANULARITY
                                        and e.get('confidence') in EVIDENT_CONFIDENCE)
        members = sorted((m for m in e.get('members') or [] if m in pos), key=pos.get)
        xid = 'xe' + hashlib.sha1(str(e.get('key')).encode()).hexdigest()[:10]
        if not evident or not members or xid in dismissed:
            continue
        name = _LABEL_PREFIX.sub('', re.sub(r'[*_#]', '', e.get('label') or '')).strip()[:120]
        out.append({'id': xid, 'first': members[0], 'last': members[-1], 'type': xtype, 'name': name,
                    'placement': 'inplace', 'source': 'entity', 'entity': e.get('key')})
    return out


def annotate(blocks: list[dict], excursus: list[dict], merged_into: dict[str, str],
             auto: list[dict] | None = None) -> list[dict]:
    """Mutates blocks (b['excursus'] = id); returns the canonical excursus list (members resolved, in book order).
    Overlaps: the excursus that starts first keeps the shared segments. `auto` (from_entities) after the reviewer's:
    one that overlaps an excursus already made, or the reviewer's own with the same id, is left out."""
    for b in blocks:
        b.pop('excursus', None)
        b.pop('excursus_root', None)
    flow = _flowing(blocks)
    by_id = {b['id']: b for b in flow}
    out = []
    own = {x['id'] for x in excursus}
    for x in auto or []:
        if x['id'] in own:
            continue
        a = _resolve(x['first'], merged_into, by_id, flow, last=False)
        z = _resolve(x['last'], merged_into, by_id, flow, last=True)
        if a is not None and z is not None and a <= z and not any(b.get('excursus') for b in flow[a:z + 1]) \
                and not _overlaps(excursus, a, z, merged_into, by_id, flow):
            for b in flow[a:z + 1]:
                b['excursus'] = x['id']
            members = [b['id'] for b in flow[a:z + 1]]
            out.append({**_public(x), 'members': members, 'pages': sorted({b['page'] for b in flow[a:z + 1]}),
                        'first_id': flow[a]['id'], 'last_id': flow[z]['id'], 'broken': False})
    for x in excursus:
        a = _resolve(x.get('first'), merged_into, by_id, flow, last=False)
        z = _resolve(x.get('last'), merged_into, by_id, flow, last=True)
        if a is None or z is None or z < a:
            out.append({**_public(x), 'members': [], 'pages': [], 'broken': True})
            continue
        members = [b['id'] for b in flow[a:z + 1] if not b.get('excursus')]
        for m in members:
            by_id[m]['excursus'] = x['id']
        out.append({**_public(x), 'members': members, 'pages': sorted({by_id[m]['page'] for m in members}),
                    'first_id': flow[a]['id'], 'last_id': flow[z]['id'], 'broken': False})
    out.sort(key=lambda e: (e['pages'][0] if e['pages'] else 1e9))
    _link_parts(out, by_id)
    return out


def _link_parts(out: list[dict], by_id: dict) -> None:
    """An excursus interrupted by course text and resumed further on (even pages later) is ONE excursus in PARTS:
    the later part names the part it continues (`continues`). Every part takes the placement of the first (its
    `root`); the root lists its `parts` in book order; members of every part carry `excursus_root`, the strand
    they read in (pipeline.flow: a sentence cut at the end of part 1 continues in part 2). A link to an unknown,
    later or broken part, or one that would make a loop, is ignored (`continues_broken`)."""
    by_x = {x['id']: x for x in out}
    order = {x['id']: i for i, x in enumerate(out)}
    for x in out:
        prev = by_x.get(x.get('continues'))
        if x.get('continues') and (prev is None or prev['broken'] or x['broken'] or order[prev['id']] >= order[x['id']]):
            x['continues_broken'] = True
    def root(x, seen=()):
        prev = by_x.get(x.get('continues')) if not x.get('continues_broken') else None
        return x if prev is None or prev['id'] in seen else root(prev, seen + (x['id'],))
    for x in out:
        r = root(x)
        if r is not x:
            x['root'], x['placement'] = r['id'], r['placement']
            r.setdefault('parts', []).append(x['id'])
    for x in out:
        if x.get('parts'):
            for xid in [x['id']] + x['parts']:
                for m in by_x[xid]['members']:
                    if m in by_id:
                        by_id[m]['excursus_root'] = x['id']


def _overlaps(excursus, a, z, merged_into, by_id, flow) -> bool:
    """[a, z] meets one of the reviewer's excursus."""
    for x in excursus:
        xa = _resolve(x.get('first'), merged_into, by_id, flow, last=False)
        xz = _resolve(x.get('last'), merged_into, by_id, flow, last=True)
        if xa is not None and xz is not None and not (z < xa or a > xz):
            return True
    return False


def _public(x: dict) -> dict:
    out = {'id': x['id'], 'type': x.get('type') or 'other', 'name': x.get('name') or '',
           'placement': x.get('placement') if x.get('placement') in PLACEMENTS else 'inplace',
           'first': x.get('first'), 'last': x.get('last')}
    if x.get('source'):
        out['source'], out['entity'] = x['source'], x.get('entity')
    if x.get('continues'):
        out['continues'] = x['continues']
    return out


def suggest(blocks: list[dict], dismissed: set, continues) -> list[dict]:
    """Pages that interrupt a course paragraph: the last course paragraph of page p stops mid-sentence (and was
    linked to nothing), the first course paragraph of page q > p+1 continues it, and no page between continues
    it. The suggested excursus spans the segments between the two."""
    flow = [b for b in _flowing(blocks) if b.get('flow') != 'furniture']
    idx = {b['id']: i for i, b in enumerate(flow)}
    course = [b for b in flow if b.get('flow') == 'main' and not b.get('excursus') and b['kind'] in TEXT_KINDS
              and chosen_text(b)]
    first_of, last_of = {}, {}
    for b in course:
        first_of.setdefault(b['page'], b)
        last_of[b['page']] = b
    out = []
    for p, last in sorted(last_of.items()):
        if last['relations'].get('continues_in'):
            continue
        for q in range(p + 1, p + SUGGEST_MAX_GAP_PAGES + 2):
            f = first_of.get(q)
            if f is None:
                continue
            if not continues(chosen_text(last), chosen_text(f)):
                continue                                   # this page starts its own text: keep looking further
            if f['relations'].get('continues_from'):
                continue                                   # it continues text of the gap itself (the excursus' own)
            if q >= p + 2:
                a, z = idx[last['id']] + 1, idx[f['id']] - 1
                if a <= z:
                    key = 'xs' + hashlib.sha1(f'{ref(last["id"])}>{ref(f["id"])}'.encode()).hexdigest()[:10]
                    if key not in dismissed:
                        out.append({'key': key, 'first': flow[a]['id'], 'last': flow[z]['id'],
                                    'pages': sorted({flow[a]['page'], flow[z]['page']}), 'interrupted': last['id'],
                                    'resumes': f['id'], 'segments': z - a + 1,
                                    'explanation_el': f'Η παράγραφος της σ. {p} σταματά στη μέση και συνεχίζει στη '
                                                      f'σ. {q}: ό,τι υπάρχει ανάμεσα μοιάζει με παρέκβαση.'})
            break
    best: dict[str, dict] = {}                     # one resumption continues ONE paragraph: the nearest claim wins
    for x in out:
        if x['resumes'] not in best or x['segments'] < best[x['resumes']]['segments']:
            best[x['resumes']] = x
    return [x for x in out if best[x['resumes']] is x]
