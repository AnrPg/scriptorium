import { structureReviewPanel } from '../book/quality.js';
import { renderBook } from '../book/book.js';
import { B, actor, api } from '../core/api.js';
import { doRedo, doUndo, listed, refresh, removeJobButton, showLog } from '../core/chrome.js';
import { $, clear, h, isActiveJob } from '../core/dom.js';
import { S, go, sym } from '../core/state.js';
import { EV_EL, SRC_EL, infoTip } from '../core/strings.js';
import { entitiesCard, entityReviewPanel } from '../book/entities.js';
import { extentReviewPanel, headingReviewCard, outlineCard } from '../book/hierarchy.js';
import { docStructureCard } from '../inspector/suggestions.js';
import { excursusCard } from '../inspector/excursus.js';
import { act, modal, toast } from '../ui/feedback.js';
import { profileSettingsCard } from '../book/profile.js';

export function tabStructure(body) {
  const rules = h('div', { class: 'card', style: { padding: '14px 16px', marginBottom: '16px' } });
  docStructureCard(rules);
  const llm = h('div', { class: 'card', style: { padding: '14px 16px', marginBottom: '16px' } }, h('div', { class: 'small mut' }, 'Φόρτωση προτάσεων…'));
  const ents = h('div', { class: 'card', style: { padding: '14px 16px', marginBottom: '16px' } }, h('div', { class: 'small mut' }, 'Φόρτωση οντοτήτων…'));
  const entLlm = h('div', { class: 'card', style: { padding: '14px 16px', marginBottom: '16px' } }, h('div', { class: 'small mut' }, 'Φόρτωση προτάσεων…'));
  body.append(excursusCard(), rules, llm, ents, entLlm);
  entitiesCard(ents).catch(e => clear(ents).append(h('div', { class: 'badge-bad' }, e.message)));
  entityReviewPanel(entLlm).catch(e => clear(entLlm).append(h('div', { class: 'badge-bad' }, e.message)));
  structureReviewPanel(llm).catch(e => clear(llm).append(h('div', { class: 'badge-bad' }, e.message)));
  const hints = h('div', { class: 'card', style: { padding: '14px 16px', marginBottom: '16px' } }, h('div', { class: 'small mut' }, 'Φόρτωση…'));
  const tree = h('div', { class: 'card', style: { padding: '14px 16px', marginBottom: '16px' } }, h('div', { class: 'small mut' }, 'Φόρτωση ιεραρχίας…'));
  const ext = h('div', { class: 'card', style: { padding: '14px 16px', marginBottom: '16px' } }, h('div', { class: 'small mut' }, 'Φόρτωση…'));
  body.append(ext, hints, tree);
  extentReviewPanel(ext).catch(e => clear(ext).append(h('div', { class: 'badge-bad' }, e.message)));
  headingReviewCard(hints).catch(e => clear(hints).append(h('div', { class: 'badge-bad' }, e.message)));
  outlineCard(tree).catch(e => clear(tree).append(h('div', { class: 'badge-bad' }, e.message)));
}

export function tabRules(body) {
  const b = S.book;
  body.append(h('p', { class: 'small mut' }, 'Κανόνες βιβλίου: διορθώνουν ένα σύμβολο που το OCR αλλάζει συστηματικά (π.χ. το βιβλίο τυπώνει λατινικά G αλλά το OCR βγάζει Γ). Εφαρμόζονται μόνο σε απομονωμένα σύμβολα, ποτέ σε ανθρώπινες διορθώσεις. Ισχύουν αμέσως στις σελίδες όπου ταιριάζουν και φαίνονται παντού: στο τμήμα, στις αναγνώσεις των μηχανών (και στο πρόχειρο από αυτές) και στην έξοδο.'));
  const card = h('div', { class: 'card', style: { marginBottom: '16px' } });
  if (!b.rules.length) card.append(h('div', { class: 'list-item', style: { cursor: 'default' } }, h('span', { class: 'mut' }, 'Κανένας κανόνας ακόμα.')));
  for (const r of b.rules) card.append(h('div', { class: 'list-item', style: { cursor: 'default' } },
    h('div', { class: 'grow' }, h('div', {}, r.regex ? h('span', { class: 'chip', title: 'Κανονική έκφραση' }, 'regex') : null, ' ', r.regex ? h('code', {}, r.find) : sym(r.find), '  →  ', r.regex ? h('code', {}, r.replace) : sym(r.replace), r.note ? h('span', { class: 'mut small' }, '  · ' + r.note) : null),
      h('div', { class: 'small mut' }, r.pages ? `σελ. ${r.pages[0]}–${r.pages[1]}` : 'σε όλο το βιβλίο', r.context ? ` · μόνο σε προτάσεις που ταιριάζουν: ${r.context}` : '', r.exclude.length ? ` · ${r.exclude.length} εξαιρέσεις` : '')),
    h('button', { class: 'ghost', onclick: () => ruleEditor(r) }, 'Επεξεργασία'),
    h('button', { class: 'ghost danger', onclick: async () => { await act(() => api(`${B(b.id)}/rules/${r.id}/remove`, { body: {} }), 'Ο κανόνας αφαιρέθηκε'); await refresh(); } }, 'Αφαίρεση')));
  body.append(card, h('button', { class: 'primary', onclick: () => ruleEditor() }, 'Νέος κανόνας'));
  body.append(glyphCard());
}

