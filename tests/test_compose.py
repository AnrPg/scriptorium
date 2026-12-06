"""Composing books (application.compose): pages inserted into a book, books merged — decisions, OCR and crops kept."""
import json
import shutil
from pathlib import Path

import pymupdf
import pytest
from conftest import build, load, make_run

from scientific_ocr.adapters import extraction
from scientific_ocr.adapters import pdf as pdfio
from scientific_ocr.adapters.event_store import fold
from scientific_ocr.adapters.storage import Library
from scientific_ocr.application import compose
from scientific_ocr.application.services import App, ServiceError
from scientific_ocr.core import model
from scientific_ocr.pipeline import structure, triage


class Jobs:
    def __init__(self):
        self.submitted = []

    def submit(self, book_id, kind, args, label, lane='heavy', then=None):
        self.submitted.append({'book': book_id, 'kind': kind, 'args': args, 'label': label, 'then': then})
        return {'id': 'j', 'book': book_id, 'kind': kind}

    def busy(self, book_id):
        return None

    def list(self, book_id=None):
        return []


def _book(lib_root: Path, name: str, tag: str | None = None) -> Path:
    """The synthetic one-page book as library/<name>; `tag` changes the PDF's bytes (another source)."""
    out = make_run(lib_root / f'.mk-{name}')
    if tag:
        pdf = out / 'source' / 'original.pdf'
        doc = pymupdf.open(pdf)
        doc.set_metadata({'title': tag})
        data = doc.tobytes()
        doc.close()
        pdf.write_bytes(data)
        src = json.loads((out / 'source' / 'source.json').read_text())
        src['sha256'] = pdfio.sha256_file(pdf)
        (out / 'source' / 'source.json').write_text(json.dumps(src))
    dest = lib_root / name
    shutil.move(str(out), dest)
    shutil.rmtree(lib_root / f'.mk-{name}')
    Library(lib_root).adopt(dest)
    s = json.loads((dest / 'book.json').read_text())
    s['source']['sha256'] = json.loads((dest / 'source' / 'source.json').read_text())['sha256']
    (dest / 'book.json').write_text(json.dumps(s))
    assert build(dest) == 0
    return dest


def _images(d: Path, n: int) -> list[Path]:
    from PIL import Image
    out = []
    for i in range(n):
        p = d / f'new{i + 1}.png'
        Image.new('RGB', (1240, 1754), 'white').save(p, dpi=(150, 150))
        out.append(p)
    return out


def _by_text(c, text):
    return next(b for b in c['blocks'] if text in (b['chosen'].get('text') or ''))


# ---------------------------------------------------------------- identity (core.model)
def test_a_moved_page_keeps_its_ids_hash_and_every_hashed_key():
    sha_old, sha_new = 'a' * 64, 'b' * 64
    before = model.block_id(sha_old, 57, 'marker:/page/56/Text/3[1,2,3,4]')
    key_before = structure.key('group', [before])
    ident = model.PageIdentity(sha_new, {'58': [sha_old, 57]})
    with model.identity_scope(ident):
        after = model.block_id(sha_new, 58, 'marker:/page/56/Text/3[1,2,3,4]')
        assert after == 'p58_' + before.split('_')[1]             # only the position prefix changed
        assert model.ref(after) == before and model.ref_page(58) == 57
        assert structure.key('group', [after]) == key_before       # a dismissal recorded before the move still matches
        assert model.block_id(sha_new, 3, 'x') == model.block_id(sha_new, 3, 'x')
    assert model.ref(after) == after                               # outside a build of that book: unchanged


def test_class_acceptance_can_hold_for_a_page_range_only():
    blk = lambda page: {'id': f'p{page}_00000000', 'page': page, 'review': 'recommended', 'reasons': ['CROSS_READ'],
                        'decisions': []}
    from scientific_ocr.core.reasons import REASONS
    reason = next(r for r, v in REASONS.items() if v.review == 'recommended' and not triage.critical(r))
    blocks = [blk(1), blk(5)]
    for b in blocks:
        b['reasons'] = [reason]
    triage.apply(blocks, [], [{'reason': reason, 'seq': 1, 'pages': [1, 3], 'sample': []}])
    assert [b['review'] for b in blocks] == ['accepted', 'recommended']


