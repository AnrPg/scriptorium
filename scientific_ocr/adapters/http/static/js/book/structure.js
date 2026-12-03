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
async function setGlyphs(items) {
  await act(() => api(`${B(S.book.id)}/glyphs`, { body: { items } }), items.length > 1 ? `Ορίστηκαν ${items.length} σύμβολα· διορθώνονται οι σελίδες τους` : 'Το σύμβολο ορίστηκε· διορθώνονται οι σελίδες του');
  await refresh();
}
export function ruleEditor(rule) {
  rule = rule || { find: '', replace: '', context: '', exclude: [], note: '' };
  const rx = h('input', { type: 'checkbox', 'data-norange': '1' }); rx.checked = !!rule.regex;
  const scope = h('select', {}, h('option', { value: 'book' }, 'όλο το βιβλίο'), h('option', { value: 'range' }, 'μόνο στις σελίδες…'));
  scope.value = rule.pages ? 'range' : 'book';
  const pa = h('input', { type: 'number', min: 1, value: rule.pages?.[0] ?? (S.page?.page || 1), style: { width: '6em' } });
  const pz = h('input', { type: 'number', min: 1, value: rule.pages?.[1] ?? (S.page?.page || 1), style: { width: '6em' } });
  const range = h('span', { class: 'row', style: { gap: '6px' } }, 'από ', pa, ' έως ', pz);
  const syncScope = () => { range.style.display = scope.value === 'range' ? '' : 'none'; };
  scope.onchange = () => { syncScope(); preview(); }; syncScope();
  const pagesOf = () => scope.value === 'range' ? [+pa.value, +pz.value] : null;
  const f = h('input', { type: 'text', value: rule.find, placeholder: 'π.χ. Γ' }), rp = h('input', { type: 'text', value: rule.replace, placeholder: 'π.χ. G' });
  const cx = h('input', { type: 'text', value: rule.context, placeholder: 'προαιρετικό, π.χ. βάσ|DNA' }), nt = h('input', { type: 'text', value: rule.note, placeholder: 'γιατί (προαιρετικό)' });
  const exclude = new Set(rule.exclude), list = h('div', { style: { maxHeight: '40vh', overflow: 'auto', marginTop: '8px' } });
  const preview = async () => {
    clear(list);
    if (!f.value.trim()) return;
    try {
      const m = await api(`${B(S.book.id)}/rules/preview`, { body: { find: f.value, replace: rp.value, context: cx.value, exclude: [...exclude], regex: rx.checked, pages: pagesOf() } });
      list.append(h('div', { class: 'small mut' }, `${m.length} εμφανίσεις — ξετσέκαρε όσες ΔΕΝ πρέπει να αλλάξουν`));
      for (const x of m) { const c = h('input', { type: 'checkbox' }); c.checked = !exclude.has(x.key);
        c.onchange = () => c.checked ? exclude.delete(x.key) : exclude.add(x.key);
        list.append(h('label', { class: 'list-item', style: { cursor: 'pointer' } }, c, h('span', { class: 'small mut' }, `σ.${x.page}`), h('span', { class: 'small grow' }, '…' + x.context + '…'),
          rx.checked ? h('span', { class: 'small' }, h('code', {}, x.match), ' → ', h('code', {}, x.to)) : null)); }
    } catch (e) { list.append(h('div', { class: 'small', style: { color: 'var(--bad)' } }, e.message)); }
  };
  [f, cx, rp, rx, pa, pz].forEach(i => i.addEventListener('change', preview));
  modal(rule.id ? 'Επεξεργασία κανόνα' : 'Νέος κανόνας', h('div', {},
    h('div', { class: 'row' }, h('div', { class: 'grow' }, h('label', { class: 'field' }, 'Όταν το OCR γράφει'), f), h('div', { class: 'grow' }, h('label', { class: 'field' }, 'το βιβλίο έχει'), rp)),
    h('label', { class: 'row small', title: 'Το «Όταν το OCR γράφει» είναι κανονική έκφραση (Python): ταιριάζει όπου κι αν εμφανίζεται· η αντικατάσταση δέχεται \\1, \\2 ή \\g<όνομα>. Π.χ. (\\d)n(\\d) → \\1→\\2' }, rx, ' Κανονική έκφραση (regex)'),
    h('label', { class: 'field' }, 'Πού ισχύει'), h('div', { class: 'row', style: { gap: '10px' } }, scope, range),
    h('label', { class: 'field' }, 'Μόνο σε προτάσεις που περιέχουν (regex)'), cx, h('label', { class: 'field' }, 'Σημείωση'), nt,
    h('div', { style: { marginTop: '10px' } }, h('button', { onclick: preview }, 'Προεπισκόπηση')), list),
    [{ label: 'Άκυρο' }, { label: 'Αποθήκευση', cls: 'primary', run: async () => {
      await act(() => api(`${B(S.book.id)}/rules`, { body: { id: rule.id, find: f.value, replace: rp.value, context: cx.value, note: nt.value, exclude: [...exclude], regex: rx.checked, pages: pagesOf() } }), 'Ο κανόνας αποθηκεύτηκε· ενημερώνεται το αποτέλεσμα'); await refresh(); } }]);
  if (rule.find) preview();
}

