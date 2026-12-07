"""Stage: assemble one page's blocks from engine output, coverage analysis and reviewer layout edits.

Order of sources (all end up in one reading-ordered list):
  1. Marker blocks (primary reading order), each routed by kind and checked (pipeline.checks)
  2. Docling-only regions (Marker missed them)          -> visible excerpts with Docling text as candidate
  3. Printed ink no engine covered                      -> visible excerpts
  4. Conservative full-page excerpt if Marker failed
  5. Reviewer regions (layout corrections)              -> replace the engine boxes they cover
Hidden blocks (reviewer) are removed from the flow but listed in page info, so nothing disappears silently.
"""
from __future__ import annotations

import json
import os
import uuid

from ..core import chem
from ..core import geometry as geo
from ..core import mathspans
from ..core import rules as book_rules
from ..core.model import block_id, content_hash, new_block, origin
from ..core.reasons import flag
from ..core.symbols import strip_math_delimiters
from ..core.text import plain_text, similarity
from . import engine_json
from .checks import Evidence, layout_splits, run_text_checks
from .context import PageContext
from .coverage import uncovered_ink_regions
from . import glyphs
from .fills import is_text


def assemble(ctx: PageContext, regions: list[dict], region_index: dict, hidden: set) -> tuple[list, dict]:
    seq = [_from_marker(ctx, eb) for eb in ctx.marker]
    for blk in _docling_only(ctx):
        seq.insert(_index(seq, blk), blk)
    regs, cov = _coverage(ctx)
    for r in regs:
        blk = _uncovered(ctx, r)
        seq.insert(_index(seq, blk), blk)
    if not ctx.marker or ctx.engines['marker'].get('status') != 'OK':
        seq.insert(0, _full_page(ctx))
    info = {'page': ctx.page, 'engines': ctx.engines, 'coverage': cov, 'median_text_density': ctx.median_density,
            'components': [{k: c[k] for k in ('marker', 'docling', 'status', 'shape', 'text_similarity')}
                           for c in ctx.alignment['components']],
            'replaced_by_region': [], 'hidden': []}
    # Regions apply in event order: a later region supersedes whatever it covers, engine blocks AND earlier
    # reviewer regions (re-tagging or redrawing the same box never leaves duplicates behind), and takes their place.
    for reg in [r for r in regions if int(r['page']) == ctx.page]:
        rblk = _from_region(ctx, reg, region_index.get(reg['id']))
        keep, first = [], None
        for b in seq:
            if geo.covered_by(b['geometry']['bbox'], reg['bbox']) >= 0.6:
                info['replaced_by_region'].append({'block_id': b['id'], 'region': reg['id'],
                                                   'bbox': b['geometry']['bbox'],
                                                   'superseded_region': b.get('region_id')})
                first = len(keep) if first is None else first
            else:
                keep.append(b)
        seq = keep
        # Order preservation: a region that replaces segments takes the reading position of the first one it
        # replaces (re-tagging, redrawing or re-OCR never moves content); only a region over new ground is placed
        # by geometry.
        seq.insert(first if first is not None else _index(seq, rblk), rblk)
    # hidden by the reviewer: never in the output, but what was printed there stays EVIDENCE for book-wide
    # inference (a hidden chapter outline still tells which titles are siblings)
    info['hidden'] = [{'block_id': b['id'], 'bbox': b['geometry']['bbox'], 'kind': b['kind'],
                       'text': (b['chosen'].get('text') if b['chosen'].get('type') == 'text' else None)
                       or next((c['text'] for c in b.get('candidates', []) if (c.get('text') or '').strip()), '')}
                      for b in seq if b['id'] in hidden]
    seq = [b for b in seq if b['id'] not in hidden]
    glyphs.apply(ctx, seq)                             # symbol-font letters the text layer lost (α, β, →)
    glyphs.second_reading(seq)                         # Greek letters an OCR dropped that the other engine read
    info['layout_splits'] = layout_splits(seq, ctx.width)
    for i, b in enumerate(seq, 1):
        b['reading_order'] = i
        if _typography_relevant(b):
            ctx.typography(b)
    info['typography_ref'] = ctx.body_typography(seq)
    _table_ink(ctx, seq)
    return seq, info