# ---------------------------------------------------------------- translation (pure)
def test_events_are_translated_offset_and_kept_individual():
    pm = compose.PageMap({1: 3, 2: 4})
    evs = [
        {'seq': 1, 'type': 'output_profile', 'profile': 'reading'},
        {'seq': 2, 'type': 'decision', 'block_id': 'p1_0123abcd', 'action': 'replace_text', 'value': 'p1_0123abcd stays',
         'scope': 'reading', 'group': 'g2'},
        {'seq': 3, 'type': 'rule_add', 'rule': {'id': 'r1', 'find': 'a', 'replace': 'b'}, 'pages': [1], 'scope': 'reading',
         'group': 'g2'},
        {'seq': 4, 'type': 'region_add', 'region': {'id': 'g1', 'page': 2, 'bbox': [0, 0, 1, 1]}, 'scope': 'reading'},
        {'seq': 5, 'type': 'class_accept', 'reason': 'X', 'n': 1, 'sample': [{'block_id': 'p2_00000000', 'ok': True}], 'scope': 'reading'},
        {'seq': 6, 'type': 'undo', 'targets': [4]},
        {'seq': 7, 'type': 'excursus_set', 'excursus': {'id': 'X1', 'first': 'p1_0123abcd', 'last': 'p2_00000000'}, 'scope': 'reading'},
    ]
    out = compose.translate_events(evs, pm, 10, own_range=[3, 4], profile='reading')
    by = {e['type']: e for e in out}
    assert 'output_profile' not in by                              # the second book's switches are dropped
    d = by['decision']
    assert (d['seq'], d['block_id'], d['value'], d['group']) == (12, 'p3_0123abcd', 'p1_0123abcd stays', 'g12')
    assert by['rule_add']['rule']['pages'] == [3, 4] and by['rule_add']['pages'] == [3]
    assert by['region_add']['region']['page'] == 4 and by['undo']['targets'] == [14]
    assert by['class_accept']['pages'] == [3, 4] and by['class_accept']['sample'][0]['block_id'] == 'p4_00000000'
    assert (by['excursus_set']['excursus']['first'], by['excursus_set']['excursus']['last']) == ('p3_0123abcd', 'p4_00000000')


# ---------------------------------------------------------------- insert pages
def test_inserted_pages_renumber_the_book_and_keep_every_decision_ocr_and_crop(tmp_path):
    root = tmp_path / 'lib'
    root.mkdir()
    out = _book(root, 'bk')
    lib, jobs = Library(root), Jobs()
    a = App(lib, jobs)
    c0, _ = load(out)
    para = _by_text(c0, 'Alpha paragraph')
    a.decide('bk', para['id'], 'replace_text', value='Corrected alpha')
    cap = next(b for b in c0['blocks'] if b['kind'] == 'caption')
    a.hide_block('bk', cap['id'])
    assert build(out) == 0
    before = {b['id']: b for b in load(out)[0]['blocks']}

    staged = []
    for p in _images(tmp_path, 2):
        dst = lib.staging() / p.name
        shutil.copy2(p, dst)
        staged.append(dst)
    r = a.insert_pages('bk', staged, ['new1.png', 'new2.png'], after=0)
    assert r['pages'] == [1, 2]
    job = jobs.submitted[-1]
    assert job['kind'] == 'compose' and job['then']['kind'] == 'reproject'
    assert job['then']['then']['args'][-2:] == ['--pages', '1-2']        # then the new pages are processed
    spec = Path(job['args'][job['args'].index('--spec') + 1])
    assert compose.run_spec(spec) == 0

    b = lib.get('bk')
    assert b.page_count() == 3 and len(list((root / '.trash').iterdir())) == 1
    src = json.loads((out / 'source' / 'source.json').read_text())
    assert src['pages_processed'] == [3] and src['page_origin']['3'][1] == 1
    # raw OCR found under the new PDF's cache key: processing page 3 again runs nothing
    rec = json.loads((out / 'raw' / 'extraction_index.json').read_text())['marker']['3']
    assert rec['raw_page'] == 1 and (out / rec['raw_json']).exists()
    assert extraction.cached_page('marker', out / 'source' / 'original.pdf', src['sha256'], 3, out / 'raw', 'test') is not None
    crops = sorted(p.name for p in (out / 'assets' / 'p0003').glob('*.png'))
    assert crops and all(n.startswith('p3_') for n in crops)
    mtimes = {p: p.stat().st_mtime_ns for p in (out / 'assets' / 'p0003').glob('*.png')}

    assert build(out) == 0
    c1, md = load(out)
    after = {x['id']: x for x in c1['blocks']}
    assert {k.replace('p1_', 'p3_', 1) for k in before} == set(after)     # same segments, renumbered
    assert after[para['id'].replace('p1_', 'p3_')]['chosen']['text'] == 'Corrected alpha'
    assert 'Corrected alpha' in md
    assert not (c1.get('human') or {}).get('stale')
    assert c1['human']['hidden'] == [cap['id'].replace('p1_', 'p3_')]       # still hidden
    assert all(p.stat().st_mtime_ns == m for p, m in mtimes.items())       # crops reused, not re-rendered
    assert a.book('bk')['pages'][0]['state'] == 'not_processed'