export async function tabHistory(body) {
  const hist = await api(`${B(S.book.id)}/history`);
  body.append(h('div', { class: 'row', style: { marginBottom: '8px' } }, h('h2', { class: 'grow' }, 'Ενέργειες ελέγχου'),
    h('button', { disabled: !S.book.can_undo, onclick: doUndo }, '↶ Αναίρεση'), h('button', { disabled: !S.book.can_redo, onclick: doRedo }, '↷ Επανάληψη')));
  const card = h('div', { class: 'card history' }); body.append(card);
  if (!hist.length) card.append(h('div', { class: 'list-item' }, h('span', { class: 'mut' }, 'Καμία ενέργεια ακόμα.')));
  for (const e of hist.slice(0, 300)) card.append(h('div', { class: 'list-item' + ((e.type === 'undo' || e.type === 'redo') ? '' : (e.active ? '' : ' undone')) },
    h('span', { class: 'small mut', style: { width: '150px' } }, (e.ts || '').replace('T', ' ').slice(0, 19)), h('span', { class: 'small mut', style: { width: '90px' } }, e.actor),
    h('span', { class: 'grow' }, (EV_EL[e.type] || (x => x.type))(e))));
  body.append(h('h2', { style: { marginTop: '24px' } }, 'Εργασίες'));
  const jc = h('div', { class: 'card' }); body.append(jc);
  for (const j of S.book.jobs.filter(listed)) jc.append(h('div', { class: 'list-item', style: { cursor: 'default' } }, h('span', { class: 'grow' }, j.label),
    h('span', { class: 'small mut' }, new Date(j.created * 1000).toLocaleString('el-GR')), h('span', { class: 'chip' }, j.state), h('button', { class: 'ghost', onclick: () => showLog(j) }, 'Σύνοψη'),
    isActiveJob(j) ? null : removeJobButton(j, () => renderBook())));
  if (S.book.jobs.some(j => !isActiveJob(j))) jc.append(h('div', { class: 'row end', style: { padding: '8px' } }, h('button', { class: 'ghost small', onclick: async () => {
    await api('/api/jobs/clear', { body: { book: S.book.id } }); S.book.jobs = S.book.jobs.filter(isActiveJob); renderBook(); } }, 'Καθαρισμός ολοκληρωμένων')));
}
export async function tabSettings(body) {
  const b = S.book;
  await profileSettingsCard(body);
  if (!S.books.length) S.books = await api('/api/books');
  const t = h('input', { type: 'text', value: b.title }), l = h('input', { type: 'text', value: b.ocr_lang });
  const who = h('input', { type: 'text', value: actor() });
  const ad = h('input', { type: 'checkbox', 'data-norange': '1' }); ad.checked = b.auto_diligent !== false;
  const calib = h('select', { multiple: true, size: 4 }, (S.books.length ? S.books : []).filter(x => x.id !== b.id).map(x => { const o = h('option', { value: x.id }, x.title); o.selected = (b.calibrate_with || []).includes(x.id); return o; }));
  body.append(h('div', { class: 'card', style: { padding: '16px', maxWidth: '560px' } },
    h('label', { class: 'field' }, 'Τίτλος'), t,
    h('label', { class: 'field' }, 'Γλώσσες OCR (κωδικοί Tesseract, π.χ. ell,eng · deu,eng)'), l,
    h('p', { class: 'small mut' }, 'Αλλαγή γλωσσών επηρεάζει μόνο σελίδες που θα επεξεργαστούν (ή ξανα-επεξεργαστούν) από εδώ και πέρα.'),
    h('label', { class: 'field' }, 'Όνομα ελεγκτή (καταγράφεται σε κάθε απόφαση, σε αυτόν τον browser)'), who,
    h('label', { class: 'row small', style: { marginTop: '12px' } }, ad, 'Αυτόματη προσεκτική επανεξέταση σελίδων με πολλά προβλήματα διάταξης ', infoTip('autodiligent')),
    h('label', { class: 'field' }, h('span', {}, 'Βαθμονόμηση από ελεγμένα βιβλία της ίδιας σειράς ', infoTip('calibration'))), calib,
    h('div', { class: 'row', style: { marginTop: '14px' } }, h('button', { class: 'primary', onclick: async () => {
      localStorage.setItem('ocr.actor', who.value.trim() || 'reviewer');
      await act(() => api(`${B(b.id)}/settings`, { body: { title: t.value, ocr_lang: l.value, auto_diligent: ad.checked, calibrate_with: [...calib.selectedOptions].map(o => o.value) } }), 'Αποθηκεύτηκε', false); await refresh(); } }, 'Αποθήκευση'))));
  body.append(h('div', { class: 'card', style: { padding: '16px', maxWidth: '560px', marginTop: '16px', borderColor: '#f3c3bd' } },
    h('h2', {}, 'Διαγραφή βιβλίου'), h('p', { class: 'small mut' }, 'Το βιβλίο μεταφέρεται στον κάδο της βιβλιοθήκης και μπορεί να επαναφερθεί.'),
    h('button', { class: 'danger', onclick: () => modal('Διαγραφή βιβλίου;', h('p', {}, `«${b.title}» θα μεταφερθεί στον κάδο.`), [{ label: 'Άκυρο' }, { label: 'Διαγραφή', cls: 'danger', run: async () => {
      const r = await act(() => api(`${B(b.id)}/trash`, { body: {} }), null, false);
      const t2 = h('div', { class: 'toast' }, 'Διαγράφηκε', h('button', { onclick: async () => { t2.remove(); await api(`/api/trash/${encodeURIComponent(r.trash_name)}/restore`, { body: {} }); go(`#/b/${b.id}`); } }, 'Επαναφορά'));
      $('#toasts').append(t2); setTimeout(() => t2.remove(), 10000); go('#/'); } }]) }, 'Μεταφορά στον κάδο')));
}