TABLE_INK_SCALE = 4.0      # raster scale (pixels per page unit) of the table line measurement


def _table_ink(ctx: PageContext, seq) -> None:
    """The printed lines of every table (pipeline.tables.ink_lines): geometric evidence for term lists whose long
    items wrap onto an indented line. Cached by content; the page is rasterised only when a table is not cached."""
    import hashlib

    from . import tables
    todo = [b for b in seq if b['kind'] == 'table']
    if not todo or ctx.imaging is None:
        return
    cache = ctx.out / 'cache' / 'coverage'
    page_img = None
    for b in todo:
        bbox = [round(v, 1) for v in b['geometry']['bbox']]
        key = hashlib.sha1(json.dumps([*origin(ctx.doc_sha, ctx.page), bbox, TABLE_INK_SCALE, tables.INK_VERSION]).encode()).hexdigest()[:20]
        f = cache / f'table_{key}.json'
        try:
            b['ink_lines'] = json.loads(f.read_text())
            continue
        except (OSError, ValueError):
            pass
        try:
            if page_img is None:
                raster = getattr(ctx.imaging, 'ink_raster', None) or ctx.imaging.gray_raster
                page_img = raster(ctx.pdf, ctx.page, TABLE_INK_SCALE)[0]
            b['ink_lines'] = _measure_table(page_img, bbox)
        except (OSError, ValueError, RuntimeError):
            b['ink_lines'] = []                       # no evidence: nothing is joined
            continue
        cache.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + f'.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp')
        tmp.write_text(json.dumps(b['ink_lines']))
        tmp.replace(f)


