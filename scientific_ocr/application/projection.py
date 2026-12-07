"""Use case — projection: immutable raw OCR + effective human events -> canonical.json, chapter.md, review snapshot.

Pipes & filters, each stage idempotent:
  assemble pages (engine blocks, coverage, reviewer regions, rules, checks) -> captions -> enrich (specialised
  models, content-addressed cache) -> overlay decisions (commands) -> document structure (furniture, hierarchy,
  boxes) -> entity classification (types/families per segment, reviewer assignments, rule statistics) ->
  annotations (references, triage, rule suggestions, LaTeX check) -> audit -> render -> audit export -> write.
Never runs page OCR. Safe to run any number of times; outputs are replaced atomically.
"""
from __future__ import annotations

import json
import shutil
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .. import config
from ..adapters import glyph_shapes, latex_render, lexicon, quick_ocr, specialized
from ..adapters import pdf as pdfio
from ..adapters.check_store import CheckStore
from ..adapters.event_store import EventError, EventStore, net_changes
from ..adapters.storage import (
    PREVIEW_DIR,
    CorruptFile,
    atomic_write,
    book_lock,
    read_json,
    read_json_strict,
)
from ..core import joblog, lineage, profiles, scopes
from ..core import model as core_model
from . import build_history
from ..core.decisions import event_pages, page_of
from ..core.reasons import flag
from ..core.model import block_id, content_hash, page_summary, profile_omitted, release_status
from ..core.vocabulary import family_of
from ..pipeline import (
    audit,
    captions,
    document,
    enrich,
    entities,
    excursus,
    fills,
    glyphs,
    flow,
    freeze,
    furniture,
    glossary,
    groups,
    latex_check,
    markdown,
    merge,
    notation,
    openers,
    overlay,
    profile,
    rag,
    references,
    report,
    rule_suggest,
    sections,
    spelling,
    structure,
    structure_review,
    tables,
    triage,
)
from ..pipeline.context import PageContext
from ..pipeline.page import assemble
from ..ports import Log, Progress, SpecializedRunner

SCHEMA_VERSION = '2.0'


def build(out: Path, log: Log = print, allow_inference: bool = True,
          runner: SpecializedRunner = specialized.run, progress: Progress | None = None,
          profile: str | None = None) -> int:
    """Exit codes: 0 ok, 3 source hash changed, 4 event log unreadable, 5 integrity failure, 6 required input
    missing or unreadable.
    `profile`: build the version of ANOTHER output profile (its decisions and settings) into its kept place
    (build_history.variant_dir) — the shown outputs are not touched. None: the profile in force, shown.
    Serialised per book (storage.book_lock): concurrent builds from the UI and the CLI wait for each other; a
    profile version has its own lock and never holds the shown book's."""
    with core_model.identity_scope(book_identity(out)):
        if profile is not None:
            with book_lock(out, f'variant-{profile}'):
                return _build(out, log, allow_inference, runner, progress, profile)
        with book_lock(out):
            migrate_checks(out, log)
            code = _build(out, log, allow_inference, runner, progress)
            if code in (0, 5):
                _catch_up_previews(out, log, runner)
            return code


def book_identity(out: Path) -> 'core_model.PageIdentity':
    """Which source page each page of the book is (core.model: page identity; pages moved by application.compose)."""
    return core_model.PageIdentity.of(read_json(out / 'source' / 'source.json'))


def _catch_up_previews(out: Path, log: Log, runner: SpecializedRunner) -> None:
    """The full build supersedes every page preview. Page previews do not wait for a running full build (their
    own lock), so actions made WHILE it ran are not in it: their pages are rebuilt right here, at once, so nothing
    the reviewer did disappears from the page when the book update lands. Under the preview lock: a page preview
    computed from the previous build is discarded here, never written after."""
    with book_lock(out, 'preview'):
        for f in (out / PREVIEW_DIR).glob('p*.json'):
            f.unlink(missing_ok=True)
        pages = dirty_pages(out)
        if pages:
            log(f'actions made during the book update: page previews of {pages}')
        for p in pages[:config.PAGE_PREVIEW_MAX_PAGES]:
            _build_page(out, p, log, runner)


@dataclass
class _Inputs:
    src: dict
    pdf: Path
    extraction: dict
    regions_index: dict
    human: dict
    crossread: dict = field(default_factory=dict)      # raw/crossread/index.json (application.processing.cross_read)


