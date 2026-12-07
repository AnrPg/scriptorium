"""Use cases — checked pages (adapters.check_store, pipeline.freeze).

A page counts as checked when the reviewer presses the button or the key, or stays on it for a few seconds
(dwell). Checking records what the reviewer sees on the page then; later rebuilds keep it and turn the machine's
new opinions into proposals: accept (event check_accept: the new value from then on, undoable) or keep the old
one (suggestion_dismiss: the proposal stops showing).
"""
from __future__ import annotations

from ...adapters.check_store import VIA, CheckStore
from ...pipeline import freeze
from .base import ServiceBase, ServiceError


class ChecksService(ServiceBase):
    def check_page(self, book_id: str, page: int, checked: bool = True, via: str = 'button', actor='reviewer') -> dict:
        b = self._book(book_id)
        page = int(page)
        if via not in VIA or via == 'migration':
            raise ServiceError('via must be button, key or dwell')
        c = b.canonical() or {}
        if page in set(b.removed_pages()) or page not in set((c.get('source') or {}).get('pages_processed') or []):
            raise ServiceError('only a processed page can be checked')
        snap = None
        if checked:
            blocks = [x for x in b.seen_blocks() if x['page'] == page]
            snap = freeze.snapshot(blocks)
        rec = CheckStore(b.dir).record(page, checked, via, snap, (c.get('human') or {}).get('last_seq', 0),
                                       (c.get('run') or {}).get('built_utc'), actor=actor)
        now = CheckStore(b.dir).get(page) or {}
        return {'page': page, 'changed': rec is not None, 'checked': bool(now.get('checked')), 'via': now.get('via'),
                'ts': now.get('ts')}

    def checks(self, book_id: str) -> dict:
        """The checked pages, the open proposals on them and the structure changes of the last rebuild there
        (from the projection; proposals dismissed or accepted since are left out at once)."""
        b = self._book(book_id)
        c = b.canonical() or {}
        st = b.events.state()
        done = set(st['dismissed']) | {e.get('key') for e in st['history']
                                       if e.get('type') == 'check_accept' and e['seq'] in st['applies']}
        rep = c.get('checks') or {}
        store = CheckStore(b.dir).all()
        return {'pages': {str(p): {k: r.get(k) for k in ('checked', 'via', 'ts')} for p, r in store.items()},
                'proposals': [x for x in rep.get('proposals') or [] if x['key'] not in done],
                'changes': rep.get('changes') or [], 'built': (c.get('run') or {}).get('built_utc')}

    def resolve_checks(self, book_id: str, keys: list[str], accept: bool, actor='reviewer') -> dict:
        """Accept (the machine's new value) or keep (the state seen at the check) the proposals `keys`: one step."""
        b = self._book(book_id)
        open_ = {x['key']: x for x in self.checks(book_id)['proposals']}
        picked = [open_[k] for k in dict.fromkeys(keys or []) if k in open_]
        if not picked:
            raise ServiceError('unknown proposal (rebuilt meanwhile? reload)')
        if accept:
            evs = [{'type': 'check_accept', 'page': x['page'], 'field': x['field'], 'token': x['token'], 'key': x['key'],
                    **({'block_id': x['block_id']} if x['block_id'] else {})} for x in picked]
        else:
            evs = [{'type': 'suggestion_dismiss', 'key': x['key']} for x in picked]
        self._append(b, *evs, actor=actor)
        n = len(picked)
        self._reproject(b, f'Ελεγμένες σελίδες: {n} {"αποδοχ" if accept else "διατήρησ"}{"ή" if n == 1 else "ές"}')
        return {'resolved': n, 'accepted': accept}

