import { B, api } from '../core/api.js';
import { h } from '../core/dom.js';
import { S, go } from '../core/state.js';
import { act, modal, toast } from '../ui/feedback.js';
import { renderWorkspace, selectBlock } from '../workspace/workspace.js';

// ------------------------------------------------------------------ checked pages (application/use_cases/checks.py)
// A page is CHECKED when you press «Ελέγχθηκε» or V, or stay on it for DWELL_MS (window in focus, page visible).
// A rebuild keeps what you saw on a checked page (pipeline/freeze.py): the machine's new opinions become proposals
// listed here — keep the old state or accept the new one. Structure (heading levels, continuations) still follows
// the whole book; its changes on the page are listed for a look. An explicit «not checked» sticks (no dwell).
export const DWELL_MS = 4000;
const FIELD_EL = { content: 'Ανάγνωση/είδος', order: 'Σειρά ανάγνωσης', caption: 'Λεζάντα', excluded: 'Έξοδος',
  flow: 'Ροή', segments: 'Τμήματα σελίδας' };

const checkUrl = (n) => `${B(S.book.id)}/pages/${n}/check`;
function setLocal(n, checked, via) {
  if (S.page?.page === n) S.page.check = { ...(S.page.check || {}), checked, via };
  const p = (S.book?.pages || []).find(x => x.page === n);
  if (p) p.checked = checked;
}
export async function toggleCheck(via = 'button') {
  const pg = S.page; if (!pg?.info?.state) return;
  const checked = !pg.check?.checked;
  const r = await api(checkUrl(pg.page), { body: { checked, via } }).catch(e => { toast(e.message, { error: true }); return null; });
  if (!r) return;
  setLocal(pg.page, r.checked, r.via);
  toast(r.checked ? `Σελίδα ${pg.page}: ελέγχθηκε — μια νέα ενημέρωση δεν αλλάζει όσα είδες` : `Σελίδα ${pg.page}: όχι ελεγμένη — δέχεται ξανά αυτόματες αλλαγές`);
  renderWorkspace();
}
export function checkChip() {
  const c = S.page?.check || {}, n = (c.proposals || []).length;
  const tip = c.checked
    ? `Ελέγχθηκε (${c.via === 'dwell' ? 'έμεινες στη σελίδα' : c.via === 'migration' ? 'είχες ήδη αποφάσεις εδώ' : 'από σένα'}): μια ενημέρωση του βιβλίου κρατά όσα είδες· ό,τι θα άλλαζε γίνεται πρόταση. Κλικ ή V: όχι ελεγμένη.`
    : `Δεν έχει ελεγχθεί: κλικ ή V για «ελέγχθηκε» (ή μείνε ${DWELL_MS / 1000}″ στη σελίδα).`;
  return h('button', { class: 'small check-chip' + (c.checked ? ' on' : ''), title: tip, 'aria-pressed': c.checked ? 'true' : 'false',
    onclick: () => toggleCheck('button') }, c.checked ? '✓ Ελέγχθηκε' : 'Έλεγχος', n ? h('span', { class: 'badge warn', title: `${n} αλλαγές περιμένουν απόφαση` }, String(n)) : null,
    h('kbd', {}, 'V'));
}

// dwell: time on the page while the window is focused and visible; reset when the page changes
let dwell = { key: null, ms: 0, sent: false };
setInterval(() => {
  const pg = S.page, key = S.book && pg ? `${S.book.id}|${pg.page}` : null;
  if (S.route?.view !== 'ws' || !pg?.info?.state || !key) { dwell = { key: null, ms: 0, sent: false }; return; }
  if (dwell.key !== key) dwell = { key, ms: 0, sent: false };
  if (dwell.sent || document.visibilityState !== 'visible' || !document.hasFocus()) return;
  dwell.ms += 500;
  if (dwell.ms < DWELL_MS) return;
  dwell.sent = true;
  const n = pg.page;
  // an explicit «not checked» sticks (the server refuses the dwell); an already checked page refreshes what it keeps
  if (!pg.check?.checked && pg.check?.via && pg.check.via !== 'dwell' && pg.check.via !== 'migration') return;
  api(checkUrl(n), { body: { checked: true, via: 'dwell' } }).then(r => {
    if (!r || pg.check?.checked === r.checked) return;
    setLocal(n, r.checked, r.via);
    if (S.page?.page === n) renderWorkspace();
  }).catch(() => { /* not processed / removed meanwhile: nothing to check */ });
}, 500);

// the proposals and structure changes of the page (in its panel)
const resolve = (keys, accept) => act(() => api(`${B(S.book.id)}/checks/resolve`, { body: { keys, accept } }),
  accept ? 'Η νέα τιμή γίνεται δεκτή (με την ενημέρωση)' : 'Μένει ό,τι είχες δει');