def _build(out: Path, log: Log, allow_inference: bool, runner: SpecializedRunner, progress: Progress | None,
           for_profile: str | None = None) -> int:
    """Phases: load inputs -> compose pages -> apply decisions -> document structure -> annotations -> publish."""
    progress = progress or (lambda *a, **k: None)
    clock, t0 = {}, time.perf_counter()

    def lap(name):
        nonlocal t0
        clock[name] = round(time.perf_counter() - t0, 2)
        t0 = time.perf_counter()
    inp = _load_inputs(out, log, for_profile)
    if isinstance(inp, int):
        return inp
    variant = build_history.variant_dir(out, for_profile) if for_profile else None
    prev = read_json((variant or out) / 'canonical.json') or {}
    lap('load')
    blocks, pages, contexts, versions = _compose_pages(out, inp, progress)
    lap('compose pages')
    progress('models', 0, 1)
    spec = enrich.enrich(out, blocks, runner, allow_inference, log,
                         progress=lambda done, total, **d: progress('models', done, total, **d))
    checks = CheckStore(out).checked()
    plan = freeze.Plan(checks, inp.human, prev)
    freeze.page_local(blocks, plan, _merge_parts(inp))      # checked pages: what the reviewer saw (pipeline.freeze)
    _seal_machine_result(blocks)
    lap('specialised models (cache)')
    progress('render', 0, 1)
    result, merges = _apply_decisions(blocks, pages, contexts, inp)
    notation_summary = notation.annotate(blocks)          # one notation for text content (derived; source kept)
    lap('reviewer decisions')
    dims = {int(p): d for p, d in inp.src['page_dims_pt'].items()}
    heading_prior = [tuple(o) for c in _calibration_books(out) for o in ((c.get('heading_review') or {}).get('outcomes') or [])]
    model = structure_review.model_levels(read_json(out / structure_review.FILE) or {},   # 2nd-pass votes = hints
                                          inp.human.get('dismissed') or ())
    lex = lexicon.lexicon((read_json(out / 'book.json', {}) or {}).get('ocr_lang'))     # loaded once per process
    lap('inputs of the structure (calibration, model votes, lexicon)')
    struct = _document_structure(blocks, pages, inp.human, dims, heading_prior, model, lex.known if lex else None, plan)
    lap('document structure')
    struct.update(_classify_entities(out, blocks, struct, inp.human, dims))
    _entity_excursus(blocks, pages, struct, inp.human)   # historical notes / biographies: excursus (before the flow)
    _final_flow(blocks, struct, inp.human)
    for _ in range(3):                                 # checked pages: the flow the reviewer saw, then the flow again
        if not freeze.flows(blocks, plan):             # (continuations follow; a segment given back is not proposed twice)
            break
        _final_flow(blocks, struct, inp.human)
    tables.annotate(blocks, book_profile(inp.human).get('table_default'))   # term grids (hint) + the profile's default
    struct['glossary'] = glossary.annotate(blocks, inp.human.get('glossary_pages') or {})   # entries: before the text policy
    struct['profile'] = _output_profile(blocks, struct, inp.human)
    struct['profile']['text_policy'] = profile.text_policy(blocks, book_profile(inp.human))   # before review + spelling
    lap('entities')
    annotations = _annotations(out, blocks, inp.human, result)
    annotations['spelling'] = _spelling(out, blocks, inp.human)
    annotations['glyphs'] = glyphs.summary(out, blocks, inp.human.get('glyph_map') or {},
                                           lambda page, bbox, name: _glyph_crop(out, inp.pdf, page, bbox, name))
    if lex is not None and hasattr(lex, 'save'):
        lex.save()                                        # words learned this build: no dictionary read next time
    lap('spelling')
    lap('annotations')
    for info in pages:
        info.update(page_summary([b for b in blocks if b['page'] == info['page']]))
    canonical = {
        'schema_version': SCHEMA_VERSION, 'document_id': inp.src['sha256'][:16],
        'source': {k: inp.src[k] for k in ('input_path', 'retained_copy', 'sha256', 'page_count', 'pages_processed', 'pages_removed',
                                           'page_dims_pt', 'coord_system', 'rasters')},
        'run': {'built_utc': datetime.now(timezone.utc).isoformat(), 'engine_versions': versions,
                'specialized': spec, 'allow_inference': allow_inference, 'latex_check': annotations.pop('latex_check')},
        'human': {'events': 'events.jsonl', 'last_seq': max((e['seq'] for e in inp.human['history']), default=0),
                  'decisions_applied': result['applied'], 'stale': result['stale'],
                  'superseded': result['superseded'], 'resolved_stale': result.get('resolved_stale', []), 'merges': merges, 'rules': inp.human['rules'],
                  'regions': inp.human['regions'], 'hidden': inp.human['hidden'], 'profiles': inp.human['profiles']},
        'pages': pages, **struct, **annotations, 'notation': notation_summary, 'blocks': blocks,
    }
    canonical['glossary']['entries'] = glossary.entries(canonical)   # every term with its definition (pipeline.glossary)
    canonical['checks'] = freeze.report(plan, checks, prev, blocks, frozenset(inp.human['dismissed']))
    freeze.compact(blocks)
    canonical['run']['signature'] = inp.human['signature']      # what this version saw (core.scopes)
    code = _publish(out, canonical, inp, spec, len(result['stale']), log, for_profile)
    lap('audit + render + write')
    for line in change_report(prev, canonical, inp.human['history']) + change_facts(prev, canonical, inp.human['history']):
        log(line)
    log('timings (s): ' + ', '.join(f'{k} {v}' for k, v in clock.items()))
    b = canonical['blocks']
    log(joblog.fact('built', blocks=len(b), required=sum(x['review'] == 'required' for x in b),
                    recommended=sum(x['review'] == 'recommended' for x in b),
                    critical=sum(f['severity'] == 'critical' for f in canonical['findings']),
                    release_status=canonical['release_status'], seconds=round(sum(clock.values()), 1), timings=clock))
    if for_profile is None:                            # the estimate of the shown book's rebuild
        atomic_write(out / 'cache' / 'build.json', json.dumps({'seconds': round(sum(clock.values()), 1), 'timings': clock,
                                                             'built_utc': canonical['run']['built_utc']}))
    return code                                        # page previews: superseded in _catch_up_previews


def change_facts(prev: dict, c: dict, history: list[dict]) -> list[str]:
    """The same information as change_report, as FACT lines (core.joblog) for the plain-language job summary."""
    since = (prev.get('human') or {}).get('last_seq')
    new = [e for e in history if since is not None and e['seq'] > since]
    keep = ('type', 'action', 'block_id', 'entity_type', 'pages', 'include', 'level')
    out = [joblog.fact('trigger', count=len(new), first=since is None,
                       events=[{k: e[k] for k in keep if k in e} for e in new[-50:]])]
    if not prev:
        return out
    count = lambda x, pred: sum(1 for b in x.get('blocks', []) if pred(b))
    review = {name: [count(prev, pred), count(c, pred)] for name, pred in (
        ('required', lambda b: b['review'] == 'required'), ('recommended', lambda b: b['review'] == 'recommended'),
        ('omitted', lambda b: b.get('omitted')), ('profile', lambda b: profile_omitted(b)), ('furniture', lambda b: b.get('excluded')))}
    old_toc = {s['id']: s['level'] for s in prev.get('sections', [])}
    levels = [{'title': s['title'][:60], 'before': old_toc.get(s['id']), 'after': s['level']}
              for s in c.get('sections', []) if old_toc.get(s['id']) != s['level']]
    pf, cf = Counter(f['type'] for f in prev.get('findings', [])), Counter(f['type'] for f in c.get('findings', []))
    ps = {p['page']: p.get('state') for p in prev.get('pages', [])}
    ent = lambda x: [len(x.get('entities') or []), sum(e['verified'] for e in x.get('entities') or [])]
    out.append(joblog.fact(
        'changes', review={k: v for k, v in review.items() if v[0] != v[1]},
        entities={'total': [ent(prev)[0], ent(c)[0]], 'verified': [ent(prev)[1], ent(c)[1]]},
        levels=levels[:20], levels_total=len(levels),
        findings={k: [pf.get(k, 0), cf.get(k, 0)] for k in sorted(set(pf) | set(cf)) if pf.get(k, 0) != cf.get(k, 0)},
        pages=[{'page': p['page'], 'before': ps.get(p['page']), 'after': p.get('state')}
               for p in c.get('pages', []) if ps.get(p['page']) != p.get('state')][:50],
        release=[prev.get('release_status'), c.get('release_status')],
        heading_proposals=len((c.get('heading_review') or {}).get('proposals') or [])))
    return out


