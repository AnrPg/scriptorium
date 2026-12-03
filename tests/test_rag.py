

def test_rag_writes_a_word_with_scripts_plainly_and_keeps_powers():
    from scientific_ocr.pipeline.rag import clean
    t = clean('Fe$^{2+}$ and $\\mathrm{H_{3}PO_{4}}$, $K_d$ (M), M$_{r}$ 64,500, (human)$^{†}$; 10$^{-3}$ M, x$^{2}$, $e^{-x}$')[0]
    assert t == 'Fe2+ and H3PO4, Kd (M), Mr 64,500, (human)†; 10$^{-3}$ M, x$^{2}$, $e^{-x}$'
    assert clean('Fe<sup>2+</sup> ion')[0] == 'Fe2+ ion'


def test_rag_leaves_no_styling_marks():
    from scientific_ocr.pipeline.rag import clean
    t = clean('denoted *M*r and (*M* and *n*2), an helix*.* Prac**tice **Problems** *All reagents are proteases')[0]
    assert t == 'denoted Mr and (M and n2), an helix. Practice Problems *All reagents are proteases'


def test_rag_writes_greek_letters_as_letters():
    """ΔG is ΔG — never «G» (lost) or «\\Delta G» — and a real formula keeps its LaTeX with the letters themselves."""
    from scientific_ocr.pipeline.rag import clean
    assert clean('the free energy $\\Delta G$ and $\\Delta G^{\\circ\\prime}$ of the $\\alpha$ helix')[0] \
        == 'the free energy ΔG and ΔG°′ of the α helix'
    assert clean('so $\\Delta H = 5$ kJ and $x^{2}$')[0] == 'so $ΔH = 5$ kJ and $x^{2}$'


def test_rag_leaves_no_marks_of_inword_italics_and_writes_labels_beside_their_letter():
    """«Δ*G*$^{1}$», «p*K*a», «cytochrome b$^{6}$», «10−$^{14}$»: no '*' or '$' left where nothing is a formula."""
    from scientific_ocr.pipeline.rag import clean
    assert clean('the sum of Δ*G*$^{1}$ and Δ*G*$^{2}$, the p*K*a of, cytochrome b$^{6}$, V$^{0}$, P$^{50}$')[0] == \
        'the sum of ΔG1 and ΔG2, the pKa of, cytochrome b6, V0, P50'
    assert clean('Kw = 10−$^{14}$ M, x$^{2}$, s$^{-1}$, $e^{-x}$, Protein* Bovine')[0] == \
        'Kw = $10^{-14}$ M, x$^{2}$, s$^{-1}$, $e^{-x}$, Protein* Bovine'
