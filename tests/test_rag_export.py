"""RAG export settings (book.json rag_export): chunk size in words or tokens, packaging as files."""
import io
import json
import zipfile

import pytest
from test_rag_profile import RAG, _b, _canon

from scientific_ocr.core import profiles
from scientific_ocr.pipeline import rag


def _chars(t: str) -> int:                     # a stand-in tokenizer: one token per non-space character
    return len(t.replace(' ', '').replace('\n', ''))


def _blocks():
    long_caption = 'ΕΙΚΟΝΑ 1-1: ' + ' '.join(['Μια πρόταση της λεζάντας.'] * 40)
    return [_b(1, 'heading', 'Κεφάλαιο Ένα', heading_level=1), _b(2, 'heading', 'Ενότητα', heading_level=2),
            _b(3, 'paragraph', ' '.join(['Πρώτη πρόταση εδώ.'] * 60)),
            _b(4, 'table', None), _b(5, 'caption', long_caption, caption_label='ΕΙΚΟΝΑ 1-1'),
            _b(6, 'heading', 'Κεφάλαιο Δύο', heading_level=1), _b(7, 'paragraph', 'Μια σύντομη παράγραφος.')]


def test_token_sizing_counts_the_heading_path_and_cuts_long_captions_at_sentences():
    bl = _blocks()
    bl[3]['kind'] = 'figure'
    bl[3]['relations']['captions'] = ['p1_5']
    bl[4]['relations']['caption_for'] = 'p1_4'
    sz = rag.sizing(RAG, {'unit': 'tokens', 'target': 150, 'max': 200, 'min': 20}, _chars, 'chars')
    ch = rag.chunks(_canon(bl), RAG, 'Β', size=sz)
    assert all(_chars(c['text']) <= 200 for c in ch)                      # heading path included
    assert all(c['tokens'] == _chars(c['text']) for c in ch)
    assert all(not c['text'].endswith('Μια πρόταση της') for c in ch)      # never inside a sentence
    assert sum('ΕΙΚΟΝΑ 1-1' in c['text'] for c in ch) == 1 and len(ch) > 3
    assert {tuple(c['breadcrumb'][:1]) for c in ch} == {('Κεφάλαιο Ένα',), ('Κεφάλαιο Δύο',)}


def test_a_sentence_longer_than_the_maximum_is_cut_at_clauses_then_words():
    s = ', '.join(['μέρος της πρότασης'] * 30) + '.'
    parts = rag._split_long(s, 40, size=_chars)
    assert len(parts) > 1 and all(_chars(p) <= 40 for p in parts) and ' '.join(parts).replace(' ', '') == s.replace(' ', '')


def test_estimate_is_used_and_stated_without_a_tokenizer():
    sz = rag.sizing(RAG, {'unit': 'tokens'})
    assert sz['counter'] == 'estimate' and sz['size']('αβγ abc') >= 3
    assert rag.sizing(RAG, None)['unit'] == 'words'


def test_files_one_per_chunk_or_per_section_with_markdown_headings():
    ch = rag.chunks(_canon(_blocks()), RAG, 'Β', size=rag.sizing(RAG, {'unit': 'words', 'target': 40, 'max': 60, 'min': 5}))
    per_chunk = rag.files(ch, 'chunk', front_matter=True)
    assert len(per_chunk) == len(ch) and per_chunk[0]['name'].startswith('0001-')
    assert per_chunk[0]['text'].startswith('---\nid: ') and 'Κεφάλαιο Ένα › Ενότητα' in per_chunk[0]['text']
    per_section = rag.files(ch, 'section', level=1)
    assert [f['breadcrumb'] for f in per_section] == [['Κεφάλαιο Ένα'], ['Κεφάλαιο Δύο']]
    first = per_section[0]['text']
    assert first.startswith('# Κεφάλαιο Ένα\n\n## Ενότητα\n\n') and first.count('## Ενότητα') == 1
    assert sorted(i for f in per_section for i in f['ids']) == sorted(c['id'] for c in ch)


def test_a_region_read_as_an_html_table_is_never_raw_html():
    fig = _b(1, 'figure', '<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>')
    md = rag.markdown(_canon([_b(0, 'heading', 'Τ', heading_level=1), fig]), RAG)
    assert '<t' not in md
    assert '<t' not in rag.clean('Κείμενο <table><tr><td>x</td></tr></table> τέλος')[0]


def test_settings_are_validated_and_exported_as_files(tmp_path):
    assert profiles.rag_export_errors({'unit': 'tokens', 'target': 400, 'max': 512}) == []
    assert profiles.rag_export_errors({'unit': 'pages'}) and profiles.rag_export_errors({'max': 10, 'target': 20})
    assert profiles.rag_export_errors({'files': 'book'}) and profiles.rag_export_errors({'tokenizer': 3})
    from conftest import build, make_run
    from scientific_ocr.adapters.storage import Library
    from scientific_ocr.application import exports
    out = make_run(tmp_path)
    Library(tmp_path).adopt(out)
    build(out)
    b = Library(tmp_path).get('run')
    with pytest.raises(ValueError):
        b.update_settings(rag_export={'unit': 'lines'})
    b.update_settings(rag_export={'unit': 'words', 'target': 30, 'max': 50, 'min': 5, 'files': 'chunk', 'front_matter': True})
    c = json.loads((out / 'canonical.json').read_text())
    data, ctype, ext = exports.export(out, c, 'rag_files')
    z = zipfile.ZipFile(io.BytesIO(data))
    man = json.loads(z.read('manifest.json'))
    assert ext == '.rag-files.zip' and man['packaging']['files'] == 'chunk' and man['chunking']['max'] == 50
    assert len(man['files']) == len([n for n in z.namelist() if n.endswith('.md')]) >= 1
    b.update_settings(rag_export={'unit': 'tokens', 'tokenizer': str(tmp_path / 'missing.json')})
    with pytest.raises(exports.ExportError):
        exports.export(out, c, 'rag_chunks')
