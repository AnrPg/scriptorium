// RAG export settings of a book (book.json rag_export; application/exports.py): how the chunks are SIZED (words, or
// tokens of the embedding model — exact with its tokenizer.json, else a stated conservative estimate) and how they
// are PACKAGED as files for tools that only ingest files (one per chunk, or one per section with Markdown headings).
// Export-time only: a change is saved at once and shown at once (counts, sizes, the first file); nothing is rebuilt.
import { api, B } from '../core/api.js';
import { clear, h } from '../core/dom.js';
import { S } from '../core/state.js';

const TOKEN_DEFAULTS = { target: 400, max: 512, min: 60 };

/** The settings card for the RAG formats that chunk (`fmt`): rag_chunks, rag_zip, rag_files. `pre`: the preview box
 *  (rag_files shows its first file there). */
export async function ragSettingsCard(fmt, pre) {
  const book = S.book;
  const first = await api(`${B(book.id)}/rag/chunking`, { body: {} });
  const st = { ...first.settings };
  const ch0 = first.chunking;
  if (!st.target) Object.assign(st, { target: ch0.target, max: ch0.max, min: ch0.min });
  const stats = h('div', { class: 'small', style: { margin: '6px 0' } });
  const card = h('div', { class: 'card', style: { flexDirection: 'column', alignItems: 'stretch', gap: '8px', margin: '10px 0' } });
  let timer = null, seq = 0;

  const num = (k, label) => {
    const i = h('input', { type: 'number', min: 1, step: 1, value: st[k], style: { width: '6.5em' }, 'aria-label': label });
    i.oninput = () => { const v = Math.round(+i.value); if (v > 0) { st[k] = v; changed(); } };
    return h('label', { class: 'row small', style: { gap: '6px' } }, label, i);
  };
  const radio = (name, value, label, onpick) => {
    const r = h('input', { type: 'radio', name, checked: st[name === 'rs-unit' ? 'unit' : 'files'] === value });
    r.onchange = () => { onpick(); changed(true); };
    return h('label', { class: 'row small', style: { gap: '6px', cursor: 'pointer' } }, r, label);
  };

  const render = () => {
    const tok = st.unit === 'tokens';
    const tokInput = h('input', { type: 'text', value: st.tokenizer || '', placeholder: 'π.χ. ~/models/bge-m3/tokenizer.json (κενό = εκτίμηση)', style: { width: '100%' } });
    tokInput.onchange = () => { st.tokenizer = tokInput.value.trim(); changed(true); };
    const lvl = h('select', { 'aria-label': 'Επίπεδο ενότητας', style: { width: 'auto' }, onchange: (e) => { st.section_level = +e.target.value; changed(); } },
      [1, 2, 3, 4, 5, 6].map(n => h('option', { value: n, selected: st.section_level === n }, n === 1 ? '1 (κεφάλαιο)' : String(n))));
    const fm = h('input', { type: 'checkbox', checked: !!st.front_matter, onchange: (e) => { st.front_matter = e.target.checked; changed(); } });
    clear(card).append(...[
      h('b', {}, 'Μέγεθος κομματιών'),
      h('div', { class: 'row', style: { gap: '14px', flexWrap: 'wrap' } },
        radio('rs-unit', 'words', 'σε λέξεις', () => { st.unit = 'words'; Object.assign(st, { target: 220, max: 380, min: 40 }); }),
        radio('rs-unit', 'tokens', 'σε tokens (του μοντέλου embeddings)', () => { st.unit = 'tokens'; Object.assign(st, TOKEN_DEFAULTS); })),
      h('div', { class: 'row', style: { gap: '14px', flexWrap: 'wrap' } }, num('target', 'Στόχος'), num('max', 'Μέγιστο'), num('min', 'Ελάχιστο')),
      tok ? h('label', { class: 'field' }, 'Tokenizer του μοντέλου (αρχείο tokenizer.json ή φάκελος που το περιέχει)') : null,
      tok ? tokInput : null,
      tok ? h('p', { class: 'small mut', style: { margin: 0 } }, 'Για ακριβή μέτρηση δώσε το tokenizer.json του μοντέλου embeddings που χρησιμοποιεί το άλλο εργαλείο (βρίσκεται στον φάκελο του μοντέλου). Χωρίς αυτό η μέτρηση είναι συντηρητική εκτίμηση: οι tokenizers διαφέρουν πολύ στα ελληνικά.') : null,
      h('p', { class: 'small mut', style: { margin: 0 } }, 'Το μέγιστο περιλαμβάνει τη διαδρομή τίτλων στην αρχή κάθε κομματιού. Ένα κομμάτι δεν περνά ποτέ από τίτλο σε άλλη ενότητα· κόβεται σε τέλος παραγράφου, και μόνο αν δεν χωρά σε τέλος πρότασης (μια πρόταση μεγαλύτερη από το μέγιστο κόβεται σε κόμμα/άνω τελεία). Βάλε μέγιστο ίσο ή μικρότερο από το όριο του εργαλείου: τότε δεν χρειάζεται να ξανακόψει τίποτα.'),
      fmt === 'rag_files' ? h('b', {}, 'Αρχεία') : null,
      fmt === 'rag_files' ? h('div', { class: 'row', style: { gap: '14px', flexWrap: 'wrap' } },
        radio('rs-files', 'chunk', 'ένα αρχείο ανά κομμάτι', () => { st.files = 'chunk'; }),
        radio('rs-files', 'section', 'ένα αρχείο ανά ενότητα, επιπέδου', () => { st.files = 'section'; }), st.files === 'section' ? lvl : null) : null,
      fmt === 'rag_files' ? h('label', { class: 'row small', style: { gap: '6px' } }, fm, 'Μεταδεδομένα στην αρχή κάθε αρχείου (YAML front matter: διαδρομή τίτλων, σελίδες, ids)') : null,
      fmt === 'rag_files' ? h('p', { class: 'small mut', style: { margin: 0 } }, 'Ανά κομμάτι: για εργαλεία που δέχονται μόνο αρχεία· με κομμάτια κάτω από το όριό τους, δεν κόβουν τίποτα. Ανά ενότητα: για εργαλεία που κόβουν σε επικεφαλίδες ή κενές γραμμές· οι τίτλοι γράφονται ως επικεφαλίδες Markdown. Το manifest.json λέει για κάθε αρχείο ids, διαδρομή τίτλων και σελίδες.') : null,
      stats].filter(Boolean));
  };

  const show = (r) => {
    const unit = r.chunking.unit === 'tokens' ? 'tokens' : 'λέξεις';
    const est = r.chunking.unit === 'tokens' && r.chunking.counter === 'estimate';
    clear(stats).append(
      h('div', {}, h('b', {}, `${r.chunks} κομμάτια`), ` · διάμεσο ${r.size.median} ${unit} · μεγαλύτερο ${r.size.max}`, est ? ' (εκτίμηση)' : ''),
      r.size.over_max ? h('div', { class: 'note' }, `${r.size.over_max} κομμάτια ξεπερνούν το μέγιστο: η διαδρομή τίτλων τους μόνη της πιάνει σχεδόν όλο το όριο, ή είναι γραμμή πίνακα (δεν κόβεται ποτέ).`) : null,
      fmt === 'rag_files' ? h('div', {}, h('b', {}, `${r.files.count} αρχεία`), r.files.first_name ? ` · πρώτο: ${r.files.first_name}` : '') : null);
    if (fmt === 'rag_files' && pre) pre.textContent = r.files.first;
  };

  const changed = (rerender = false) => {
    if (rerender) render();
    clearTimeout(timer);
    stats.textContent = 'Υπολογισμός…';
    timer = setTimeout(async () => {
      const my = ++seq;
      const settings = { ...st, tokenizer: st.unit === 'tokens' ? (st.tokenizer || '') : '' };
      try {
        const r = await api(`${B(book.id)}/rag/chunking`, { body: { settings } });
        if (my !== seq) return;
        show(r);
        await api(`${B(book.id)}/settings`, { body: { rag_export: settings } });       // valid: kept for this book
      } catch (e) { if (my === seq) { clear(stats).append(h('div', { class: 'note' }, e.message)); } }
    }, 350);
  };
  render(); show(first);
  return card;
}
