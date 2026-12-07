"""Use case: COMPOSE a book from parts — insert new page images into a book, or merge books — keeping every
reviewer decision and every finished OCR.

A book's source PDF is immutable and its pages' positions name everything (block ids 'p<page>_…', events, raw
OCR, crops). Composition therefore never edits a book in place: it builds a NEW book folder from the parts —
    parts   [{'book': id, 'first': a, 'last': z} | {'pdf': images PDF, 'names': [...], 'dpi': [...]}]
— and translates the old books' state through the PAGE MAP (old book, old page) -> new position:
  * source: the parts' pages concatenated (page objects copied: the scan's pixels unchanged); rasters re-linked;
    `page_origin` records each moved page's identity (core.model.PageIdentity), so ids keep their hash part and
    every hashed key naming segments keeps its value (core.model.ref);
  * raw OCR: hard-linked under the cache keys of the new PDF (a later processing finds them: no OCR is redone);
    the index records the page's number in the PDF the engine read (`raw_page`);
  * crops: re-linked to their new names (the build re-renders nothing);
  * events: page numbers and segment ids translated; seqs, undo targets and groups of a later book offset after
    the earlier book's. A merged book keeps each book's decisions INDIVIDUAL: book rules and sampled-class
    acceptances recorded without pages are limited to their own book's pages, and the second book's events are
    re-scoped to the output profile in force (both books must show the same profile).
The old books are moved to the trash (restorable) only when the new book is complete; then the new book is
built (and new pages processed) by follow-up jobs. Pure file work: no OCR, no model.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

from ..adapters import extraction
from ..adapters import pdf as pdfio
from ..adapters.check_store import DIR as CHECKS_DIR, CheckStore
from ..adapters.event_store import EventStore, fold
from ..adapters.storage import Library, atomic_write, book_lock, read_json
from ..core import scopes
from ..core.model import ID_TOKEN, PageIdentity

# reviewer TEXT is never rewritten (a value may legitimately contain something that looks like an id)
TEXT_FIELDS = frozenset({'value', 'note', 'find', 'replace', 'context', 'name', 'char', 'label_text'})
SWITCHES = frozenset({'output_profile', 'profile_copy'})


class ComposeError(ValueError):
    pass


# ---------------------------------------------------------------- translation (pure)
class PageMap(dict):
    """old page -> new position, for one source book."""

    def page(self, p):
        return self.get(int(p), p) if isinstance(p, int) and not isinstance(p, bool) else p

    def ids(self, text: str) -> str:
        return ID_TOKEN.sub(lambda m: f'p{self.page(int(m[1]))}_{m[2]}', text)


def translate(obj, pm: PageMap):
    """Page numbers ('page', 'pages') and segment ids (anywhere in a string, except reviewer text) of a JSON value."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            k2 = pm.ids(k) if isinstance(k, str) else k
            if k in TEXT_FIELDS:
                out[k2] = v
            elif k == 'page' and isinstance(v, int):
                out[k2] = pm.page(v)
            elif k == 'pages' and isinstance(v, list) and all(isinstance(x, int) for x in v):
                out[k2] = [pm.page(x) for x in v]
            else:
                out[k2] = translate(v, pm)
        return out
    if isinstance(obj, list):
        return [translate(v, pm) for v in obj]
    if isinstance(obj, str):
        return pm.ids(obj)
    return obj


def translate_crossread(index: dict, pm: PageMap) -> dict:
    """raw/crossread/index.json: {segment id: target}. The target's segment ids and book page are translated; its
    engine readings are NOT — their 'page' is the page of the cropped-region PDF the engine read."""
    out = {}
    for k, t in index.items():
        engines = t.get('engines')
        e = translate({x: v for x, v in t.items() if x != 'engines'}, pm)
        if engines is not None:
            e['engines'] = engines
        out[pm.ids(k)] = e
    return out


