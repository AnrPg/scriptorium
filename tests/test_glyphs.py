"""Symbol-font glyphs (pipeline.glyphs): letters a PDF draws with a symbol font are found in its text layer, decided
once per book and put back into the engine text exactly where they were lost."""
from scientific_ocr.pipeline import glyphs
from scientific_ocr.pipeline.glyphs import PLACEHOLDER as P, repair


def test_symbol_fonts_and_unmapped_codes_are_suspicious_plain_text_is_not():
    assert glyphs.suspicious('MathematicalPi-One', '\x01') and glyphs.suspicious('YorkChemistryPi2', 'n')
    assert glyphs.suspicious('MathTechnicalP12', 'a') and glyphs.suspicious('Century-Light', '\x02')
    assert not glyphs.suspicious('Century-Light', 'a') and not glyphs.suspicious('Optima', 'P')   # «Pi» only as a word
    assert not glyphs.suspicious('MathematicalPi-One', ' ') and not glyphs.suspicious('Symbol', 'α')


def test_repair_puts_each_glyph_between_its_neighbours_whatever_the_engine_wrote_there():
    lay = f'are linked by ({P}1{P}4) bonds, in contrast to the ({P}1{P}4) bonds of amylose'
    eng = 'are linked by (*-*1n4) bonds, in contrast to the (1n4) bonds of amylose'
    assert repair(eng, lay, ['β', '→', 'α', '→']) == ('are linked by (β1→4) bonds, in contrast to the (α1→4) bonds of amylose', 0)
    assert repair('is in the  configuration, by -amylases', f'is in the {P} configuration, by {P}-amylases', ['β', 'α'])[0] \
        == 'is in the β configuration, by α-amylases'
    assert repair('subunits (2*-* ) has', f'subunits ({P}2{P}{P}{P}) has', list('αβγδ'))[0] == 'subunits (α2βγδ) has'


def test_an_undecided_glyph_is_left_alone_and_an_unplaceable_one_is_counted():
    text, missed = repair('Amounts of  Helix and *-*Conformation', f'Amounts of {P} Helix and {P} Conformation', ['α', None])
    assert text == 'Amounts of α Helix and *-*Conformation' and missed == 0
    assert repair('completely different words', f'xx {P} yy zz', ['α'])[1] == 1


def test_glyph_map_events_fold_per_glyph_and_are_page_local():
    from scientific_ocr.core.decisions import event_pages
    assert event_pages({'type': 'glyph_map', 'key': 'F|0001', 'char': 'α', 'pages': [4, 9]}, {}, {}, {}) == {4, 9}


def _votes(tmp_path, key, recs):
    import json
    d = tmp_path / 'cache' / 'glyphs' / 'votes' / glyphs._h(key, glyphs.VOTE_VERSION)
    d.mkdir(parents=True)
    for i, r in enumerate(recs):
        (d / f'p{i:04d}.json').write_text(json.dumps(r))


def test_two_independent_readings_of_the_pixels_settle_a_glyph(tmp_path):
    """Shape and OCR agree (α), or the shape alone is sure on every page (→, which OCR cannot read); one OCR
    disagreeing with an unsure shape is only a proposal."""
    _votes(tmp_path, 'A', [{'read': 'α', 'shape': [['α', 0.55]]}, {'read': 'α', 'shape': [['α', 0.6]]},
                           {'read': 'a', 'shape': [['α', 0.5]]}])
    _votes(tmp_path, 'B', [{'read': '—', 'shape': [['→', 0.96]]}] * 3)
    _votes(tmp_path, 'C', [{'read': 'ο', 'shape': [['ρ', 0.4]]}, {'read': 'ο', 'shape': [['n', 0.42]]}, {'read': 'ο', 'shape': [['Π', 0.47]]}])
    a, b, c = (glyphs.proposal(tmp_path, k, '\x01') for k in 'ABC')
    assert (a['char'], a['auto']) == ('α', True) and (b['char'], b['auto']) == ('→', True) and not c['auto']
    assert glyphs.automatic(a, '\x01') == 'α' and glyphs.automatic(c, '\x01') is None
    assert glyphs._normal('ὃ,') == 'ο' and glyphs._normal('[94') is None and glyphs._normal('β') == 'β'