def change_report(prev: dict, c: dict, history: list[dict]) -> list[str]:
    """What this build was FOR and what it changed, for the job log: the reviewer actions since the previous
    build, then the differences in the projection (hierarchy, entities, review load, findings, pages)."""
    lines = []
    since = (prev.get('human') or {}).get('last_seq')
    new = [e for e in history if since is not None and e['seq'] > since]
    if new:
        what = [f"{e['type']}" + (f":{e['action']}" if e.get('action') else '') + (f" {e['block_id']}" if e.get('block_id') else '')
                for e in new[-8:]]
        lines.append(f'trigger: {len(new)} new reviewer event(s): ' + '; '.join(what))
    elif since is None:
        lines.append('trigger: first build with change tracking (no previous projection to compare)')
    else:
        lines.append('trigger: no new reviewer events (rebuild: code, models or settings)')
    if not prev:
        return lines
    old_toc = {s['id']: s['level'] for s in prev.get('sections', [])}
    new_toc = {s['id']: (s['level'], s['title'][:40]) for s in c.get('sections', [])}
    lv = [f'«{t}» {old_toc.get(i, "—")}→{l}' for i, (l, t) in new_toc.items() if old_toc.get(i) != l]
    lv += [f'{i} no longer a heading' for i in old_toc if i not in new_toc]
    if lv:
        lines.append('hierarchy: ' + '; '.join(lv[:10]) + (' …' if len(lv) > 10 else ''))
    count = lambda x, pred: sum(1 for b in x.get('blocks', []) if pred(b))
    for name, pred in (('required', lambda b: b['review'] == 'required'), ('recommended', lambda b: b['review'] == 'recommended'),
                       ('omitted', lambda b: b.get('omitted')), ('profile', lambda b: profile_omitted(b)), ('furniture', lambda b: b.get('excluded'))):
        a, b = count(prev, pred), count(c, pred)
        if a != b:
            lines.append(f'{name}: {a} → {b}')
    pe, ce = len(prev.get('entities') or []), len(c.get('entities') or [])
    pv, cv = sum(e['verified'] for e in prev.get('entities') or []), sum(e['verified'] for e in c.get('entities') or [])
    if (pe, pv) != (ce, cv):
        lines.append(f'entities: {pe} ({pv} verified) → {ce} ({cv} verified)')
    pf = Counter(f['type'] for f in prev.get('findings', []))
    cf = Counter(f['type'] for f in c.get('findings', []))
    diff = [f'{k} {pf.get(k, 0)}→{cf.get(k, 0)}' for k in sorted(set(pf) | set(cf)) if pf.get(k, 0) != cf.get(k, 0)]
    if diff:
        lines.append('findings: ' + ', '.join(diff))
    ps = {p['page']: p.get('state') for p in prev.get('pages', [])}
    st = [f"p{p['page']} {ps.get(p['page'])}→{p.get('state')}" for p in c.get('pages', []) if ps.get(p['page']) != p.get('state')]
    if st:
        lines.append('pages: ' + ', '.join(st))
    hp = len((c.get('heading_review') or {}).get('proposals') or [])
    if hp:
        lines.append(f'heading-level proposals open: {hp}')
    if prev.get('release_status') != c.get('release_status'):
        lines.append(f"release status: {prev.get('release_status')} → {c.get('release_status')}")
    if len(lines) == 1:
        lines.append('no visible change in the projection')
    return lines


def _load_inputs(out: Path, log: Log, profile: str | None = None):
    """Required inputs, verified; an int is an exit code (previous outputs stay untouched). `profile`: the reviewer's
    input as it applies in that output profile (core.scopes), default the one in force."""
    try:
        src = read_json_strict(out / 'source' / 'source.json')
        ex = read_json_strict(out / 'raw' / 'extraction_index.json', {})
        regions_index = read_json_strict(out / 'raw' / 'regions' / 'index.json', {})
        cross = read_json_strict(out / 'raw' / 'crossread' / 'index.json', {})
    except CorruptFile as exc:
        log(f'REQUIRED INPUT UNREADABLE: {exc}. Previous outputs left untouched.')
        return 6
    if not src:
        log('no source.json: the book was never prepared. Previous outputs left untouched.')
        return 6
    pdf = out / src['retained_copy']
    if pdfio.sha256_file(pdf) != src['sha256']:
        log('CRITICAL: retained PDF hash changed; aborting')
        return 3
    try:
        human = EventStore(out).state(profile)
    except EventError as exc:
        log(f'EVENT LOG INVALID: {exc}. Previous outputs left untouched.')
        return 4
    removed = set(human['removed_pages'])           # pages the reviewer left out: raw OCR kept, outputs skip them
    src = {**src, 'pages_processed': [p for p in src['pages_processed'] if p not in removed],
           'pages_removed': sorted(removed)}
    return _Inputs(src, pdf, ex, regions_index, human, cross)


def _versions(inp: _Inputs) -> dict:
    return {e: next((r.get('version') for r in d.values()), None) for e, d in inp.extraction.items()}


def _page_context(out: Path, inp: _Inputs, page: int, versions: dict) -> PageContext:
    src = inp.src
    ctx = PageContext.load(out, inp.pdf, src['sha256'], page, src['page_dims_pt'][str(page)], inp.extraction, versions,
                           inp.human['rules'], imaging=pdfio)
    ctx.quick_ocr = quick_ocr.read
    ctx.glyph_shape = glyph_shapes.classify
    ctx.ocr_lang = (read_json(out / 'book.json', {}) or {}).get('ocr_lang') or 'ell,eng'
    ctx.cross = {k: v for k, v in inp.crossread.items() if v.get('page') == page}
    ctx.glyph_map = inp.human.get('glyph_map') or {}
    return ctx


def page_contexts(out: Path, pages: list[int], log: Log):
    """The page contexts (engine readings aligned, nothing composed) of `pages` that are processed."""
    inp = _load_inputs(out, log)
    if isinstance(inp, int):
        return
    versions = _versions(inp)
    for page in pages:
        if page in inp.src['pages_processed']:
            yield _page_context(out, inp, page, versions)


