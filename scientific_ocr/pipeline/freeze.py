"""Stage: CHECKED PAGES keep what the reviewer saw (adapters.check_store records it; this module applies it).

A rebuild recomputes everything from the raw OCR, the code and the reviewer's events. Explicit decisions always
replay, but what the reviewer accepted by LOOKING at a page (nothing to correct) used to be recomputed too: a code
change could move a segment out of the text, re-read it or reorder it on a page already reviewed. On a checked
page the PAGE-LOCAL state is now frozen at what the reviewer saw:
    content   the machine reading and kind of each segment (reviewer values replay on top, as always)
    order     the reading order of the page
    caption   which figure each caption belongs to
    excluded  in the text or out of it as page furniture (header, footer, page number, background)
    flow      main text or insert
The STRUCTURE stays computed for the whole book (heading levels, continuations across pages, boxes, sections,
where inserts are placed): it depends on other pages; its changes on checked pages are listed (report).
When the machine would now say something else, the old state is KEPT and the difference becomes a proposal the
reviewer accepts (event check_accept: the new value from then on) or dismisses (keeps the old one, quietly).
A segment the reviewer acted on after the check (any event naming it, or a key that resolves to it) is not
frozen: the reviewer's newer intent wins; the next check of the page takes the new state. A change of segment
boundaries cannot be undone here: it is reported (segments) so the reviewer looks at the page again.
Pure functions over blocks and records; nothing is written here.
"""
from __future__ import annotations

import copy
import hashlib
import json

from ..core.decisions import page_of
from ..core.model import ID_TOKEN, content_hash
from ..core.reasons import flag
from .overlay import Stale, _associate_caption, _detach_caption
from .structure import key as skey

FIELDS = ('content', 'order', 'caption', 'excluded', 'flow', 'segments')
_WHOLE_PAGE = {'region_add', 'region_remove', 'merge_add', 'merge_remove', 'block_hide', 'block_show',
               'page_profile', 'page_remove', 'page_restore'}
_TEXT_EVENTS = {'rule_add', 'rule_remove', 'glyph_map'}      # change the machine reading where they apply
_KEYED = ('key', 'group_id', 'excursus_id', 'merge_id', 'region_id', 'entity_key')