def translate_events(evs: list[dict], pm: PageMap, offset: int = 0, *, own_range: list[int] | None = None,
                     profile: str | None = None) -> list[dict]:
    """One book's events in the composed book. `offset`: added to seqs (and what refers to seqs: undo/redo targets,
    'upto', batch groups 'g<n>'). For a book MERGED into another (`own_range` = its pages in the new book,
    `profile` = the output profile in force): book-wide rules and class acceptances become limited to its pages,
    its profile switches are dropped, and its events that applied in `profile` are scoped to it."""
    visible = None
    if profile is not None:
        _, scope_of, carries = scopes.resolve(evs)
        src = scopes.sources(profile, carries)
        visible = {s for s, sc in scope_of.items() if s <= src.get(sc, -1)}
    out = []
    for ev in evs:
        if profile is not None and ev['type'] in SWITCHES:
            continue
        e = translate(ev, pm)
        e['seq'] = ev['seq'] + offset
        if e['type'] in ('undo', 'redo'):
            e['targets'] = [t + offset for t in ev.get('targets') or []]
        if 'upto' in e and isinstance(ev['upto'], int):
            e['upto'] = ev['upto'] + offset
        if isinstance(ev.get('group'), str) and (m := re.fullmatch(r'g(\d+)', ev['group'])):
            e['group'] = f'g{int(m[1]) + offset}'
        if own_range is not None:
            if e['type'] == 'rule_add' and not e['rule'].get('pages'):
                e['rule'] = {**e['rule'], 'pages': list(own_range)}
            if e['type'] == 'class_accept' and not e.get('pages'):
                e['pages'] = list(own_range)
        if visible is not None and scopes.is_scoped(e) and ev['seq'] in visible:
            e['scope'] = profile
        out.append(e)
    return out