// Symbol-font glyphs (pipeline.glyphs): letters the PDF draws with a symbol font whose codes are not what is printed
// (a Greek α in English text read as «*-*» or lost). ONE decision per glyph for the whole book.
const GREEK = 'αβγδεζηθικλμνξοπρστυφχψω ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ → ← ↔ ⇌ ± × · ° ′ ″ ∆ ∑ ≤ ≥ ≠ ≈ ∞ ∫ √'.split(' ').join('').split('');
function glyphCard() {
  const b = S.book, rows = b.glyphs || [];
  const card = h('div', { class: 'card', style: { marginTop: '20px', padding: '14px 16px' } });
  const open = rows.filter(r => r.char == null && r.automatic == null);
  card.append(h('h2', {}, 'Σύμβολα γραμματοσειράς', rows.length ? ` (${rows.length}${open.length ? ` · ${open.length} θέλουν απόφαση` : ' · όλα αυτόματα'})` : ''));
  const note = (...t) => card.append(h('p', { class: 'small mut' }, ...t));
  if (b.glyphs == null) {                                   // built before symbol detection existed
    note(h('b', {}, 'Το βιβλίο δεν έχει ελεγχθεί ακόμη για χαμένα σύμβολα. '), 'Πάτα «Ενημέρωση βιβλίου»: ο έλεγχος και οι διορθώσεις γίνονται αυτόματα. Δεν χρειάζεται κανόνας για κανένα γράμμα.');
    return card;
  }
  if (!rows.length) {
    note(h('b', {}, 'Τίποτα να κάνεις εδώ. '), 'Αυτό το PDF δεν έχει κρυφό κείμενο σε γραμματοσειρές συμβόλων (π.χ. είναι σάρωση ή φωτογραφίες). ',
      'Σε τέτοια βιβλία ένα ελληνικό γράμμα που χάνει ο Marker («-helix», «G» αντί «ΔG») επανέρχεται αυτόματα όταν η δεύτερη μηχανή διάβασε την ίδια λέξη μαζί του· ',
      'όπου μείνει ίχνος απώλειας («*-*») το τμήμα ζητά έλεγχο.');
    return card;
  }
  note('Ελληνικά γράμματα, βέλη, μείον, μοίρες κ.λπ. που το PDF σχεδιάζει με γραμματοσειρά συμβόλων: η μηχανή τα έχανε («*-*», «n» ή τίποτα, όποιο κι αν είναι το ίχνος). ',
    h('b', {}, 'Διορθώνονται αυτόματα παντού'), ' όταν το σχήμα του συμβόλου και το OCR του συμφωνούν (σημάδι «αυτόματα»). ',
    open.length ? [h('b', {}, `Χρειάζεσαι ενέργεια μόνο για ${open.length}`), ' («θέλει απόφαση»): γράψε ή διάλεξε τον χαρακτήρα μία φορά και διορθώνεται σε όλο το βιβλίο. Δεν χρειάζονται κανόνες.']
      : h('b', {}, 'Δεν χρειάζεται καμία ενέργεια.'));
  for (const r of rows) {
    const inp = h('input', { type: 'text', value: r.char ?? '', placeholder: r.proposal?.char || '?', style: { width: '4.5em', fontSize: '18px', textAlign: 'center' } });
    const pick = h('select', { class: 'small', onchange: (e) => { inp.value = e.target.value; e.target.value = ''; } },
      h('option', { value: '' }, 'επιλογή…'), GREEK.map(c => h('option', { value: c }, c)));
    const state = r.char != null ? h('span', { class: 'chip good' }, `= ${r.char}`)
      : r.automatic != null ? h('span', { class: 'chip good', title: 'Από τα στοιχεία μόνα τους (τυποποιημένο όνομα γλύφου ή ομόφωνο OCR του ίδιου του συμβόλου): διορθώνεται αυτόματα. «Ορισμός» το αλλάζει.' }, `= ${r.automatic} (αυτόματα)`)
      : r.proposal?.identity ? h('span', { class: 'chip', title: 'Το OCR του συμβόλου διαβάζει τον ίδιο χαρακτήρα με το κείμενο του PDF: θεωρείται σωστό.' }, 'σωστό όπως είναι (OCR)')
      : h('span', { class: 'chip bad' }, 'θέλει απόφαση');
    card.append(h('div', { class: 'list-item', style: { cursor: 'default', alignItems: 'center', gap: '10px', flexWrap: 'wrap' } },
      h('span', { class: 'row', style: { gap: '4px' } }, (r.examples || []).slice(0, 4).map(x => x.crop
        ? h('a', { href: `#/b/${encodeURIComponent(b.id)}/p/${x.page}/${x.block}`, title: `σ. ${x.page}` },
            h('img', { src: `/api/books/${b.id}/${x.crop}`, style: { height: '34px', border: '1px solid var(--line)', borderRadius: '4px', background: '#fff' } }))
        : null)),
      h('span', { class: 'grow small' }, h('b', {}, r.font), ` · ${r.name ? `γλύφος «${r.name}»` : `κωδικός «${r.code}»`} · ${r.count} φορές σε ${r.pages.length} σελ.`,
        r.proposal?.char ? h('span', { class: 'mut' }, ` · πρόταση OCR: «${r.proposal.char}» (${r.proposal.n}/${r.proposal.of})`) : h('span', { class: 'mut' }, ' · χωρίς πρόταση OCR')),
      state, inp, pick,
      h('button', { class: 'small primary', onclick: () => inp.value.trim() ? setGlyphs([{ key: r.key, char: inp.value.trim() }]) : toast('Γράψε τον χαρακτήρα') }, 'Ορισμός'),
      r.char != null ? h('button', { class: 'small ghost', onclick: () => setGlyphs([{ key: r.key, char: null }]) }, 'Χωρίς απόφαση') : null));
  }
  return card;
}