def _tok(x) -> str:
    return hashlib.sha1(json.dumps(x, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def unprofiled(chosen: dict) -> dict:
    """The reading before the output profile's text policy (pipeline.profile keeps it in profile_source): the
    profile is applied after the decisions, on every build — it is not part of what is frozen."""
    if 'profile_source' not in chosen:
        return chosen
    return {**{k: v for k, v in chosen.items() if k != 'profile_source'}, 'text': chosen['profile_source']}


def _snippet(chosen: dict | None, n: int = 160) -> str:
    c = chosen or {}
    if c.get('type') == 'text':
        return ' '.join((c.get('text') or '').split())[:n]
    if c.get('type') == 'latex':
        return '$' + (c.get('latex') or '')[:n] + '$'
    return {'image_only': '[εικόνα]', 'unresolved': '[δυσανάγνωστο]'}.get(c.get('type'), f'[{c.get("type")}]')


# ---------------------------------------------------------------- snapshot (what the reviewer sees on a page)
def snapshot(blocks: list[dict]) -> dict:
    """The page-local state of ONE page as shown (its segments in reading order, from the projection or the
    page preview). The machine side of each field (before the reviewer's decisions, which replay anyway) when
    the projection recorded it (b['machine']); for a book built before that, a field touched by a decision is
    unknown (None / absent) and is not frozen."""
    own = [b for b in blocks if not b.get('merged_from')]            # a merged segment is the reviewer's own
    out = {'blocks': {}, 'order': None}
    if own and all('machine' in b for b in own):        # (a book built before: the order shown is the final one,
        out['order'] = [b['id'] for b in sorted(own, key=lambda b: b['machine'].get('order') or 0)]
        out['order_source'] = 'machine'
    # which later stages rearrange — captions next to their figure —, not the machine's: not frozen until checked again)
    for b in own:
        m = b.get('machine')
        decided = [d.get('action') for d in b.get('decisions') or []]
        rec: dict = {'h': b.get('auto_hash')}
        if m is not None:
            mc = m.get('chosen') or unprofiled(b['chosen'])
            rec['h'] = content_hash(mc)
            rec['value'] = {'chosen': mc, 'kind': m['kind'], 'original_kind': m.get('original_kind'),
                            'review': m.get('review'), 'display_crop': m.get('display_crop'), 'reasons': m.get('reasons')}
            rec['caption_for'], rec['inferred'] = m.get('caption_for'), m.get('inferred')
        else:                                                         # built before b['machine'] existed
            plain = all(a == 'approve' for a in decided)
            rec['value'] = {'chosen': unprofiled(b['chosen']), 'kind': b['kind'], 'original_kind': b.get('original_kind'),
                            'review': None if decided else b.get('review'),
                            'display_crop': None if decided else b.get('display_crop'),
                            'reasons': b.get('machine_reasons')} if plain else None
            if not any(a in ('associate_caption', 'detach_caption', 'associate_group_caption') for a in decided):
                rec['caption_for'] = (b.get('relations') or {}).get('caption_for')
                rec['inferred'] = (b.get('relations') or {}).get('inferred')
        rec['excluded'] = (b.get('excluded') or {}).get('as') if b.get('excluded') else None
        rec['role'] = b.get('role')
        if b.get('flow') in ('main', 'insert') and not b.get('flow_override') or b.get('flow_frozen'):
            rec['flow'] = b['flow']
        out['blocks'][b['id']] = rec
    return out


# ---------------------------------------------------------------- the plan of one build
class Plan:
    """The checked pages, what each froze, and which segments the reviewer acted on since (not frozen)."""

    def __init__(self, checks: dict[int, dict], human: dict, prev: dict | None = None):
        self.checks = {int(p): r for p, r in (checks or {}).items() if r.get('checked') and r.get('snapshot')}
        self.human = human
        self.proposals: list[dict] = []
        self.accepted = {(e.get('block_id') or f'p{e["page"]}', e['field']): e['token']
                         for e in self._live('check_accept')}
        self.pre: dict[str, tuple] = {}
        self._suspend(prev or {})

    def __bool__(self):
        return bool(self.checks)

    def _live(self, t):
        applies = self.human.get('applies') or set()
        return [e for e in self.human.get('history') or [] if e.get('type') == t and e['seq'] in applies]

    def _suspend(self, prev: dict) -> None:
        """Per checked page: the segments named by a reviewer event recorded after the check's snapshot (directly,
        or through a key / group / entity / excursus id that names them in the previous projection), and whether
        the whole page (regions, merges, hidden boxes, OCR settings) or its text (book rules) changed since."""
        self.ids: dict[int, set] = {p: set() for p in self.checks}
        self.page_all: dict[int, bool] = {p: False for p in self.checks}
        self.text_all: dict[int, bool] = {p: False for p in self.checks}
        self.moved: dict[int, bool] = {p: False for p in self.checks}
        if not self.checks:
            return
        first = min(r.get('as_of') or 0 for r in self.checks.values())
        hist = self.human.get('history') or []
        by_seq = {e['seq']: e for e in hist}
        later = [e for e in hist if e['seq'] > first and e.get('type') != 'check_accept']
        if not later:
            return
        index = _key_index(prev)
        for e in later:
            for x in [e] + [by_seq[t] for t in e.get('targets') or [] if t in by_seq]:
                ids = set(ID_TOKEN.findall(json.dumps({k: v for k, v in x.items() if k not in ('value', 'note')})))
                ids = {f'p{p}_{h}' for p, h in ids}
                for k in _KEYED:
                    if isinstance(x.get(k), str):
                        ids |= index.get(x[k], set())
                pages = {int(p) for p in (x.get('pages') or []) if isinstance(p, int)}
                if isinstance(x.get('page'), int):
                    pages.add(x['page'])
                for k in ('region', 'merge'):
                    if isinstance(x.get(k), dict) and x[k].get('page') is not None:
                        pages.add(int(x[k]['page']))
                for p, r in self.checks.items():
                    if e['seq'] <= (r.get('as_of') or 0):
                        continue
                    own = {i for i in ids if page_of(i) == p}
                    self.ids[p] |= own
                    if x.get('type') in _WHOLE_PAGE and (p in pages or own):
                        self.page_all[p] = True
                    if x.get('type') in _TEXT_EVENTS and (p in pages or not isinstance(x.get('pages'), list)):
                        self.text_all[p] = True
                    if x.get('action') == 'move_after_block' and own:
                        self.moved[p] = True

    # ---------------------------------------------------------------- helpers
    def snap(self, b: dict) -> dict | None:
        """The snapshot of a segment on a checked page, None when it is not frozen (not checked, new, acted on)."""
        r = self.checks.get(b['page'])
        if r is None or self.page_all.get(b['page']) or b['id'] in self.ids.get(b['page'], ()):
            return None
        return r['snapshot']['blocks'].get(b['id'])

    def _propose(self, page, block_id, field, token, before, after, kept=True):
        subj = block_id or f'p{page}'
        if self.accepted.get((subj, field)) == token:
            return False
        self.proposals.append({'key': skey(f'doc:checked:{field}', [subj, token]), 'page': page, 'block_id': block_id,
                               'field': field, 'token': token, 'before': before, 'after': after, 'kept': kept})
        return True


def _key_index(prev: dict) -> dict[str, set]:
    """key / id -> the segments it names, in the previous projection (what the reviewer acted on was shown there)."""
    out: dict[str, set] = {}

    def walk(x):
        if isinstance(x, dict):
            ids = set()
            for f in ('blocks', 'members'):
                if isinstance(x.get(f), list):
                    ids |= {i for i in x[f] if isinstance(i, str)}
            if isinstance(x.get('block_id'), str):
                ids.add(x['block_id'])
            if ids:
                for f in ('key', 'id'):
                    if isinstance(x.get(f), str):
                        out.setdefault(x[f], set()).update(ids)
            for v in x.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk({k: v for k, v in prev.items() if k not in ('blocks', 'checks')})   # (keeping a proposal is not an edit)
    for b in prev.get('blocks') or []:
        k = (b.get('excluded') or {}).get('key')
        if k:
            out.setdefault(k, set()).add(b['id'])
        for k in ('excursus', 'excursus_root'):
            if isinstance(b.get(k), str):
                out.setdefault(b[k], set()).add(b['id'])
    return out


# ---------------------------------------------------------------- page-local fields (before the machine result is sealed)
def page_local(blocks: list[dict], plan: Plan, ignore: frozenset = frozenset()) -> None:
    """Content, captions and order of checked pages back to the snapshot; segment changes reported. Runs after the
    machine stages (engines, rules, specialised models) and BEFORE the result is sealed: what is restored is the
    machine result the reviewer's decisions were taken on. `ignore`: segments the reviewer's merges consume."""
    if not plan:
        return
    by_id = {b['id']: b for b in blocks}
    ctx = {'by_id': by_id, 'blocks': blocks}
    for p, rec in plan.checks.items():
        page = [b for b in blocks if b['page'] == p]
        if not page:
            continue
        snap = rec['snapshot']
        known = set(snap['blocks'])
        now = {b['id'] for b in page} - ignore
        if known != now and not plan.page_all[p]:
            plan._propose(p, None, 'segments', _tok(sorted(now)),
                          f'{len(known - now)} τμήματα που είχες δει δεν υπάρχουν πια',
                          f'{len(now - known)} νέα τμήματα', kept=False)
        for b in page:
            s = plan.snap(b)
            if s is None:
                continue
            if s.get('h') != content_hash(b['chosen']) or (s.get('value') or {}).get('kind', b['kind']) != b['kind']:
                if plan.text_all[p]:
                    pass                                  # a book rule recorded since: the reviewer's own change
                else:
                    v = s.get('value')
                    tok = _tok([content_hash(b['chosen']), b['kind']])
                    if plan._propose(p, b['id'], 'content', tok, _snippet(v and v['chosen']) if v else '(άγνωστο)',
                                     _snippet(b['chosen']), kept=v is not None) and v is not None:
                        _restore_content(b, v)
            if 'caption_for' in s and s['caption_for'] != b['relations'].get('caption_for'):
                tok = b['relations'].get('caption_for') or 'none'
                if plan._propose(p, b['id'], 'caption', tok, s['caption_for'] or 'χωρίς σχήμα', b['relations'].get('caption_for') or 'χωρίς σχήμα'):
                    try:
                        if s['caption_for'] is None:
                            _detach_caption(b, {}, ctx)
                        else:
                            _associate_caption(b, {'figure_id': s['caption_for']}, ctx)
                        b['relations']['inferred'] = s.get('inferred')
                        b.setdefault('frozen', []).append('caption')
                    except Stale:
                        plan.proposals[-1]['kept'] = False
        order = snap.get('order') if snap.get('order_source') == 'machine' else None   # (older records: the final order)
        if order and not plan.moved[p] and not plan.page_all[p]:
            idx = {i: n for n, i in enumerate(order)}
            cur = [b for b in page if b['id'] in idx]
            want = sorted(cur, key=lambda b: idx[b['id']])
            if [b['id'] for b in cur] != [b['id'] for b in want]:
                if plan._propose(p, None, 'order', _tok([b['id'] for b in cur]), 'η σειρά που είχες δει',
                                 'νέα σειρά ανάγνωσης'):
                    _reorder(blocks, page, want, idx)


def _restore_content(b: dict, v: dict) -> None:
    b['chosen'] = copy.deepcopy(v['chosen'])
    b['kind'] = v['kind']
    if v.get('original_kind'):
        b['original_kind'] = v['original_kind']
    else:
        b.pop('original_kind', None)
    if v.get('review'):
        b['review'] = v['review']
    if v.get('display_crop') is not None:
        b['display_crop'] = v['display_crop']
    if v.get('reasons') is not None:
        b['reasons'] = list(v['reasons'])
    b.setdefault('frozen', []).append('content')


def _reorder(blocks: list[dict], page: list[dict], want: list[dict], idx: dict) -> None:
    """The page's known segments in the snapshot order, in the slots they hold now (new ones stay where they are)."""
    it = iter(want)
    new = [next(it) if b['id'] in idx else b for b in page]
    first = blocks.index(page[0])
    blocks[first:first + len(page)] = new


def seal(blocks: list[dict]) -> None:
    """The machine side of each segment, recorded with the sealed result (the snapshot of a later check reads it):
    kind, review, crop, reasons, order on its page, caption link — and the reading itself (dropped at the end of
    the build when the reviewer's decisions left it as it is: compact)."""
    order: dict[int, int] = {}
    for b in blocks:
        order[b['page']] = order.get(b['page'], 0) + 1
        rel = b.get('relations') or {}
        b['machine'] = {'kind': b['kind'], 'original_kind': b.get('original_kind'), 'review': b['review'],
                        'display_crop': b.get('display_crop'), 'reasons': list(b['reasons']), 'order': order[b['page']],
                        'caption_for': rel.get('caption_for'), 'inferred': rel.get('inferred'),
                        'chosen': copy.deepcopy(b['chosen'])}


def compact(blocks: list[dict]) -> None:
    for b in blocks:
        m = b.get('machine')
        if m and content_hash(m.get('chosen') or {}) == content_hash(unprofiled(b['chosen'])):
            m.pop('chosen', None)


# ---------------------------------------------------------------- book-wide stages on page-local fields
def before_structure(blocks: list[dict], plan: Plan) -> None:
    """Before furniture: the state to give back to a segment the machine now takes out of the text."""
    if not plan:
        return
    for b in blocks:
        s = plan.snap(b)
        if s is None:
            continue
        plan.pre[b['id']] = (b.get('role'), b['review'], b.get('display_crop'), list(b['reasons']))


def furniture(blocks: list[dict], plan: Plan, fixes: list[dict]) -> list[dict]:
    """After furniture/fills: a segment of a checked page stays in or out of the text as the reviewer saw it."""
    if not plan:
        return fixes
    drop = set()
    for b in blocks:
        s = plan.snap(b)
        if s is None or 'excluded' not in s:
            continue
        now = (b.get('excluded') or {}).get('as') if b.get('excluded') else None
        if bool(now) == bool(s['excluded']):
            continue
        if not plan._propose(b['page'], b['id'], 'excluded', now or 'none', _out_el(s['excluded']), _out_el(now)):
            continue
        if now:                                           # the machine now takes it out: it stays in the text
            drop.add(b['excluded'].get('key'))
            b.pop('excluded', None)
            _, review, crop, reasons = plan.pre.get(b['id'], (None, b['review'], b.get('display_crop'), b['reasons']))
            b['role'], b['review'], b['display_crop'], b['reasons'] = s.get('role'), review, crop, list(reasons)
        else:                                             # the machine now keeps it: it stays out
            b['role'] = s.get('role') or 'page_header'
            b['excluded'] = {'as': s['excluded'], 'key': None, 'signals': ['checked'], 'frozen': True}
            flag(b, 'EXCLUDED_AS_PAGE_FURNITURE', side='checked', signals=['checked'])
            b['review'], b['display_crop'] = 'not_needed', False
        b.setdefault('frozen', []).append('excluded')
    return [f for f in fixes if f.get('key') not in drop] if drop else fixes


def flows(blocks: list[dict], plan: Plan) -> bool:
    """After the final flow: a segment of a checked page whose flow (main text / insert) is not the one the reviewer
    saw gets it back (as a flow override marked flow_frozen; the automatic one in flow_machine) and the difference
    is proposed. True when something was given back: the caller runs the flow again (continuations, strands)."""
    if not plan:
        return False
    again = False
    for b in blocks:
        s = plan.snap(b)
        if s is None or b.get('flow_override') in ('main', 'insert') or b.get('flow') not in ('main', 'insert'):
            continue
        want = plan.accepted.get((b['id'], 'flow')) or s.get('flow')
        if want not in ('main', 'insert') or want == b['flow']:
            continue
        if not plan._propose(b['page'], b['id'], 'flow', b['flow'], _FLOW_EL[want], _FLOW_EL[b['flow']]):
            continue
        b['flow_machine'], b['flow_override'], b['flow_frozen'] = b['flow'], want, True
        b.setdefault('frozen', []).append('flow')
        again = True
    return again


_FLOW_EL = {'main': 'κύριο κείμενο', 'insert': 'παρεμβολή', 'furniture': 'εκτός εξόδου'}


def _out_el(kind) -> str:
    return f'εκτός εξόδου ({kind})' if kind else 'στο κείμενο'


# ---------------------------------------------------------------- report
def report(plan: Plan, checks: dict[int, dict], prev: dict, blocks: list[dict], dismissed=frozenset()) -> dict:
    """For the projection: the checked pages, the open proposals (dismissed ones left out: kept quietly) and the
    STRUCTURE changes this build made on checked pages (heading level, continuation), against the previous one."""
    pages = {str(p): {'via': r.get('via'), 'ts': r.get('ts')} for p, r in checks.items() if r.get('checked')}
    by_id = {b['id']: b for b in blocks}
    for x in plan.proposals:
        b = by_id.get(x['block_id']) if x['block_id'] else None
        x['subject'] = _snippet(b['chosen'], 80) if b else ''
    proposals = [x for x in plan.proposals if x['key'] not in dismissed]
    changes = []
    old = {b['id']: b for b in prev.get('blocks') or [] if str(b['page']) in pages}
    for b in blocks:
        o = old.get(b['id'])
        if o is None:
            continue
        lv = lambda x: x.get('heading_level') if x['kind'] == 'heading' and not x.get('excluded') else None
        if lv(o) != lv(b) and b.get('heading_level_source') != 'human':
            changes.append({'page': b['page'], 'block_id': b['id'], 'what': 'level', 'before': lv(o), 'after': lv(b),
                            'subject': _snippet(b['chosen'], 80)})
        cf = lambda x: (x.get('relations') or {}).get('continues_from')
        if cf(o) != cf(b) and b.get('continues_override') is None:
            changes.append({'page': b['page'], 'block_id': b['id'], 'what': 'continuation', 'before': cf(o),
                            'after': cf(b), 'subject': _snippet(b['chosen'], 80)})
    return {'pages': pages, 'proposals': proposals, 'changes': changes}