def test_standard_glyph_names_decide_by_themselves_a_lying_ascii_name_does_not():
    assert glyphs.standard_char('alpha') == 'α' and glyphs.standard_char('Delta') == 'Δ'
    assert glyphs.standard_char('uni03B2') == 'β' and glyphs.standard_char('arrowright') == '→'
    assert glyphs.standard_char('n') is None and glyphs.standard_char('H9251') is None


def test_a_scan_gets_back_the_greek_letters_the_second_reading_proves():
    """No text layer: Marker dropped α and Δ; the other engine read the same words with them."""
    r = glyphs.restore_from_second_reading
    assert r('the -helix and the G of reaction', 'the α-helix and the ΔG of reaction') == ('the α-helix and the ΔG of reaction', 2)
    assert r('Amounts of Helix and *-*Conformation', 'Amounts of α Helix and β Conformation')[0] == 'Amounts of α Helix and β Conformation'
    assert r('a value of a and b', 'a value of α and b')[1] == 0           # a different letter, not a lost one


def test_shape_comparison_names_a_clean_glyph():
    import pytest
    from scientific_ocr.adapters import glyph_shapes as gs
    if not gs.available():
        pytest.skip('no reference fonts on this machine')
    from PIL import Image, ImageDraw, ImageFont
    import tempfile, pathlib
    font = ImageFont.truetype(str(next(f for f in gs._fonts() if 'Times' in f.name or 'STIXGeneral' in f.name)), 60)
    for ch in ('→', '×', 'Δ', '+'):
        img = Image.new('L', (100, 100), 255)
        ImageDraw.Draw(img).text((10, 5), ch, fill=0, font=font)
        f = pathlib.Path(tempfile.mkdtemp()) / 'g.png'
        img.save(f)
        assert gs.classify(f)[0][0] == ch


def test_a_symbol_glyph_is_never_automatically_a_plain_letter_or_digit(tmp_path):
    """θ looks like «0» to both readings: still the reviewer's (a symbol font draws what text fonts cannot)."""
    _votes(tmp_path, 'T', [{'read': '0', 'shape': [['0', 0.9], ['θ', 0.7]]}] * 4)
    _votes(tmp_path, 'M', [{'read': '—', 'shape': [['−', 0.97], ['=', 0.5]]}] * 3)      # the dashes are one class
    t, m = glyphs.proposal(tmp_path, 'T', '\x01'), glyphs.proposal(tmp_path, 'M', '\x02')
    assert not t['auto'] and (m['char'], m['auto']) == ('−', True)


def test_a_lone_ocr_never_names_a_glyph_the_shape_sees_as_a_symbol(tmp_path):
    """A chemistry font's triple bond read «σ» by OCR on every page: the shape sees a dash-like symbol → reviewer."""
    _votes(tmp_path, 'Q', [{'read': 'σ', 'shape': [['−', 0.4], ['=', 0.3]]}] * 5)
    _votes(tmp_path, 'S', [{'read': 'σ', 'shape': [['α', 0.5], ['σ', 0.45]]}] * 5)
    assert not glyphs.proposal(tmp_path, 'Q', 'q')['auto'] and glyphs.proposal(tmp_path, 'S', '\x05')['auto']


def test_a_glyph_is_placed_through_the_engines_markup_and_among_other_glyphs():
    """The text layer has no markup: «￼G1» is found in «-*G*<sup>1</sup>» (ΔG₁, Lehninger p. 34); a dense run of
    symbols («￼G ￼ ￼H ￼ T ￼S») is placed by aligning the whole text; a phrase repeated in the paragraph takes the
    occurrence at the glyph's own relative place."""
    assert repair('the sum of -*G*<sup>1</sup> and -*G*<sup>2</sup> is negative',
                  f'the sum of {P}G1 and {P}G2 is negative', ['Δ', 'Δ'])[0] == \
        'the sum of Δ*G*<sup>1</sup> and Δ*G*<sup>2</sup> is negative'
    text, missed = repair('related by the equation G  H  T S.', f'related by the equation {P}G {P} {P}H {P} T{P}S.',
                          ['Δ', '=', 'Δ', '−', 'Δ'])
    assert missed == 0 and 'ΔG = ΔH − TΔS' in text.replace('  ', ' ')
    text, missed = repair('When Keq 1, -G is large; when Keq 1, -G is small',
                          f'When Keq {P} 1, {P}G is large; when Keq {P} 1, {P}G is small', [None, 'Δ', None, 'Δ'])
    assert missed == 0 and text.count('ΔG') == 2
