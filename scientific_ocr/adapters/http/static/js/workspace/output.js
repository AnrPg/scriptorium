import { B, api } from '../core/api.js';
import { $, clear, h, loadFailed } from '../core/dom.js';
import { S, go } from '../core/state.js';
import { toggleMulti } from '../inspector/multi.js';
import { toast } from '../ui/feedback.js';
import { hoverSeg } from '../workspace/hover.js';
import { honourReveal } from '../workspace/reveal.js';
import { clearSelection, selectBlock, zoom } from '../workspace/workspace.js';

// ---------------------------------------------------------------- page output preview (final rendering, approximate)
// The rendered page is a pure function of (book, page, revision, style): cached, so re-selecting a segment or
// toggling views does not re-request it; a newer call supersedes an older one still in flight (race token).
export const outputCache = new Map();
export let outputToken = 0;
export async function pageOutput(bookId, n, style) {
  const key = `${bookId}|${n}|${S.bookRev}|${style}`;
  if (!outputCache.has(key)) {
    if (outputCache.size > 40) outputCache.clear();
    outputCache.set(key, api(`${B(bookId)}/pages/${n}/output?style=${style}`).catch(e => { outputCache.delete(key); throw e; }));
  }
  return outputCache.get(key);
}
// The view is CONTINUOUS text around the page (server: the page's chapter, at least 2 pages each side): what was
// moved (an excursus at the end of its section/chapter, a paragraph continued from an earlier page) is shown where
// the output puts it. The rendered sheet is kept while the window, revision and style stay the same: going to the
// next page or selecting a segment only scrolls (no re-render, no maths typeset again).
let built = null;                                  // { key, node } — the last rendered sheet body
const segSel = (id) => `[data-seg="${CSS.escape(id)}"], [data-segs~="${CSS.escape(id)}"]`;

export async function outputView(wrap, b, n) {
  wrap.classList.add('output-wrap');
  const sheet = h('div', { class: 'pv-sheet', style: { zoom: S.zoom } }, h('div', { class: 'small mut' }, 'Φόρτωση…'));
  wrap.append(sheet);
  const style = (S.meta.styles || []).includes(localStorage.getItem('ocr.style')) ? localStorage.getItem('ocr.style') : 'tags';
  const token = ++outputToken;
  let o;
  try { o = await pageOutput(b.id, n, style); } catch (e) {
    if (token === outputToken && sheet.isConnected) loadFailed(sheet, e);
    return;
  }
  if (token !== outputToken || !sheet.isConnected) return;     // superseded by a newer render
  clear(sheet);
  const md = S.leftView === 'markdown';
  const [a, z] = o.pages || [n, n];
  const span = a === z ? `σ. ${a}` : `σ. ${a}–${z}`;
  sheet.append(md
    ? h('div', { class: 'row small mut', style: { marginBottom: '8px' } }, `Το Markdown εξόδου, συνεχές (${span}), όπως θα είναι στο αρχείο: ό,τι μετακινείται (παρεκβάσεις, λεζάντες) φαίνεται στη νέα του θέση (διαχωριστικά: ${o.rag ? 'κανένα — RAG' : style === 'tags' ? 'ετικέτες HTML' : 'σχόλια'}).`,
      h('span', { class: 'spacer' }), h('button', { class: 'small', onclick: () => { navigator.clipboard.writeText(o.markdown); toast('Αντιγράφηκε'); } }, 'Αντιγραφή'))
    : h('div', { class: 'pv-note small' }, `Η τελική έξοδος, συνεχής (${span}), από το ίδιο JSON με τις εξαγωγές: ό,τι μετακινείται (παρεκβάσεις, λεζάντες) φαίνεται στη θέση που θα έχει. Οι ενδείξεις ελέγχου δεν περιλαμβάνονται στο αρχείο. Κλικ σε τμήμα = επιλογή.`));
  const key = `${b.id}|${S.bookRev}|${style}|${S.leftView}|${a}-${z}|${o.preview ? n : ''}`;
  let body;
  if (built && built.key === key) body = built.node;
  else {
    body = md ? markdownBody(o.pieces || [{ text: o.markdown, ids: [], page: n }]) : htmlBody(o.html);
    built = { key, node: body };
  }
  sheet.append(body);
  body.querySelectorAll('.pv-sel').forEach(el => el.classList.remove('pv-sel'));
  const selEl = S.sel ? body.querySelector(segSel(S.sel)) : null;
  if (selEl) selEl.classList.add('pv-sel');
  honourReveal(body);                               // a loop step's item is centred here too
  const want = `${n}|${S.sel || ''}`;
  if (S.outputScrolledTo !== want && !S.reveal) {   // only when the page or the selection changed, never after an action
    S.outputScrolledTo = want;
    const target = selEl || body.querySelector(`[data-page="${n}"]`);
    if (target) requestAnimationFrame(() => target.isConnected && target.scrollIntoView({ block: selEl ? 'center' : 'start' }));
  }
}

function wire(el, id) {
  el.addEventListener('mouseenter', (e) => { e.stopPropagation(); hoverSeg(id, 'page'); });
  el.addEventListener('mouseleave', () => hoverSeg(null));
  el.addEventListener('click', (e) => {
    e.stopPropagation();
    const blk = S.page?.blocks.find(x => x.id === id);
    const pg = +((/^p(\d+)_/.exec(id) || [])[1] || 0);
    if ((e.shiftKey || S.selectMode) && blk) toggleMulti(blk);
    else if (!blk && pg && pg !== S.page?.page) go(`#/b/${encodeURIComponent(S.book.id)}/p/${pg}/${id}`);   // text of another page
    else { clearSelection(); selectBlock(id); }
  });
}

function htmlBody(html) {
  const body = h('div', { class: 'pv-body' });
  body.innerHTML = html;                           // server-built from canonical; all values escaped there
  renderMath(body);
  body.querySelectorAll('[data-seg]').forEach(el => wire(el, el.getAttribute('data-seg')));
  return body;
}

function markdownBody(pieces) {
  const pre = h('pre', { class: 'preview-pre md-continuous', style: { maxHeight: 'none' } });
  pieces.forEach((p, i) => {
    if (i) pre.append('\n\n');
    const span = h('span', { class: p.ids?.length ? 'md-piece pv-seg' : 'md-piece', 'data-segs': (p.ids || []).join(' '), 'data-page': p.page ?? '' }, p.text);
    if (p.ids?.length) wire(span, p.ids[0]);
    pre.append(span);
  });
  return pre;
}