# ---------------------------------------------------------------- files
def _link(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except OSError:                                   # another volume / no hard links: a copy
        shutil.copy2(src, dst)


def _link_tree(src: Path, dst: Path):
    if not src.is_dir():
        return
    for f in src.rglob('*'):
        if f.is_file():
            _link(f, dst / f.relative_to(src))


@contextlib.contextmanager
def _event_locks(dirs: list[Path]):
    """The event stores' cross-process locks (adapters.event_store): no reviewer action is appended to an old
    book between reading its log and moving it to the trash."""
    with contextlib.ExitStack() as st:
        for d in dirs:
            fh = st.enter_context(open(d / '.events.lock', 'w'))
            fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def validate(lib: Library, parts: list[dict]) -> dict[str, list[tuple[int, int]]]:
    """Each book appears with ranges that cover all its pages exactly once, in order. -> {book id: ranges}."""
    if not parts:
        raise ComposeError('nothing to compose')
    ranges: dict[str, list[tuple[int, int]]] = {}
    for p in parts:
        if 'book' in p:
            ranges.setdefault(p['book'], []).append((int(p['first']), int(p['last'])))
        elif not p.get('pdf'):
            raise ComposeError('a part is a book range or a PDF of new pages')
    for bid, rs in ranges.items():
        n = lib.get(bid).page_count()
        flat = [x for a, z in rs for x in range(a, z + 1)]
        if flat != list(range(1, n + 1)):
            raise ComposeError(f'{bid}: every page 1..{n} exactly once, in order')
    return ranges


def run(lib: Library, target: str, title: str, parts: list[dict], settings_from: str | None = None,
        log=print) -> Path:
    """Build the composed book `target` (module doc); old books -> trash. Returns the new book's folder."""
    ranges = validate(lib, parts)
    books = {bid: lib.get(bid) for bid in ranges}
    order = list(dict.fromkeys(p['book'] for p in parts if 'book' in p))
    if target not in ranges and (lib.root / target).exists():
        raise ComposeError(f'book {target!r} exists')
    profiles = {bid: fold(b.events.load())['scope'] for bid, b in books.items()}
    if len(set(profiles.values())) > 1:
        raise ComposeError('the books show different output profiles: switch one first ' + json.dumps(profiles))
    stage = lib.root / f'.compose-{uuid.uuid4().hex[:8]}'
    progress = lambda step, i: [extraction.write_progress(b.dir, kind='compose', steps=['book_compose', 'book_switch'],
                                                          step=step, stage=step, index=i, total=1) for b in books.values()]
    progress('book_compose', 0)
    with contextlib.ExitStack() as locks:
        for b in books.values():                      # no build writes the old books meanwhile
            for name in ('build', 'preview', 'regions', 'crossread'):
                locks.enter_context(book_lock(b.dir, name))
        try:
            _build_stage(stage, books, order, ranges, parts, title, target, settings_from or order[0], log)
            progress('book_switch', 0)
            with _event_locks([b.dir for b in books.values()]):
                _write_events(stage, books, order, parts, profiles)
                for bid in order:
                    name = lib.trash(bid)
                    log(f'old book {bid} -> trash ({name})')
                os.rename(stage, lib.root / target)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
    for p in parts:                                   # the staged images PDF is now part of the book
        if p.get('pdf') and Path(p['pdf']).parent == lib.staging():
            Path(p['pdf']).unlink(missing_ok=True)
    return lib.root / target


def page_maps(books: dict, parts: list[dict]) -> tuple[dict[str, PageMap], list[dict]]:
    """({book id: PageMap}, [the new pages in order: {'book', 'page'} | {'pdf', 'index'}])."""
    maps: dict[str, PageMap] = {bid: PageMap() for bid in books}
    seq: list[dict] = []
    for p in parts:
        if 'book' in p:
            for x in range(int(p['first']), int(p['last']) + 1):
                seq.append({'book': p['book'], 'page': x})
                maps[p['book']][x] = len(seq)
        else:
            for i in range(len(pdfio.page_info(Path(p['pdf'])))):
                seq.append({'pdf': p['pdf'], 'index': i + 1, 'part': p})
    return maps, seq


def _build_stage(stage: Path, books: dict, order: list[str], ranges, parts, title, target, settings_from, log):
    maps, seq = page_maps(books, parts)
    n = len(seq)
    (stage / 'source').mkdir(parents=True)
    pdf = stage / 'source' / 'original.pdf'
    pdfio.concat_pdf([(books[p['book']].source_pdf, int(p['first']), int(p['last'])) if 'book' in p
                      else (Path(p['pdf']), 1, len(pdfio.page_info(Path(p['pdf'])))) for p in parts], pdf)
    os.chmod(pdf, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    sha = pdfio.sha256_file(pdf)
    log(f'composed source: {n} pages, sha256={sha[:12]}')

    # ---- source.json: processed pages, dimensions, rasters, identities
    meta = {'input_path': 'composed', 'retained_copy': 'source/original.pdf', 'sha256': sha, 'page_count': n,
            'pages_processed': [], 'page_dims_pt': {}, 'text_layer': {}, 'rasters': {}, 'page_origin': {},
            'coord_system': 'PDF points, origin TOPLEFT, bbox [x0,y0,x1,y1]; pages 1-based'}
    for bid, b in books.items():
        src = read_json(b.dir / 'source' / 'source.json', {}) or {}
        ident = PageIdentity.of(src) if src else PageIdentity(b.settings().get('source', {}).get('sha256') or '')
        pm = maps[bid]
        for old, new in pm.items():
            meta['page_origin'][str(new)] = list(ident.origin(old))
            if old in (src.get('pages_processed') or []):
                meta['pages_processed'].append(new)
            for k in ('page_dims_pt', 'text_layer'):
                if str(old) in (src.get(k) or {}):
                    meta[k][str(new)] = src[k][str(old)]
            r = (src.get('rasters') or {}).get(str(old))
            if r and (b.dir / r['path']).exists():
                rel = f'source/pages/p{new:04d}.png'
                _link(b.dir / r['path'], stage / rel)
                meta['rasters'][str(new)] = {**r, 'path': rel, 'page': new}
    meta['pages_processed'].sort()
    meta['composed_from'] = _provenance(books, parts, maps)
    atomic_write(stage / 'source' / 'source.json', json.dumps(meta, indent=2))

    # ---- raw OCR: engine runs under the new PDF's cache keys; regions/specialised models are content-addressed
    idx: dict = {}
    cross: dict = {}
    regions: dict = {}
    for bid, b in books.items():
        pm = maps[bid]
        old_idx = read_json(b.dir / 'raw' / 'extraction_index.json', {}) or {}
        for eng, recs in old_idx.items():
            for k, rec in recs.items():
                new = pm.page(int(k))
                idx.setdefault(eng, {})[str(new)] = _carry_run(b.dir, stage, eng, int(k), new, rec, pdf, sha)
        for sub in ('regions', 'specialized'):
            _link_tree(b.dir / 'raw' / sub, stage / 'raw' / sub)
        regions.update(read_json(b.dir / 'raw' / 'regions' / 'index.json', {}) or {})
        cross.update(translate_crossread(read_json(b.dir / 'raw' / 'crossread' / 'index.json', {}) or {}, pm))
        _carry_assets(b.dir, stage, pm)
        _carry_caches(b.dir, stage, pm)
    for f in (stage / 'raw' / 'regions' / 'index.json',):
        f.unlink(missing_ok=True)                       # linked from one book: replaced by the merged index
    atomic_write(stage / 'raw' / 'extraction_index.json', json.dumps(idx, indent=2, default=str))
    if regions:
        atomic_write(stage / 'raw' / 'regions' / 'index.json', json.dumps(regions, indent=2, default=str))
    if cross:
        atomic_write(stage / 'raw' / 'crossread' / 'index.json', json.dumps(cross, indent=2, default=str))

    # ---- model proposals (audit trail) and second-pass results: their segments and pages translated
    lines = []
    for bid in order:
        b = books[bid]
        lines += [json.dumps(translate(r, maps[bid]), ensure_ascii=False) for r in b.proposals()]
        for f in b.dir.glob('*_llm.json'):
            if not (stage / f.name).exists():
                atomic_write(stage / f.name, json.dumps(translate(read_json(f, {}), maps[bid]), ensure_ascii=False))
    if lines:
        (stage / 'proposals.jsonl').write_text(''.join(x + '\n' for x in lines), encoding='utf-8')

    # ---- settings: the first book's (or the chosen one's); the source as composed
    s = {k: v for k, v in books[settings_from].settings().items() if k not in ('source',)}
    files, dpis = [], []
    for item in seq:
        if 'book' in item:
            bs = books[item['book']].settings()
            src = bs.get('source') or {}
            pf, pd = src.get('page_files') or [], src.get('page_dpi') or []
            files.append(pf[item['page'] - 1] if len(pf) >= item['page'] else f"{bs['title']} — σελ. {item['page']}")
            dpis.append(pd[item['page'] - 1] if len(pd) >= item['page'] else None)
        else:
            part = item['part']
            files.append((part.get('names') or [])[item['index'] - 1] if len(part.get('names') or []) >= item['index']
                         else f"νέα σελίδα {item['index']}")
            dpis.append((part.get('dpi') or [None] * item['index'])[item['index'] - 1])
    s.update(id=target, title=title, page_updates_paused=False,
             created=datetime.now(timezone.utc).isoformat(timespec='seconds'),
             source={'filename': f'{target}.pdf', 'sha256': sha, 'page_count': n, 'page_files': files,
                     'page_order': 'composed', 'page_dpi': dpis, 'composed_from': meta['composed_from']})
    atomic_write(stage / 'book.json', json.dumps(s, ensure_ascii=False, indent=2))


def _provenance(books, parts, maps) -> list[dict]:
    out, pos = [], 0
    for p in parts:
        if 'book' in p:
            b = books[p['book']]
            k = int(p['last']) - int(p['first']) + 1
            out.append({'book': b.id, 'title': b.settings()['title'],
                        'sha256': (b.settings().get('source') or {}).get('sha256'),
                        'pages': [int(p['first']), int(p['last'])], 'at': [pos + 1, pos + k]})
        else:
            k = len(pdfio.page_info(Path(p['pdf'])))
            out.append({'images': k, 'files': p.get('names') or [], 'at': [pos + 1, pos + k]})
        pos += k
    return out


def _carry_run(old_dir: Path, stage: Path, eng: str, old: int, new: int, rec: dict, pdf: Path, sha: str) -> dict:
    """One engine run of a page, linked under the cache key it has in the new PDF (extraction._run_dir), with its
    record updated: a later processing of the page finds it and runs nothing."""
    out = {**rec, 'page': new, 'raw_page': rec.get('raw_page') or old}
    out.pop('cached', None)
    old_run = old_dir / 'raw' / eng / f'p{old:04d}-{rec.get("cache_key")}'
    if not old_run.is_dir():
        return out
    run_dir, _, key = extraction._run_dir(eng, pdf, sha, new, stage / 'raw', rec.get('version'), rec.get('lang'),
                                          rec.get('profile') or 'standard', None, None)
    _link_tree(old_run, run_dir)
    (run_dir / '_DONE.json').unlink(missing_ok=True)   # a link to the old record: replaced, never written through
    rel = lambda p: str(run_dir.relative_to(stage) / Path(p).relative_to(old_run.relative_to(old_dir))) if p else p
    out.update(cache_key=key, raw_json=rel(rec.get('raw_json')), log=rel(rec.get('log')))
    (run_dir / '_DONE.json').write_text(json.dumps(out, indent=2, default=str))
    return out


def _carry_assets(old_dir: Path, stage: Path, pm: PageMap):
    """Segment crops under their new names, their records pointing there (the crop cache key is the page's
    identity, so the build reuses them)."""
    for old, new in pm.items():
        d = old_dir / 'assets' / f'p{old:04d}'
        if not d.is_dir():
            continue
        nd = stage / 'assets' / f'p{new:04d}'
        for f in d.iterdir():
            if not f.is_file() or f.name.endswith('.tmp'):
                continue
            name = pm.ids(f.name)
            if f.suffix == '.json':
                rec = read_json(f)
                if isinstance(rec, dict) and isinstance(rec.get('rec'), dict):
                    r = rec['rec']
                    if r.get('path'):
                        r['path'] = f'assets/p{new:04d}/{pm.ids(Path(r["path"]).name)}'
                    if 'page' in r:
                        r['page'] = new
                    nd.mkdir(parents=True, exist_ok=True)
                    (nd / name).write_text(json.dumps(rec))
                    continue
            _link(f, nd / name)


PAGE_FILE = re.compile(r'^p(\d{4})(\.json)$')


def _carry_caches(old_dir: Path, stage: Path, pm: PageMap):
    """The page measurements worth keeping (ink coverage, table ink, symbol-font layers and votes): keyed by the
    page's identity (core.model.origin) or named by its position (renamed here). Anything else in cache/ is
    disposable and rebuilt when needed."""
    _link_tree(old_dir / 'cache' / 'coverage', stage / 'cache' / 'coverage')
    g = old_dir / 'cache' / 'glyphs'
    if not g.is_dir():
        return
    for f in g.rglob('p*.json'):
        m = PAGE_FILE.match(f.name)
        if m:
            rel = f.parent.relative_to(old_dir)
            _link(f, stage / rel / f'p{pm.page(int(m[1])):04d}.json')


def _write_events(stage: Path, books: dict, order: list[str], parts, profiles: dict):
    maps, _ = page_maps(books, parts)
    merging = len(order) > 1
    out: list[dict] = []
    for bid in order:
        pm = maps[bid]
        rng = [min(pm.values()), max(pm.values())] if merging else None
        offset = max([e['seq'] for e in out] or [0])
        out += translate_events(books[bid].events.load(), pm, offset, own_range=rng,
                                profile=profiles[order[0]] if bid != order[0] else None)
        _write_checks(stage, books[bid].dir, pm, offset)
    (stage / 'events.jsonl').write_text(''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in out),
                                        encoding='utf-8')
    EventStore(stage).state()                    # an invalid result raises here: nothing is moved


def _write_checks(stage: Path, book_dir: Path, pm: PageMap, offset: int):
    """The checked pages of one book (adapters.check_store) at their new positions: page and segment ids
    translated, `as_of` (a seq of the event log) offset like the events."""
    for page, rec in CheckStore(book_dir).all().items():
        if pm.page(page) == page and page not in pm:
            continue                                  # a page that is not part of the new book
        new = translate(rec, pm)
        if 'as_of' in new:
            new['as_of'] = (rec.get('as_of') or 0) + offset
        dest = stage / CHECKS_DIR / f'p{pm.page(page):04d}.json'
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(new, ensure_ascii=False), encoding='utf-8')


def run_spec(spec_path: Path) -> int:
    """CLI entry (a heavy job): the spec written by the library use case (insert_pages / merge_books)."""
    spec = json.loads(spec_path.read_text(encoding='utf-8'))
    lib = Library(Path(spec['library']))
    log = lambda m: print(m, flush=True)           # the job's log (application.jobs)
    try:
        out = run(lib, spec['target'], spec['title'], spec['parts'], spec.get('settings_from'), log)
    except ComposeError as exc:
        log(f'COMPOSE REFUSED: {exc}')
        return 2
    log(f'composed book ready: {out}')
    spec_path.unlink(missing_ok=True)
    return 0