def _compose_pages(out: Path, inp: _Inputs, progress):
    src = inp.src
    versions = _versions(inp)
    blocks, pages, contexts = [], [], {}
    for i, page in enumerate(src['pages_processed']):
        progress('compose', i, len(src['pages_processed']), page=page)
        ctx = _page_context(out, inp, page, versions)
        contexts[page] = ctx
        seq, info = assemble(ctx, inp.human['regions'], inp.regions_index, set(inp.human['hidden']))
        captions.associate(seq, ctx.docling, ctx.unit)
        blocks += seq
        pages.append(info)
    return blocks, pages, contexts, versions


def _merge_parts(inp: _Inputs) -> frozenset:
    """Segments the reviewer's merges consume (they are replaced by the merged segment after the decisions)."""
    return frozenset(mid for m in inp.human['merges'] for mid in m['members'])


def migrate_checks(out: Path, log: Log = print) -> int:
    """Once per book (before its first build with checked pages): every page the reviewer already worked on (a
    decision on one of its segments) counts as checked, with what the current projection shows — so the first
    rebuild with new code does not change pages reviewed before checking existed. Returns the pages checked."""
    store = CheckStore(out)
    if store.exists():
        return 0
    c = read_json(out / 'canonical.json') or {}
    by_page: dict[int, list] = {}
    for b in c.get('blocks') or []:
        by_page.setdefault(b['page'], []).append(b)
    worked = sorted(p for p, bl in by_page.items() if any(b.get('decisions') for b in bl))
    store.dir.mkdir(parents=True, exist_ok=True)
    last, built = (c.get('human') or {}).get('last_seq', 0), (c.get('run') or {}).get('built_utc')
    for p in worked:
        store.record(p, True, 'migration', freeze.snapshot(by_page[p]), last, built, actor='system:migration')
    if worked:
        log(f'checked pages: {len(worked)} pages you worked on before count as checked ({worked[:10]}…)')
    return len(worked)


def _seal_machine_result(blocks) -> None:
    """Record the AUTOMATIC result — after every machine stage (engines, rules, specialised models), before any
    human decision. It is what the reviewer sees and approves: `approve` pins auto_hash, so it must be taken after
    the specialised models too (they may withdraw a conflicting formula and keep the page excerpt)."""
    for b in blocks:
        b['auto_hash'] = content_hash(b['chosen'])
        b['machine_reasons'] = list(b['reasons'])     # flags before any human input (triage statistics)
        b['machine_image_only'] = b['chosen']['type'] == 'image_only'
    freeze.seal(blocks)                               # the machine side, for the snapshot of a later page check


def _apply_decisions(blocks, pages, contexts, inp: _Inputs):
    """Decisions on merged segments apply after the merge; all others before it (members contribute their reviewed
    text). Decisions on boxes the reviewer later replaced or hid are superseded by that action, not stale."""
    human, sha = inp.human, inp.src['sha256']
    merged_ids = {merge.merged_id(sha, m) for m in human['merges']}
    into = {mid: merge.merged_id(sha, m) for m in human['merges'] for mid in m['members']}   # part -> merged segment
    # A decision ON a merged segment, or REFERRING to one (a caption linked to a merged figure, a move next to a
    # merged block), applies once the merge exists. A RELATIONAL decision on a part (caption link, role, move,
    # in/out of output) follows the part into the merged segment; content decisions on parts stay before the
    # merge (the parts contribute their reviewed text).
    def follow(d):
        if d['action'] in RELATIONAL:
            d = {**d, 'block_id': into.get(d['block_id'], d['block_id'])}
        return {**d, **{k: into.get(d[k], d[k]) for k in ('figure_id', 'after', 'before', 'from_block') if d.get(k)}}
    decisions = [follow(d) for d in human['decisions']]
    replaced = {x['block_id'] for p in pages for x in p.get('replaced_by_region', []) + p.get('hidden', [])}
    replaced |= removed_by_reviewer(human, sha)
    # superseded: the segment or its target was removed by a later action of yours, or a merge made them ONE
    gone = lambda d: d['block_id'] in replaced or any(d.get(k) in replaced or d.get(k) == d['block_id']
                                                      for k in ('figure_id', 'after', 'before', 'from_block'))
    after_merge = lambda d: bool({d['block_id'], d.get('figure_id'), d.get('after'), d.get('before'), d.get('from_block')} & merged_ids)
    result = overlay.apply(blocks, [d for d in decisions if not after_merge(d)], gone)
    merges = merge.apply(blocks, human['merges'], sha, lambda p, bid, bb: contexts[p].crop(bid, bb, pad=4), pages)
    later = overlay.apply(blocks, [d for d in decisions if after_merge(d)], gone)
    for k in ('applied', 'stale', 'ignored', 'resolved_by_overlap'):
        result[k] = result[k] + later[k]
    result['superseded'] = result['ignored']                  # replaced by a later decision, or by your later action
    _relocate_stale(blocks, result, decisions, sha)
    order: dict[int, int] = {}
    for b in blocks:                                  # reading order after possible reordering decisions
        order[b['page']] = order.get(b['page'], 0) + 1
        b['reading_order'] = order[b['page']]
    return result, merges


def _legacy_ids(blocks, sha) -> dict[str, dict]:
    """Old id of a Docling-only segment (pipeline.page._docling_only) -> the segment that now holds that Docling
    element (e.g. after Marker's own reading of the same list item became available). Ids follow content, so
    when an engine's reading changes a segment's identity, decisions recorded on the old id can be found again."""
    out = {}
    for b in blocks:
        for c in b['candidates']:
            if c.get('engine') == 'docling' and c.get('ref') and c.get('bbox'):
                out.setdefault(block_id(sha, b['page'], c['ref'] + json.dumps([round(v) for v in c['bbox']])), b)
    return out


