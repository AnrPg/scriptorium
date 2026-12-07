"""Check store: which pages the reviewer has CHECKED, with what they saw then (pipeline.freeze).

A page is checked when the reviewer says so (button, key) or stays on it (dwell). The record keeps a SNAPSHOT of
the page's page-local state as shown at that moment; a rebuild keeps that state (pipeline.freeze) and turns any
change the machine would make into a proposal. Checking is not an edit of the book: it lives beside the event log
(checks/pNNNN.json = the page's latest record, checks.jsonl = the audit trail without snapshots), so it never
shows as a pending change, never enters undo/redo and never makes the open views reload.
An explicit «not checked» (button, key) sticks: dwelling on the page does not check it again.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .storage import atomic_write, read_json

DIR = 'checks'
LOG = 'checks.jsonl'
EXPLICIT = ('button', 'key')
VIA = EXPLICIT + ('dwell', 'migration')


class CheckStore:
    def __init__(self, book_dir: Path):
        self.dir = book_dir / DIR
        self.log = book_dir / LOG

    def path(self, page: int) -> Path:
        return self.dir / f'p{int(page):04d}.json'

    def get(self, page: int) -> dict | None:
        return read_json(self.path(page))

    def all(self) -> dict[int, dict]:
        """{page: latest record} (checked or not)."""
        out = {}
        if self.dir.exists():
            for f in self.dir.glob('p*.json'):
                m = re.fullmatch(r'p(\d+)', f.stem)
                rec = read_json(f) if m else None
                if rec:
                    out[int(m[1])] = rec
        return out

    def checked(self) -> dict[int, dict]:
        """{page: record} of the pages checked now."""
        return {p: r for p, r in self.all().items() if r.get('checked')}

    def exists(self) -> bool:
        return self.dir.exists()

    def record(self, page: int, checked: bool, via: str, snapshot: dict | None = None, as_of: int = 0,
               built: str | None = None, actor: str = 'reviewer') -> dict | None:
        """Write the page's record. Returns it, or None when nothing changed (same state, same snapshot) or when a
        dwell would undo the reviewer's explicit «not checked»."""
        if via not in VIA:
            raise ValueError(f'via must be one of {VIA}')
        old = self.get(page) or {}
        if via == 'dwell' and old and not old.get('checked') and old.get('via') in EXPLICIT:
            return None
        if checked and old.get('checked') and old.get('snapshot') == snapshot and old.get('as_of') == as_of:
            return None
        if not checked and old and not old.get('checked'):
            return None
        ts = datetime.now(timezone.utc).isoformat(timespec='seconds')
        rec = {'page': int(page), 'checked': checked, 'via': via, 'ts': ts, 'actor': actor,
               **({'as_of': as_of, 'built': built, 'snapshot': snapshot} if checked else {})}
        self.dir.mkdir(parents=True, exist_ok=True)
        atomic_write(self.path(page), json.dumps(rec, ensure_ascii=False))
        with open(self.log, 'a', encoding='utf-8') as f:
            f.write(json.dumps({k: v for k, v in rec.items() if k != 'snapshot'}, ensure_ascii=False) + '\n')
        return rec