# ---------------------------------------------------------------- merge books
def test_merged_books_keep_each_books_decisions_and_undo_order(tmp_path):
    root = tmp_path / 'lib'
    root.mkdir()
    oa, ob = _book(root, 'aa', 'A'), _book(root, 'bb', 'B')
    lib, jobs = Library(root), Jobs()
    a = App(lib, jobs)
    pa = _by_text(load(oa)[0], 'Alpha paragraph')
    pb = _by_text(load(ob)[0], 'Alpha paragraph')
    a.decide('aa', pa['id'], 'replace_text', value='Text of book A')
    a.decide('bb', pb['id'], 'replace_text', value='Text of book B')
    a.decide('bb', pb['id'], 'replace_text', value='Text of book B, again')

    r = a.merge_books(['bb', 'aa'], 'Both')                     # B goes first
    job = jobs.submitted[-1]
    assert r['book'] == 'both' and job['kind'] == 'compose' and job['then']['book'] == 'both'
    assert compose.run_spec(Path(job['args'][-1])) == 0
    out = root / 'both'
    assert not (root / 'aa').exists() and not (root / 'bb').exists()          # both in the trash
    assert build(out) == 0
    c, _ = load(out)
    ids = {x['id']: x for x in c['blocks']}
    assert ids[pb['id']]['chosen']['text'] == 'Text of book B, again'           # B's page 1 stays page 1
    assert ids[pa['id'].replace('p1_', 'p2_')]['chosen']['text'] == 'Text of book A'
    st = fold(lib.get('both').events.load())
    last = max(e['seq'] for e in st['history'])
    assert st['undo_targets'] == [last]                    # the merged log's last action: A's (appended after B's)
    a.undo('both')
    assert build(out) == 0
    assert {x['id']: x for x in load(out)[0]['blocks']}[pa['id'].replace('p1_', 'p2_')]['chosen']['text'] != 'Text of book A'


def test_merge_refuses_the_same_source_and_different_profiles(tmp_path):
    root = tmp_path / 'lib'
    root.mkdir()
    _book(root, 'aa', 'A')
    _book(root, 'bb', 'B')
    a = App(Library(root), Jobs())
    with pytest.raises(ServiceError):
        a.merge_books(['aa'], 'x')
    a.lib.get('bb').events.append({'type': 'output_profile', 'profile': 'rag', 'carry': 'copy'})
    with pytest.raises(ServiceError, match='profile'):
        a.merge_books(['aa', 'bb'], 'x')


def test_cross_reading_index_keeps_the_engines_page_in_the_region_pdf():
    pm = compose.PageMap({1: 613})
    idx = {'p1_0123abcd': {'id': 'p1_0123abcd', 'page': 1, 'bbox': [0, 0, 1, 1],
                           'engines': {'marker': {'page': 1, 'raw_json': 'raw/regions/marker-x/out.json'}}}}
    out = compose.translate_crossread(idx, pm)
    t = out['p613_0123abcd']
    assert t['id'] == 'p613_0123abcd' and t['page'] == 613 and t['engines']['marker']['page'] == 1