def _measure_table(page_img, bbox, pad: float = 2.0) -> list[dict]:
    import numpy as np
    from PIL import ImageFilter

    from . import tables
    S = TABLE_INK_SCALE
    X0, Y0 = max(0, int((bbox[0] - pad) * S)), max(0, int((bbox[1] - pad) * S))
    X1, Y1 = min(page_img.width, int((bbox[2] + pad) * S)), min(page_img.height, int((bbox[3] + pad) * S))
    if X1 - X0 < 4 or Y1 - Y0 < 4:
        return []
    crop = page_img.crop((X0, Y0, X1, Y1))
    # local background (median over ~31 px), computed on an 8x smaller copy: a full-size median filter costs seconds
    small = crop.resize((max(1, crop.width // 8), max(1, crop.height // 8)))
    bg = np.asarray(small.filter(ImageFilter.MedianFilter(5)).resize(crop.size), dtype=np.float32)
    dark = np.asarray(crop, dtype=np.float32) < bg * 0.72      # local background: tinted boxes, uneven light
    return tables.ink_lines(dark, X0 / S, Y0 / S, 1 / S)


TYPO_MAX_CHARS = 220


def _typography_relevant(b) -> bool:
    """Headings, captions and short lines (possible unrecognised headings): their print size is evidence for the
    book-wide hierarchy (pipeline.sections)."""
    t = (b['chosen'].get('text') or '') if b['chosen'].get('type') == 'text' else ''
    return b['kind'] in ('heading', 'caption') or (b['kind'] == 'paragraph' and 0 < len(t) <= TYPO_MAX_CHARS * 3)


# ---------------------------------------------------------------- helpers
def _coverage(ctx: PageContext):
    """Uncovered ink, cached by content (source, page, engine boxes, analysis parameters): every re-projection after
    a reviewer click would otherwise re-rasterise every page."""
    import hashlib

    from . import coverage
    boxes = [[round(v, 1) for v in b['bbox']] for b in ctx.marker + ctx.docling]
    ocr_on = ctx.quick_ocr is not None
    key = hashlib.sha1(json.dumps([*origin(ctx.doc_sha, ctx.page), boxes, round(ctx.unit, 4), coverage.CELL_UNITS,
                                   coverage.MIN_AREA_UNITS, coverage.BOX_PAD_UNITS, 'ink-v2',
                                   ['ocr-v1', ctx.ocr_lang] if ocr_on else None]).encode()).hexdigest()[:20]
    f = ctx.out / 'cache' / 'coverage' / f'{key}.json'
    try:
        hit = json.loads(f.read_text())
        return hit['regions'], hit['info']
    except (OSError, ValueError, KeyError):
        pass
    regs, info = uncovered_ink_regions(ctx.imaging, ctx.pdf, ctx.page, boxes, ctx.unit)
    if ocr_on:                                         # what the uncovered ink SAYS (evidence: is it text at all?)
        for i, r in enumerate(regs):
            png = f.parent / 'ocr' / f'{key}_{i}.png'
            try:
                ctx.imaging.crop(ctx.pdf, ctx.page, r['bbox'], png, pad=0)     # exactly the region: no neighbours
                r['ink_text'] = ctx.quick_ocr(png, ctx.ocr_lang)
            except (OSError, ValueError):
                r['ink_text'] = None
            finally:
                png.unlink(missing_ok=True)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + f'.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp')
    tmp.write_text(json.dumps({'regions': regs, 'info': info}))
    tmp.replace(f)
    return regs, info



def _index(seq, blk) -> int:
    return geo.insertion_index([b['geometry'].get('engine_bbox') or b['geometry']['bbox'] for b in seq],
                               blk['geometry']['bbox'])


def _set_text(ctx: PageContext, blk: dict, text: str, provenance: str, second_text: str = ''):
    """Machine text -> book rules -> chosen. machine_hash identifies the raw engine choice for decisions.
    Rules skip occurrences that the independent reading confirms (see core.rules.apply)."""
    blk['chosen'] = {'type': 'text', 'text': text, 'provenance': provenance}
    blk['machine_hash'] = content_hash(blk['chosen'])
    fixed, changes = book_rules.apply(text, ctx.rules, blk['id'], second_text, ctx.page)
    if changes:
        blk['chosen'] = {'type': 'text', 'text': fixed, 'provenance': provenance + ' + book rules'}
        flag(blk, 'BOOK_RULE_APPLIED')
    repaired, latex_changes, resolved = mathspans.repair(fixed)    # after the rules: their «<id>#<n>» stay put
    if latex_changes:
        # an approval of the text before this repair still stands (pipeline.overlay._approve): the repair is
        # notation only, logged in rule_corrections, and must not send approved segments back to review
        blk['pre_latex'] = {'hash': content_hash(blk['chosen']), 'text': fixed, 'repaired': repaired}
        blk['chosen'] = {'type': 'text', 'text': repaired, 'provenance': blk['chosen']['provenance'] + ' + latex delimiters'}
        flag(blk, 'LATEX_DELIMITERS_FIXED')
    if not resolved:
        flag(blk, 'LATEX_DOLLARS_UNBALANCED')
    if changes or latex_changes:
        blk['rule_corrections'] = changes + latex_changes
    _rule_candidates(ctx, blk, text)


def _rule_candidates(ctx: PageContext, blk: dict, machine: str) -> None:
    """The engines' readings as the reviewer sees and picks them: with the book rules applied too (the original
    stays in candidate['text_raw']), so a rule shows in every reading and choosing an engine keeps it. Occurrences
    are numbered on the machine text (core.rules exclusions «<id>#<n>»): a rule the reviewer excluded somewhere in
    this segment changes only the reading those numbers refer to."""
    cands = [c for c in blk.get('candidates') or [] if (c.get('text_raw') or c.get('text') or '').strip()]
    for c in cands:
        raw = c.get('text_raw') or c['text']
        other = next(((o.get('text_raw') or o['text']) for o in cands if o is not c), '')
        rules = ctx.rules if raw == machine else \
            [r for r in ctx.rules if not any(x.startswith(blk['id'] + '#') for x in r.get('exclude') or ())]
        fixed, changes = book_rules.apply(raw, rules, blk['id'], other, ctx.page) if rules else (raw, [])
        fixed, latex_changes, _ = mathspans.repair(fixed)
        changes += latex_changes
        if changes:
            c['text_raw'], c['text'], c['rule_corrections'] = raw, fixed, changes


# ---------------------------------------------------------------- segment ids (shared with pipeline.crossread)
def marker_id(ctx: PageContext, eb: dict) -> str:
    return block_id(ctx.doc_sha, ctx.page, eb['ref'] + json.dumps([round(v) for v in eb['bbox']]))


def docling_id(ctx: PageContext, d: dict) -> str:
    return block_id(ctx.doc_sha, ctx.page, d['ref'] + json.dumps([round(v) for v in d['bbox']]))


def uncovered_id(ctx: PageContext, reg: dict) -> str:
    return block_id(ctx.doc_sha, ctx.page, 'uncovered' + json.dumps([round(v) for v in reg['bbox']]))


def docling_only_blocks(ctx: PageContext):
    """Docling boxes Marker missed (no Marker box in their component), minus labels inside figures and specks."""
    dref = ctx.docling_by_ref()
    for comp in ctx.alignment['components']:
        if comp['marker']:
            continue
        for r in comp['docling']:
            d = dref[r]
            inside_figure = any(geo.covered_by(d['bbox'], fb) > 0.8 for fb in ctx.picture_boxes if fb != d['bbox'])
            if (inside_figure and d['kind'] != 'figure') or geo.area(d['bbox']) < 150 * ctx.unit ** 2:
                continue                       # figure labels are attached to the figure; specks ignored
            yield d


def cross_readings(ctx: PageContext, bid: str) -> dict | None:
    """What the OTHER engines read in a segment only one engine found (pipeline.crossread), read before review:
    {engine: {text, latex, status, candidate}}, or None when it was not cross-read."""
    x = ctx.cross.get(bid)
    if not x or not x.get('engines'):
        return None
    height = x['read_bbox'][3] - x['read_bbox'][1]
    out = {}
    for eng, rec in x['engines'].items():
        r = _reading(ctx, eng, rec, height)
        r['candidate'] = {'engine': eng, 'version': rec.get('version'), 'ref': f'crossread:{eng}', 'status': rec.get('status'),
                          'raw_file': rec.get('raw_json'), 'text': r['text'], 'latex': r['latex'],
                          'bbox': x['read_bbox'], 'confidence': None}
        out[eng] = r
    return out


def _reading(ctx: PageContext, eng: str, rec: dict, height: float) -> dict:
    """An engine's reading of a cropped region (one page of a region run): text (figures left out) and LaTeX."""
    if eng == 'tesseract':                            # read directly (pipeline.crossread.tesseract)
        return {'text': rec.get('text') or '', 'latex': [], 'status': rec.get('status')}
    texts, latex = [], []
    if rec.get('status') == 'OK':
        try:
            raw = json.loads((ctx.out / rec['raw_json']).read_text())
            pno = rec.get('page', 1)                      # regions read together: one page each
            blocks = engine_json.marker_blocks(raw, pno) if eng == 'marker' else engine_json.docling_blocks(raw, pno, height)
        except (OSError, ValueError, KeyError, TypeError):
            return {'text': '', 'latex': [], 'status': 'RAW_UNPARSEABLE'}
        for b in sorted(blocks, key=lambda b: b['order']):
            if b['text'] and b['kind'] != 'figure':
                texts.append(b['text'])
            latex += b['latex']
    return {'text': '\n'.join(texts), 'latex': latex, 'status': rec.get('status')}


AGREE = 0.6                    # the alignment's own threshold for «matched» (pipeline.align)


def _from_marker(ctx: PageContext, eb: dict) -> dict:
    comp = ctx.component(eb['ref'])
    dref = ctx.docling_by_ref()
    dcs = [dref[r] for r in comp['docling']]
    bid = marker_id(ctx, eb)
    # Conservative geometry: union with matched Docling boxes (engines under-report extents); the engine's
    # own box is kept for column-aware placement.
    geom = eb['bbox']
    if comp['status'] in ('matched', 'matched_geometry_only') and len(comp['marker']) == 1 and dcs:
        geom = geo.union([eb['bbox']] + [d['bbox'] for d in dcs])
    blk = new_block(bid, ctx.page, eb['kind'] if eb['kind'] != 'unknown' else 'paragraph', geom, source='marker',
                    role=eb['role'], engine_label=f"marker:{eb['label']}",
                    candidates=[ctx.candidate(eb)] + [ctx.candidate(d) for d in dcs],
                    match={'status': comp['status'], 'shape': comp['shape'], 'text_similarity': comp['text_similarity']},
                    relations={'marker_group': eb['group']})
    blk['geometry']['engine_bbox'] = [round(v, 2) for v in eb['bbox']]
    levels = {d['engine']: d['extra']['heading_level'] for d in [eb] + dcs if d['extra'].get('heading_level')}
    if levels:
        blk['engine_heading_levels'] = levels
    blk['source_crop'] = ctx.crop(bid, geom)
    latex = ' '.join(eb['latex'])
    if eb['kind'] == 'molecular_structure' and chem.is_equation(latex):
        _as_equation(blk, latex, eb['ref'], chemical=True)
    elif eb['kind'] in ('figure', 'molecular_structure'):
        _as_figure(ctx, blk, eb, dcs)
    elif eb['kind'] == 'math':
        _as_equation(blk, latex or eb['text'], eb['ref'], chemical=False)
    elif not plain_text(eb['text']) and (other := _other_reading(inside := _inside(ctx, eb, dcs))):
        _set_text(ctx, blk, other, ','.join(d['ref'] for d in inside if plain_text(d['text'])))
        flag(blk, 'MARKER_EMPTY_OTHER_READ')           # one reading: the crop stays visible for review
        run_text_checks(blk, Evidence(kind=blk['kind'], latex=[], agreement='single_engine', similarity=None,
                                      second_text=''))
    elif not plain_text(eb['text']):
        _as_empty(blk, eb['role'])
    else:
        ev = _marker_evidence(ctx, eb, comp, dcs)
        x = cross_readings(ctx, bid) if comp['status'] == 'single_engine' else None
        if x and 'tesseract' in x:                     # Docling missed the box: Tesseract's reading of the same pixels
            dl = x['tesseract']
            blk['candidates'].append(dl['candidate'])
            if plain_text(dl['text']):
                sim = similarity(eb['text'], dl['text'])
                agreement = 'matched' if sim >= AGREE else 'conflict'
                blk['match'] = {'status': agreement, 'shape': 'crossread', 'text_similarity': sim}
                ev = Evidence(kind=ev.kind, latex=ev.latex, agreement=agreement, similarity=sim, second_text=dl['text'],
                              inside_figure=ev.inside_figure, density_ratio=ev.density_ratio)
            flag(blk, 'CROSS_READ')
        _set_text(ctx, blk, eb['text'], eb['ref'], ev.second_text)
        run_text_checks(blk, ev)
    return blk


def _marker_evidence(ctx: PageContext, eb: dict, comp: dict, dcs: list) -> Evidence:
    density = None
    if ctx.median_density and eb['kind'] == 'paragraph' and geo.area(eb['bbox']) > ctx.min_paragraph_area:
        density = (len(plain_text(eb['text'])) / geo.area(eb['bbox'])) / ctx.median_density
    return Evidence(kind=eb['kind'], latex=eb['latex'], agreement=comp['status'], similarity=comp['text_similarity'],
                    second_text=' '.join(d['text'] for d in dcs if d['text']),
                    inside_figure=any(geo.covered_by(eb['bbox'], fb) > 0.6 for fb in ctx.picture_boxes
                                      if fb != eb['bbox']),
                    density_ratio=density)


def _as_equation(blk, latex, ref, chemical: bool):
    blk['kind'] = 'chemical_reaction' if chemical else 'math'
    blk['chosen'] = {'type': 'latex', 'latex': strip_math_delimiters(latex), 'provenance': ref}
    blk['machine_hash'] = content_hash(blk['chosen'])
    blk['needs_unimernet'] = True
    blk['display_crop'] = True          # until independent agreement (enrich stage)
    if chemical:
        flag(blk, 'CHEM_EQUATION_NOTATION_UNVERIFIED')


def _as_figure(ctx, blk, eb, dcs):
    labels = [d['text'] for d in ctx.docling if d['kind'] != 'figure' and geo.covered_by(d['bbox'], eb['bbox']) > 0.8]
    cls = chem.classify_visual(labels + [eb['text']], [c for d in dcs for c in d['extra'].get('classification', [])])
    if eb['kind'] == 'molecular_structure' and cls['kind'] == 'figure':
        cls['kind'] = 'molecular_structure'     # Marker's own chemistry label wins over a generic picture class
    blk.update(kind=cls['kind'], classification=cls, figure_text_candidates=labels, display_crop=True)
    blk['chosen'] = {'type': 'image_only', 'provenance': 'source_crop'}
    blk['machine_hash'] = content_hash(blk['chosen'])
    if cls['kind'] == 'lewis_structure':
        flag(blk, 'LEWIS_DOTS_IMAGE_AUTHORITATIVE')
    elif cls['kind'] == 'molecular_structure':
        flag(blk, 'CHEM_STRUCTURE_IMAGE_AUTHORITATIVE')


INSIDE = 0.8                   # a Docling piece read for an empty Marker box must lie (this much) inside it


def _inside(ctx: PageContext, eb: dict, dcs: list) -> list:
    """The Docling pieces lying inside Marker's box (with a small margin): the alignment may match one Marker box
    to a much larger Docling element (a whole contents list), whose text is not this box's."""
    p = PAD * ctx.unit
    box = [eb['bbox'][0] - p, eb['bbox'][1] - p, eb['bbox'][2] + p, eb['bbox'][3] + p]
    return [d for d in dcs if geo.covered_by(d['bbox'], box) >= INSIDE]


PAD = 3.0


def _other_reading(dcs: list) -> str:
    """Docling's reading of a box Marker read as EMPTY (a chapter band «C H A P T E R 4», a letter-spaced or
    coloured title): its pieces in reading order (top to bottom, left to right). Text one engine read is never
    dropped for an image because the other engine read nothing."""
    parts = [d for d in dcs if plain_text(d['text'])]
    lines: list[list[dict]] = []                       # pieces sharing a line (vertical overlap): a big «4» beside
    for d in sorted(parts, key=lambda d: d['bbox'][1]):  # «CHAPTER» starts higher but is on the same line
        top, bot = d['bbox'][1], d['bbox'][3]
        line = next((ln for ln in lines if min(bot, max(x['bbox'][3] for x in ln)) - max(top, min(x['bbox'][1] for x in ln))
                     >= 0.5 * min(bot - top, max(x['bbox'][3] for x in ln) - min(x['bbox'][1] for x in ln))), None)
        (line.append(d) if line is not None else lines.append([d]))
    return ' '.join(x['text'].strip() for ln in lines for x in sorted(ln, key=lambda x: x['bbox'][0]))


def _as_empty(blk, role):
    blk['original_kind'] = blk['kind']
    blk['kind'] = 'excerpt'
    blk['machine_hash'] = content_hash(blk['chosen'])
    if role in ('page_header', 'page_footer'):
        flag(blk, 'RUNNING_HEADER_EMPTY')
    else:
        flag(blk, 'EMPTY_OCR_TEXT', review='required' if blk['source_crop']['ink_fraction'] > 0.005 else 'recommended')


def _docling_only(ctx: PageContext):
    for d in docling_only_blocks(ctx):
        bid = docling_id(ctx, d)
        blk = new_block(bid, ctx.page, 'excerpt', d['bbox'], source='docling', role=d['role'],
                        engine_label=f"docling:{d['label']}", original_kind=d['kind'], candidates=[ctx.candidate(d)],
                        match={'status': 'single_engine', 'shape': '0:1', 'text_similarity': None})
        blk['source_crop'] = ctx.crop(bid, d['bbox'], pad=14)
        blk['machine_hash'] = content_hash(blk['chosen'])
        x = cross_readings(ctx, bid)
        if x and 'marker' in x and _docling_only_read(ctx, blk, d, x['marker']):
            yield blk
            continue
        flag(blk, 'SINGLE_ENGINE_DOCLING')
        yield blk


def _docling_only_read(ctx: PageContext, blk: dict, d: dict, mk: dict) -> bool:
    """A box only Docling found, read by Marker too (pipeline.crossread). It becomes content like any other segment
    when the two independent readings agree (an equation: when Marker read its LaTeX; equations are always
    reviewed); otherwise it stays a visible excerpt with both readings offered (False: still SINGLE_ENGINE_DOCLING)."""
    blk['candidates'].append(mk['candidate'])
    flag(blk, 'CROSS_READ')
    if d['kind'] == 'math' and mk['latex']:
        blk.pop('original_kind', None)
        latex = ' '.join(mk['latex'])
        _as_equation(blk, latex, 'crossread:marker', chemical=chem.is_equation(latex))
        blk['match'] = {'status': 'single_engine', 'shape': 'crossread', 'text_similarity': None}
        return True
    if d['kind'] not in ('paragraph', 'heading', 'caption') or not plain_text(mk['text']) or not plain_text(d['text']):
        return False
    sim = similarity(mk['text'], d['text'])
    blk['match'] = {'status': 'matched' if sim >= AGREE else 'conflict', 'shape': 'crossread', 'text_similarity': sim}
    if sim < AGREE:
        return False
    blk['kind'] = d['kind']
    blk.pop('original_kind', None)
    blk['display_crop'] = False
    _set_text(ctx, blk, mk['text'], 'crossread:marker', d['text'])
    run_text_checks(blk, Evidence(kind=d['kind'], latex=mk['latex'], agreement='matched', similarity=sim,
                                  second_text=d['text']))
    return True


def _uncovered(ctx, reg) -> dict:
    bid = uncovered_id(ctx, reg)
    blk = new_block(bid, ctx.page, 'excerpt', reg['bbox'], source='coverage', original_kind='unknown',
                    ink_cells=reg['ink_cells'], ink_band={k: reg[k] for k in ('band', 'band_y') if k in reg},
                    ink_text=reg.get('ink_text'))
    if is_text(reg.get('ink_text')):                   # the ink reads as words: offered as a candidate reading
        blk['candidates'].append({'engine': 'tesseract', 'ref': 'tesseract:uncovered-region', 'text': reg['ink_text'],
                                  'bbox': reg['bbox']})
    blk['source_crop'] = ctx.crop(bid, reg['bbox'], pad=16)
    blk['machine_hash'] = content_hash(blk['chosen'])
    flag(blk, 'UNCOVERED_INK_REGION')
    if reg['bbox'][1] > 0.75 * ctx.height:
        flag(blk, 'MISSING_BOTTOM_TEXT')
    return blk


def _full_page(ctx) -> dict:
    bid = block_id(ctx.doc_sha, ctx.page, 'fullpage')
    blk = new_block(bid, ctx.page, 'excerpt', [0, 0, ctx.width, ctx.height], source='fallback', original_kind='page')
    blk['source_crop'] = ctx.crop(bid, [0, 0, ctx.width, ctx.height], pad=0)
    blk['machine_hash'] = content_hash(blk['chosen'])
    flag(blk, 'CONSERVATIVE_FULL_PAGE_EXCERPT')
    flag(blk, 'OCR_FAILED')
    return blk


def _from_region(ctx: PageContext, reg: dict, ocr: dict | None) -> dict:
    """Reviewer-drawn box. Its OCR ran with layout detection disabled, so it cannot be split again."""
    label = engine_json.region_label(reg)
    spec = engine_json.region_spec(label)
    kind = spec['kind'] if spec['kind'] != 'unknown' else 'paragraph'
    bid = block_id(ctx.doc_sha, ctx.page, 'region:' + reg['id'])
    blk = new_block(bid, ctx.page, kind, reg['bbox'], source='region', region_id=reg['id'], role=spec['role'],
                    engine_label=f'{label["engine"]}:{label["name"]}')
    blk['source_crop'] = ctx.crop(bid, reg['bbox'], pad=4)
    flag(blk, 'HUMAN_REGION')
    if spec['image_only'] or (kind in ('figure', 'molecular_structure') and not ocr):
        blk['display_crop'] = True
        blk['machine_hash'] = content_hash(blk['chosen'])
        if kind == 'molecular_structure':
            flag(blk, 'CHEM_STRUCTURE_IMAGE_AUTHORITATIVE')
        return blk
    texts = _region_texts(ctx, ocr) if ocr else None
    if texts is None:
        blk['machine_hash'] = content_hash(blk['chosen'])
        flag(blk, 'REGION_OCR_PENDING' if not ocr else 'REGION_OCR_FAILED')
        return blk
    blk['candidates'] = texts['candidates']
    mk, dl = texts['marker'], texts['docling']
    sim = similarity(mk['text'], dl['text']) if mk['text'] and dl['text'] else None
    blk['match'] = {'status': 'matched' if (sim or 0) >= 0.6 else ('conflict' if sim is not None else 'single_engine'),
                    'shape': 'region', 'text_similarity': sim}
    latex = ' '.join(mk['latex'])
    # a molecular drawing becomes an equation only when its LaTeX IS a chemical equation (as in _from_marker);
    # otherwise the drawing keeps image authority below
    if latex and (kind == 'math' or (kind == 'molecular_structure' and chem.is_equation(latex))):
        _as_equation(blk, latex, 'region:' + reg['id'], chemical=chem.is_equation(latex))
        return blk
    if kind == 'molecular_structure':                  # a drawing: the image is the content
        blk['display_crop'] = True
        blk['machine_hash'] = content_hash(blk['chosen'])
        flag(blk, 'CHEM_STRUCTURE_IMAGE_AUTHORITATIVE')
        return blk
    if not plain_text(mk['text']):
        blk['machine_hash'] = content_hash(blk['chosen'])
        flag(blk, 'REGION_OCR_FAILED')
        return blk
    _set_text(ctx, blk, mk['text'], 'region:' + reg['id'], dl['text'])
    # The reviewer drew this box deliberately: no figure-containment or density heuristics apply.
    run_text_checks(blk, Evidence(kind=kind, latex=mk['latex'], agreement=blk['match']['status'], similarity=sim,
                                  second_text=dl['text']))
    return blk


def _region_texts(ctx: PageContext, ocr: dict) -> dict | None:
    engines = ocr.get('engines', {})
    if any(engines.get(e, {}).get('status') != 'OK' for e in ('marker', 'docling')) and \
            engines.get('marker', {}).get('status') != 'OK':
        return None
    out, cands = {}, []
    for eng in ('marker', 'docling'):
        rec = engines.get(eng, {})
        r = _reading(ctx, eng, rec, ocr['height'])
        out[eng] = {'text': r['text'], 'latex': r['latex']}
        latex = r['latex']
        cands.append({'engine': eng, 'version': rec.get('version'), 'ref': f'region:{eng}', 'status': rec.get('status'),
                      'raw_file': rec.get('raw_json'), 'text': out[eng]['text'], 'latex': latex,
                      'bbox': None, 'confidence': None})
    return {**out, 'candidates': cands}