def _relocate_stale(blocks, result, decisions, sha) -> None:
    """A decision whose segment no longer exists used to flag nothing (there was no segment to flag), so the
    reviewer's correction silently dropped out of the output while the book said «sent back to review». Now:
    the segment now holding the same Docling element is found (_legacy_ids). If its text already IS the reviewer's
    value, the decision is satisfied (resolved, not stale); otherwise that segment is flagged DECISION_STALE —
    unless the reviewer has decided on it since (a later content decision there supersedes the old one). Nothing
    is applied automatically: the machine reading changed, so the old decision is never replayed onto it."""
    from ..core.decisions import CONTENT_ACTIONS
    gone = [r for r in result['stale'] if r['why'].startswith('block no longer exists')]
    if not gone:
        return
    legacy = _legacy_ids(blocks, sha)
    by_seq = {d['seq']: d for d in decisions}
    later = {}
    for d in decisions:
        if d['action'] in CONTENT_ACTIONS:
            later[d['block_id']] = max(later.get(d['block_id'], 0), d['seq'])
    norm = lambda t: ' '.join((t or '').replace('\u2022', ' ').split()).lstrip('- ').strip()
    keep, relocated = [], []
    for r in result['stale']:
        b = legacy.get(r['block_id']) if r in gone else None
        if b is None:
            keep.append(r)
            continue
        d = by_seq.get(r['seq'], {})
        rec = {**r, 'now_in': b['id']}
        if d.get('action') in ('replace_text',) and norm(d.get('value')) and norm(d.get('value')) == norm(b['chosen'].get('text')):
            relocated.append({**rec, 'why': 'the segment that now holds it already has the reviewer\'s text'})
        elif later.get(b['id'], 0) > r['seq']:
            result['ignored'].append({**rec, 'why': 'superseded by a later decision on the segment that now holds it'})
        else:
            keep.append({**rec, 'why': 'its segment changed identity (new engine reading); review it where it is now'})
            flag(b, 'DECISION_STALE', seq=r['seq'], why='a decision on this content was recorded before the machine reading '
                 'changed', value=d.get('value'))
    result['stale'] = keep
    result['resolved_stale'] = relocated


RELATIONAL = {'associate_caption', 'detach_caption', 'set_caption_role', 'move_after_block', 'set_output', 'set_flow',
              'set_table_layout',
              'set_continuation', 'associate_group_caption'}


def removed_by_reviewer(human: dict, sha: str) -> set[str]:
    """Segments that no longer exist because of a LATER reviewer action: hidden boxes, parts merged into
    another segment, segments of regions or merges the reviewer removed (or undid). A decision on such a
    segment is SUPERSEDED by that action — it is not stale and does not send anything back to review."""
    out = set(human['hidden']) | {mid for m in human['merges'] for mid in m['members']}
    live_regions = {r['id'] for r in human['regions']}
    live_merges = {m['id'] for m in human['merges']}
    for e in human['history']:
        if e['type'] == 'region_add' and e['region']['id'] not in live_regions:
            out.add(block_id(sha, int(e['region']['page']), 'region:' + e['region']['id']))
        elif e['type'] == 'merge_add' and e['merge']['id'] not in live_merges:
            out.add(merge.merged_id(sha, e['merge']))
    return out


def _document_structure(blocks, pages, human, dims, heading_prior=(), model=None, known=None, plan=None) -> dict:
    """Book-wide structure: needs every page and every decision (see pipeline.document for the safety contract).
    `plan`: the checked pages (pipeline.freeze) — their segments stay in or out of the text and keep their flow."""
    plan = plan or freeze.Plan({}, human)
    freeze.before_structure(blocks, plan)
    dismissed = set(human['dismissed'])
    toc_ids = frozenset(m for g in human['groups'] if g.get('type') == 'toc' for m in g.get('members', [])) | \
        frozenset(m for e in human['assigned'].values() if e.get('entity_type') == 'toc' for m in e.get('members', []))
    inserts = _reviewer_inserts(human)
    fixes = openers.annotate(blocks, dismissed)      # chapter labels first: never furniture (pipeline.openers)
    fixes += furniture.classify(blocks, dims, dismissed)
    fixes += fills.classify(blocks, dismissed, {p['page']: (p.get('coverage') or {}).get('unit', 1.0) for p in pages})
    fixes += fills.fragments(blocks, dismissed, dims, known)
    fixes += document.captions_across_pages(blocks, dismissed)
    fixes += captions.continuations(blocks, {p['page']: p.get('typography_ref') for p in pages},
                                    {p['page']: (p.get('coverage') or {}).get('unit', 1.0) for p in pages}, dismissed)
    captions.finalize(blocks)
    fixes = freeze.furniture(blocks, plan, fixes)
    for b in blocks:
        b['lineage'], b['content_source'] = lineage.trace(b), lineage.content_source(b)
    merged_into = {mid: into['into'] for p in pages for into in p.get('merged', []) for mid in into['members']}
    excursus_list = excursus.annotate(blocks, human.get('excursus') or [], merged_into)
    boxes = _box_strands([{**g, 'members': [merged_into.get(m, m) for m in g['members']]} for g in human['groups']],
                         [{'key': k, 'type': e.get('entity_type'), 'members': [merged_into.get(m, m) for m in e.get('members', [])],
                           'verified': True} for k, e in human['assigned'].items()])
    inner = []
    while True:                                       # hierarchy, flow and boxes until box sub-headings settle
        heading_review: dict = {}
        toc = sections.annotate(blocks, dismissed, heading_prior, heading_review,
                                [(p['page'], x.get('text') or '') for p in pages for x in p.get('hidden', [])], model,
                                {p['page']: p.get('typography_ref') for p in pages}, toc_ids)
        flow.annotate(blocks, inserts, boxes)
        auto_groups = structure.suggest(blocks, toc, pages, dismissed)
        auto_groups, box_fixes = document.boxes_across_pages(auto_groups, blocks, dismissed)
        new = document.box_headings(auto_groups, blocks, dismissed)
        if not new:
            break
        inner += new
    fixes = document.real_changes(fixes + inner + document.heading_fixes(blocks) + box_fixes)
    issues = document.heading_issues(blocks, toc)
    group_list = groups.annotate(blocks, human['groups'], merged_into, auto_groups)
    fixes += document.group_reports(group_list, blocks)
    issues += document.group_issues(group_list, blocks)
    return {'sections': toc, 'groups': group_list, 'document_structure': {'fixes': fixes, 'issues': issues},
            'heading_review': heading_review, 'excursus': excursus_list}


def _reviewer_inserts(human) -> frozenset:
    """Segments the reviewer categorised as visual content (figure, table, equation…): inserts by default."""
    return frozenset(m for e in human['assigned'].values() if family_of(e.get('entity_type')) == 'insert'
                     for m in e.get('members', []))


