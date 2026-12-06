"""Use cases — exports: reader-facing documents and data, with validated content options."""
from __future__ import annotations

import re

from ...core import profiles
from ...core.vocabulary import FAMILIES, PLACEMENTS, TYPES, valid_entity_type
from ...pipeline import markdown, rag
from .. import exports
from .base import PROFILES, ServiceBase, ServiceError, _now  # noqa: F401


class ExportService(ServiceBase):
    # ---------------------------------------------------------------- export
    def export(self, book_id: str, fmt: str, style: str = 'tags', options: dict | None = None,
               draft: bool = False) -> tuple[bytes, str, str]:
        """`draft`: a TEST export the reviewer confirmed although the review is not finished (open required items,
        critical findings): nothing is refused for that and nothing is changed — the open items stay open; the file
        is named «…_draft»."""
        b = self._book(book_id)
        c = b.canonical()
        if not c:
            raise ServiceError('nothing processed yet')
        if fmt not in exports.EXPORTERS:
            raise ServiceError(f'format must be one of {sorted(exports.EXPORTERS)}')
        if style not in markdown.STYLES:
            raise ServiceError(f'style must be one of {sorted(markdown.STYLES)}')
        # an export follows the decisions of the profile IN FORCE (core.scopes): never a projection built under another
        built, current = (c.get('profile') or {}).get('name') or profiles.DEFAULT, b.events.state()['scope']
        if built != current:
            raise ServiceError(f'το βιβλίο χτίστηκε για το προφίλ «{profiles.PROFILES[built]["el"]}», ενώ ισχύει το '
                               f'«{profiles.PROFILES[current]["el"]}»: κάνε «Ενημέρωση βιβλίου» και ξαναδοκίμασε.')
        if fmt in exports.RAG_FORMATS and not draft:
            _rag_gate(c)
        try:
            data, ctype, ext = exports.export(b.dir, c, fmt, style, _export_options(options))
        except exports.ExportError as exc:
            raise ServiceError(str(exc))
        return data, ctype, (re.sub(r'[^\w.-]+', '_', b.settings()['title'])[:60] or b.id) + ('_draft' if draft else '') + ext


    def rag_chunking(self, book_id: str, settings: dict | None = None) -> dict:
        """What the RAG export settings (saved, or `settings` being tried) give for this book, before exporting:
        chunk count and sizes in the chosen unit (heading path included), how many exceed the maximum (a single
        sentence longer than it is never cut), the files the packaging makes, and the first one."""
        b = self._book(book_id)
        c = b.canonical()
        if not c:
            raise ServiceError('nothing processed yet')
        if settings is not None:
            errs = profiles.rag_export_errors(settings)
            if errs:
                raise ServiceError('; '.join(errs))
        s = {**profiles.RAG_EXPORT_DEFAULTS, **settings} if settings is not None else exports.rag_export_settings(b.dir)
        try:
            sz = exports.rag_sizing(b.dir, c, s)
        except exports.ExportError as exc:
            raise ServiceError(str(exc))
        recs = exports.rag_records(b.dir, c, sz)
        sizes = [sz['size'](r['text']) for r in recs]
        fs = rag.files(recs, s['files'], int(s['section_level']), bool(s['front_matter']))
        fsz = [sz['size'](f['text']) for f in fs]
        return {'settings': s, 'chunking': exports._chunking(sz), 'chunks': len(recs),
                'size': {'max': max(sizes, default=0), 'median': sorted(sizes)[len(sizes) // 2] if sizes else 0,
                         'over_max': sum(x > sz['max'] for x in sizes)},
                'files': {'count': len(fs), 'max': max(fsz, default=0), 'first_name': fs[0]['name'] if fs else None,
                          'first': fs[0]['text'][:3000] if fs else ''}}


def _rag_gate(c: dict) -> None:
    """The RAG profile's 'review_first' policy: no RAG export while text the reviewer must check reaches it."""
    if exports.rag_settings(c).get('unsettled') != 'review_first':
        return
    left = rag.unsettled(c)
    if left:
        pages = sorted({x['page'] for x in left})
        shown = ', '.join(map(str, pages[:8])) + (' …' if len(pages) > 8 else '')
        raise ServiceError(f'{len(left)} τμήματα χρειάζονται έλεγχο πριν την εξαγωγή RAG (σελ. {shown}). '
                           'Άνοιξε τον έλεγχο («Μόνο απαιτούμενα») και ξαναδοκίμασε.')


def _entity_types() -> dict:
    return {'types': {k: {'family': f, 'el': el, 'en': en} for k, (f, el, en) in TYPES.items()},
            'families': {k: {'el': el, 'en': en} for k, (el, en) in FAMILIES.items()},
            'placements': {k: el for k, (el, en) in PLACEMENTS.items()}}


def _export_options(o: dict | None) -> dict:
    """Validated reader-export options (see pipeline.reading): entity exclusions and moves by type or
    family:<family> [@placement],
    'figures' (captioned visuals) in moves, images kept or dropped for moved figures, unit level."""
    o = o or {}

    def entity_filters(vals, allow_figures=False):
        out = set()
        for x in vals or ():
            t, _, pl = str(x).partition('@')
            if not (allow_figures and x in ('figures', '*@margin')) and (not valid_entity_type(t) or (pl and pl not in PLACEMENTS)):
                raise ServiceError(f'unknown entity filter {x!r}')
            out.add(x)
        return out
    move = entity_filters(o.get('move'), allow_figures=True)
    images = o.get('images') or 'keep'
    if images not in ('keep', 'drop'):
        raise ServiceError('images must be keep or drop')
    level = int(o.get('unit_level') or 1)
    if not 1 <= level <= 6:
        raise ServiceError('unit_level 1..6')
    return {'exclude': entity_filters(o.get('exclude')), 'move': move, 'images': images, 'unit_level': level}