function proposalRow(x, withPage) {
  const open = () => { if (withPage) go(`#/b/${S.book.id}/p/${x.page}${x.block_id ? '/' + x.block_id : ''}`); else if (x.block_id) selectBlock(x.block_id); };
  return h('div', { class: 'list-item check-prop' },
    h('div', { class: 'grow', onclick: open, style: { cursor: 'pointer' } },
      h('b', {}, (withPage ? `σ. ${x.page} · ` : '') + (FIELD_EL[x.field] || x.field)), x.subject ? h('span', { class: 'mut' }, ` «${x.subject.slice(0, 60)}»`) : null,
      h('div', { class: 'small' }, h('span', { class: 'mut' }, x.kept ? 'κρατήθηκε: ' : 'πριν: '), x.before, ' → ', h('span', { class: 'mut' }, 'νέο: '), x.after)),
    x.kept ? h('button', { class: 'small', title: 'Μένει όπως το είχες δει (η πρόταση φεύγει)', onclick: () => resolve([x.key], false) }, 'Κράτα') : null,
    h('button', { class: 'small primary', title: x.kept ? 'Δέξου τη νέα τιμή της μηχανής' : 'Το είδα', onclick: () => resolve([x.key], true) }, x.kept ? 'Δέξου το νέο' : 'Εντάξει'));
}
const CHANGE_EL = { level: (x) => `επίπεδο τίτλου ${x.before ? 'H' + x.before : '—'} → ${x.after ? 'H' + x.after : '—'}`,
  continuation: (x) => x.before && x.after ? `συνεχίζει άλλη παράγραφο (σ. ${x.after.split('_')[0].slice(1)})`
    : `συνέχεια παραγράφου ${x.before ? 'ναι' : 'όχι'} → ${x.after ? 'ναι' : 'όχι'}` };
export function checkPanel() {
  const c = S.page?.check || {}, props = c.proposals || [], changes = c.changes || [];
  if (!props.length && !changes.length) return null;
  return h('div', { class: 'check-panel' },
    h('h3', {}, 'Αλλαγές σε ελεγμένη σελίδα', h('button', { class: 'small ghost', onclick: () => allChecks(), title: 'Όλες οι αλλαγές σε ελεγμένες σελίδες του βιβλίου' }, 'όλο το βιβλίο')),
    props.length ? [h('p', { class: 'small mut' }, 'Η τελευταία ενημέρωση θα άλλαζε τα παρακάτω· κρατήθηκε ό,τι είχες δει μέχρι να αποφασίσεις.'),
      ...props.map(x => proposalRow(x, false)),
      props.length > 1 ? h('div', { class: 'row' }, h('span', { class: 'grow' }),
        props.some(x => x.kept) ? h('button', { class: 'small', onclick: () => resolve(props.filter(x => x.kept).map(x => x.key), false) }, 'Κράτα όλα') : null,
        h('button', { class: 'small', onclick: () => resolve(props.map(x => x.key), true) }, 'Δέξου όλα')) : null] : null,
    changes.length ? [h('p', { class: 'small mut' }, 'Δομή (ακολουθεί όλο το βιβλίο· άλλαξε στην τελευταία ενημέρωση):'),
      ...changes.map(x => h('div', { class: 'list-item small', onclick: () => selectBlock(x.block_id), style: { cursor: 'pointer' } },
        (CHANGE_EL[x.what] || (() => x.what))(x), h('span', { class: 'mut' }, ` «${(x.subject || '').slice(0, 50)}»`)))] : null);
}
export async function allChecks() {
  const r = await api(`${B(S.book.id)}/checks`);
  const props = r.proposals || [], changes = r.changes || [];
  modal('Αλλαγές σε ελεγμένες σελίδες', h('div', {},
    h('p', { class: 'small mut' }, `${Object.values(r.pages || {}).filter(p => p.checked).length} ελεγμένες σελίδες · ${props.length} αλλαγές περιμένουν απόφαση · ${changes.length} αλλαγές δομής στην τελευταία ενημέρωση`),
    props.length ? h('div', {}, props.map(x => proposalRow(x, true))) : h('p', {}, 'Καμία αλλαγή δεν περιμένει απόφαση.'),
    changes.length ? [h('h3', {}, 'Δομή'), h('div', {}, changes.map(x => h('div', { class: 'list-item small', style: { cursor: 'pointer' },
      onclick: () => go(`#/b/${S.book.id}/p/${x.page}/${x.block_id}`) }, `σ. ${x.page} · `, (CHANGE_EL[x.what] || (() => x.what))(x),
      h('span', { class: 'mut' }, ` «${(x.subject || '').slice(0, 50)}»`))))] : null),
    [...(props.some(x => x.kept) ? [{ label: 'Κράτα όλα', run: () => resolve(props.filter(x => x.kept).map(x => x.key), false) }] : []),
      ...(props.length ? [
      { label: 'Δέξου όλα', cls: 'primary', run: () => resolve(props.map(x => x.key), true) }] : []), { label: 'Κλείσιμο' }]);
}