def _equations(human, struct) -> frozenset:
    """Segments categorised as equations: the reviewer's equation entities (pipeline.flow: equations inherit the
    text's role)."""
    return frozenset(m for e in human['assigned'].values() if e.get('entity_type') in flow.EQUATION_TYPES
                     for m in e.get('members', []))


def _margin(entity_list) -> frozenset:
    """Segments in the margin (sidenotes, margin-placed entities): an equation there stays an insert."""
    return frozenset(m for e in entity_list if e.get('placement') == 'margin' or e.get('type') == 'sidenote'
                     for m in e.get('members') or [])


def _box_strands(group_list, entity_list) -> dict[str, str]:
    """segment id -> box strand (pipeline.flow) for every segment categorised as something special: a group with
    a type (example, question, box, figure with text…) or an entity that is not plain visual content (question,
    key terms, historical note, toc…; low-confidence guesses excluded). A segment in several boxes belongs to the
    largest (a solution continues inside its example)."""
    # an equation with its explanation is course text, not a box (pipeline.flow: equations)
    cands = [(f'g:{g["id"]}', g['members']) for g in group_list if g.get('type') and g['type'] not in ('other', 'equation_group')]
    cands += [(f'e:{e["key"]}', e['members']) for e in entity_list
              if e.get('type') and family_of(e['type']) not in (None, 'insert')
              and (e.get('verified') or e.get('confidence') != 'low')]
    out: dict[str, str] = {}
    for key, members in sorted(cands, key=lambda x: -len(x[1])):
        for m in members:
            out.setdefault(m, key)
    return out


def _entity_excursus(blocks, pages, struct, human) -> None:
    """The excursus again, now that the entities are known: the reviewer's, then the automatic ones of entities
    that are excursus by nature (pipeline.excursus.from_entities)."""
    merged_into = {mid: into['into'] for p in pages for into in p.get('merged', []) for mid in into['members']}
    auto = excursus.from_entities(blocks, struct.get('entities') or [], set(human['dismissed']))
    struct['excursus'] = excursus.annotate(blocks, human.get('excursus') or [], merged_into, auto)


def _final_flow(blocks, struct, human) -> None:
    """Reading flow again once the boxes and entities of the whole book are known (every categorised segment is
    an insert by default and reads in its own strand), then the excursus suggestions that depend on it."""
    flow.annotate(blocks, _reviewer_inserts(human), _box_strands(struct['groups'], struct.get('entities') or []),
                  _equations(human, struct), _margin(struct.get('entities') or []))
    struct['excursus_suggestions'] = excursus.suggest(blocks, set(human['dismissed']), flow.continues)


def _classify_entities(out: Path, blocks, struct, human, dims) -> dict:
    """Entity classification (pipeline.entities): after the hierarchy and the boxes, before triage and export.
    Reviewer assignments and verdicts come from the events; rule outcomes of calibration books are priors."""
    prior = [tuple(o) for c in _calibration_books(out) for o in (c.get('entity_outcomes') or [])]
    res = entities.detect(blocks, struct['sections'], struct['groups'], dims, human['entities'], set(human['dismissed']),
                          human['assigned'], prior)
    entities.annotate(blocks, res['entities'])
    return {'entities': res['entities'], 'entity_outcomes': res['outcomes'], 'entity_stats': res['stats']}


def book_profile(human: dict) -> dict:
    """The book's effective output profile (core.profiles): the last output_profile event in force, else the default."""
    ev = human.get('output_profile') or {}
    return profiles.effective(ev.get('profile'), ev.get('overrides'))


def _output_profile(blocks, struct, human) -> dict:
    """The output profile (pipeline.profile) after entities and flow, before triage: what it excludes is no longer
    reviewed, and what a text-only output would lose is."""
    return profile.apply(blocks, struct.get('entities') or [], struct.get('excursus') or [], book_profile(human))


def _spelling(out: Path, blocks, human) -> dict:
    """Spelling proposals (pipeline.spelling) with the dictionaries of the book's OCR languages, if installed."""
    langs = (read_json(out / 'book.json', {}) or {}).get('ocr_lang')
    return spelling.check(blocks, lexicon.lexicon(langs), frozenset(human['dismissed']))


def _glyph_crop(out: Path, pdf: Path, page: int, bbox, name: str) -> dict:
    """A symbol glyph's picture (Κανόνες → Σύμβολα), enlarged; made once (the name is its content key)."""
    dest = out / 'assets' / 'glyphs' / f'{name}.png'
    if not dest.exists():
        pdfio.crop(pdf, page, bbox, dest, pad=1.5, zoom=6.0)
    return {'path': str(dest.relative_to(out))}


def _annotations(out: Path, blocks, human, result) -> dict:
    overrides = {f'{d["block_id"]}#{d.get("n")}': d.get('target') for d in human['decisions']
                 if d['action'] == 'link_reference' and d['seq'] in result['applied']}
    prior = [(a['reason'], 'right' if x.get('ok') else 'wrong') for a in human['accepts'] for x in a.get('sample', [])]
    prior += _calibration_outcomes(out)
    return {'references': references.annotate(blocks, overrides),
            'triage': triage.apply(blocks, prior, human['accepts']),
            'rule_suggestions': rule_suggest.suggest(blocks, human['rules']),
            'latex_check': latex_check.annotate(blocks, latex_render.check)}   # after every content change


def _publish(out: Path, canonical: dict, inp: _Inputs, spec, stale: int, log: Log, for_profile: str | None = None) -> int:
    """Audit, render and write every output atomically; exit code 5 on an integrity failure. The shown build
    writes the book's outputs and becomes its profile's kept version; a profile version (`for_profile`) is written
    straight into its kept place."""
    blocks = canonical['blocks']
    canonical['findings'] = audit.pre_render(canonical, out)
    md = markdown.markdown(canonical)                 # the reader-facing document (also checked by the audit)
    canonical['findings'] += audit.post_render(canonical, md, out)
    rag_profile = ((canonical.get('profile') or {}).get('settings') or {})
    if rag_profile.get('name') == 'rag':              # a RAG book: its RAG output is audited too (it arranges itself)
        canonical['findings'] += audit.rag_export(canonical, rag_profile, rag.markdown(canonical, rag_profile))
    _mark_first_seen(canonical, out)
    canonical['release_status'] = release_status(blocks, canonical['findings'],
                                                 (canonical.get('profile') or {}).get('pending', 0))
    canonical['assets'] = sorted({b['source_crop']['path'] for b in blocks if b.get('source_crop')})
    audit.validate_schema(canonical)
    dest = out if for_profile is None else out / 'cache' / f'.variant-{for_profile}'
    if for_profile is None:
        build_history.keep_previous(out)              # undo/redo back to it is shown at once (no rebuild)
    else:
        dest.mkdir(parents=True, exist_ok=True)
    atomic_write(dest / 'chapter.md', md)
    atomic_write(dest / 'canonical.json', json.dumps(canonical, ensure_ascii=False, separators=(',', ':')))   # compact:
    # a machine file (indenting a 1,000-page book's 140 MB took 1.6 s per build, and every reader parses it)
    atomic_write(dest / 'review_report.html', report.report_html(canonical))
    counts = {'blocks': len(blocks), 'required': sum(b['review'] == 'required' for b in blocks),
              'recommended': sum(b['review'] == 'recommended' for b in blocks),
              'critical': sum(f['severity'] == 'critical' for f in canonical['findings']), 'stale_decisions': stale}
    atomic_write(dest / 'run_manifest.json', json.dumps({
        'built_utc': canonical['run']['built_utc'], 'source_sha256': inp.src['sha256'],
        'pages': inp.src['pages_processed'], 'release_status': canonical['release_status'],
        'extraction': inp.extraction, 'specialized': spec, 'counts': counts}, ensure_ascii=False, indent=2, default=str))
    if for_profile is None:
        build_history.record(out, canonical, inp.human)
        build_history.keep_variant(out, (canonical.get('profile') or {}).get('name') or profiles.DEFAULT)
    else:
        build_history.record(dest, canonical, inp.human, meta_file=dest / 'meta.json')
        build_history.keep_variant(out, for_profile, src=dest)
        shutil.rmtree(dest, ignore_errors=True)
    log(f'built: {counts} release_status={canonical["release_status"]}' + (f' (profile version: {for_profile})' if for_profile else ''))
    integrity = any(f['severity'] == 'critical' and f['type'].startswith('INTEGRITY') for f in canonical['findings'])
    return 5 if integrity else 0


def _mark_first_seen(canonical: dict, out: Path):
    """Each finding keeps the build in which it FIRST appeared (`first_seen` = that build's run.built_utc; finding
    ids are content-derived, pipeline.audit.finding). A finding new in this build carries this build's time, so the
    UI can point at what a rebuild just added."""
    prev = read_json(out / 'canonical.json') or {}
    seen = {f['id']: f.get('first_seen') for f in prev.get('findings', [])}
    now = canonical['run']['built_utc']
    for f in canonical['findings']:
        f['first_seen'] = seen.get(f['id']) or now


def _calibration_outcomes(out: Path) -> list[tuple[str, str]]:
    """Reviewer outcomes of the calibration books listed in book.json ('calibrate_with': sibling book ids).

    This is a read-model query ACROSS aggregates: the sibling's projection is read for statistics (which flags
    proved right or wrong under review) and contributes no decision to this book. Decisions of THIS book still
    come only from its own event log."""
    return [o for other in _calibration_books(out) for o in triage.collect(other.get('blocks', []))]


def _calibration_books(out: Path) -> list[dict]:
    """Projections of the calibration books listed in book.json ('calibrate_with': sibling book ids)."""
    ids = (read_json(out / 'book.json', {}) or {}).get('calibrate_with') or []
    return [c for bid in ids if bid != out.name and (c := read_json(out.parent / bid / 'canonical.json'))]


# ---------------------------------------------------------------- page previews (rebuild one page at once)
# After a PAGE-LOCAL action (core.decisions.event_pages) only that page is rebuilt: the page-local stages run on it
# (composition, specialised models from cache, decisions, notation, LaTeX check) and the result is written as a
# PAGE PREVIEW (cache/page_preview/pNNNN.json), never into canonical.json — the book's full projection stays
# consistent for exports and book-wide views until the next full rebuild, which deletes the previews.
# Book-wide fields of a segment (hierarchy, furniture, groups, entities, references, cross-page captions, triage)
# cannot be recomputed from one page: an UNCHANGED segment is taken verbatim from the full projection; a changed
# one keeps those fields from it (BOOK_WIDE_FIELDS / BOOK_WIDE_REASONS). A preview is valid only for the full
# build it was made from (base = run.built_utc).
BOOK_WIDE_FIELDS = ('role', 'excluded', 'heading_level', 'heading_level_source', 'heading_style', 'heading_hints',
                    'heading_evidence', 'heading_shift', 'section_path', 'running_head', 'engine_rank',
                    'style_of_numbered', 'human_style', 'model', 'typography_rel', 'flow', 'entities', 'references', 'references_dismissed',
                    'box_head', 'groups', 'review_triage', 'excursus', 'excursus_root', 'profile_omitted',
                    'strand', 'continue_hint', 'continues_target_broken', 'opener_for', 'chapter_opener',
                    'flow_frozen', 'flow_machine')
BOOK_WIDE_RELATIONS = ('continues_in', 'continues_from', 'continues_strand', 'interrupted_by', 'refers_to')
BOOK_WIDE_REASONS = ('EXCLUDED_AS_PAGE_FURNITURE', 'ENGINE_FURNITURE_IN_BODY', 'CAPTION_CONTINUATION',
                     'CAPTION_ACROSS_PAGES', 'HEADING_NUMBER_DUPLICATE', 'HEADING_NUMBER_OUT_OF_ORDER',
                     'REFERENCE_AMBIGUOUS', 'TRIAGE_DOWNGRADED', 'ACCEPTED_BY_SAMPLING', 'PROFILE_BOUNDARY_CHECK')


def preview_path(out: Path, page: int) -> Path:
    return out / PREVIEW_DIR / f'p{page:04d}.json'


def read_preview(out: Path, page: int, canonical: dict | None) -> dict | None:
    """The page's preview if it was made from the current full build, else None."""
    pv = read_json(preview_path(out, page))
    base = ((canonical or {}).get('run') or {}).get('built_utc')
    return pv if pv and base and pv.get('base') == base else None


def dirty_pages(out: Path, canonical: dict | None = None) -> list[int]:
    """Pages with page-local actions recorded after the last full build that no valid preview includes yet.
    `canonical`: the full projection when the caller already has it loaded (it is large)."""
    c = canonical if canonical is not None else (read_json(out / 'canonical.json') or {})
    last = (c.get('human') or {}).get('last_seq', 0)
    evs = EventStore(out).load()
    by_seq = {e['seq']: e for e in evs}
    regions = {e['region']['id']: int(e['region']['page']) for e in evs if e['type'] == 'region_add'}
    merges_ = {e['merge']['id']: int(e['merge']['page']) for e in evs if e['type'] == 'merge_add'}
    # an action undone before any build saw it (and an undo-redo round trip) changes nothing on a page that
    # shows the full build; a page with a preview is redone (the preview may show the undone action)
    changed = net_changes(evs, last)
    matters = lambda e: e['seq'] in changed or any(t in changed for t in e.get('targets') or ())
    covered: dict[int, int] = {}
    previewed: set[int] = set()
    dirty: set[int] = set()
    shown = ((c.get('profile') or {}).get('name')) or profiles.DEFAULT      # the profile these outputs were built for
    for e in evs:
        if e['seq'] <= last or not scopes.concerns(e, by_seq, shown):     # another profile's action: not this page
            continue
        for p in event_pages(e, by_seq, regions, merges_) or ():
            if p not in covered:
                pv = read_preview(out, p, c)
                covered[p] = pv['last_seq'] if pv else last
                if pv:
                    previewed.add(p)
            if e['seq'] > covered[p] and (p in previewed or matters(e)):
                dirty.add(p)
    return sorted(dirty)


def build_page(out: Path, page: int, log: Log = print, runner: SpecializedRunner = specialized.run) -> int:
    """Rebuild ONE page as a preview (see above). 0 ok; 2 nothing to do (no full build yet / page not processed);
    other codes as build(). Own lock (not the book's): a page preview never waits for a running full build, whose
    end (_catch_up_previews) takes the same lock and redoes what changed meanwhile."""
    with core_model.identity_scope(book_identity(out)), book_lock(out, 'preview'):
        return _build_page(out, page, log, runner)


def _build_page(out: Path, page: int, log: Log, runner: SpecializedRunner) -> int:
    prev = read_json(out / 'canonical.json')
    if not prev:
        return 2
    inp = _load_inputs(out, log)
    if isinstance(inp, int):
        return inp
    if page not in inp.src['pages_processed']:
        return 2
    t0 = time.perf_counter()
    one = _Inputs({**inp.src, 'pages_processed': [page]}, inp.pdf, inp.extraction, inp.regions_index, inp.human, inp.crossread)
    blocks, pages, contexts, _ = _compose_pages(out, one, lambda *a, **k: None)
    enrich.enrich(out, blocks, runner, True, log)
    freeze.page_local(blocks, freeze.Plan({p: r for p, r in CheckStore(out).checked().items() if p == page}, inp.human, prev),
                      _merge_parts(inp))
    _seal_machine_result(blocks)
    sha = inp.src['sha256']
    page_merges = [m for m in inp.human['merges'] if int(m['page']) == page]
    ids = {b['id'] for b in blocks} | {merge.merged_id(sha, m) for m in page_merges}
    human = {**inp.human, 'merges': page_merges, 'decisions': [d for d in inp.human['decisions'] if d['block_id'] in ids]}
    result, _ = _apply_decisions(blocks, pages, contexts, _Inputs(one.src, one.pdf, one.extraction, one.regions_index, human, one.crossread))
    notation.annotate(blocks)
    captions.finalize(blocks)
    profile.text_policy(blocks, book_profile(inp.human))  # the reviewer sees what the output will say
    old = {b['id']: b for b in prev.get('blocks', []) if b['page'] == page}
    merged = [_preview_block(b, old.get(b['id'])) for b in blocks]
    tables.annotate(merged, book_profile(inp.human).get('table_default'))   # entities kept from the full build
    mark = (inp.human.get('glossary_pages') or {}).get(page)          # the reviewer's word, else the full build's
    glossary.annotate(merged, pages=[page] if mark or (mark is None and page in ((prev.get('glossary') or {}).get('pages') or [])) else [])
    profile.review_policy([b for b in merged if b.get('preview_changed') or b.get('preview_new')], book_profile(inp.human))
    latex_check.annotate(merged, latex_render.check)
    info = {**pages[0], **page_summary(merged)}
    last = max((e['seq'] for e in inp.human['history']), default=0)
    atomic_write(preview_path(out, page), json.dumps({
        'base': prev['run']['built_utc'], 'page': page, 'last_seq': last, 'built_utc': datetime.now(timezone.utc).isoformat(),
        'applied': result['applied'], 'stale': result['stale'], 'info': info, 'blocks': merged}, ensure_ascii=False))
    log(f'page {page} preview: {len(merged)} segments, {sum(b["review"] == "required" for b in merged)} required, '
        f'{round(time.perf_counter() - t0, 1)} s')
    return 0


def _same(a: dict, b: dict) -> bool:
    seqs = lambda x: [d['seq'] for d in x.get('decisions', [])]
    return (a.get('auto_hash') == b.get('auto_hash') and seqs(a) == seqs(b) and a['chosen'] == b['chosen']
            and a['geometry']['bbox'] == b['geometry']['bbox'] and a['kind'] == b['kind'])


def _preview_block(new: dict, old: dict | None) -> dict:
    """An unchanged segment: the full projection's version (all book-wide fields exact). A changed one: the page
    rebuild's version, keeping the book-wide fields and reasons of the full projection."""
    if old is not None and _same(new, old):
        return {**old, 'reading_order': new['reading_order']}
    if old is None:
        return {**new, 'preview_new': True}
    out = dict(new)
    for k in BOOK_WIDE_FIELDS:
        if k in old:
            out[k] = old[k]
    for r in BOOK_WIDE_REASONS:
        if r in old.get('reasons', []) and r not in out['reasons']:
            flag(out, r, **((old.get('evidence') or {}).get(r) or {}))
    rel_old, rel_new = old.get('relations') or {}, out.get('relations') or {}
    kept = {k: rel_old[k] for k in BOOK_WIDE_RELATIONS if k in rel_old and k not in rel_new}
    if kept:                                           # links the book-wide stages made (flow, references): a page
        out['relations'] = rel_new = {**rel_new, **kept}   # rebuilt alone must not cut a paragraph from its rest
    if rel_old.get('caption_for') and not rel_new.get('caption_for') and page_of(rel_old['caption_for']) != out['page']:
        out['relations'] = {**rel_new, 'caption_for': rel_old['caption_for']}    # a caption across pages
    out['preview_changed'] = True
    return out
