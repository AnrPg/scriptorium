import { api } from '../core/api.js';
import { $, clear, h } from '../core/dom.js';
import { go } from '../core/state.js';
import { act, openDialog, toast } from '../ui/feedback.js';

// ------------------------------------------------------------------ page order
// Mirrors adapters/storage.natural_key (the server orders pages the same way): 'p2' before 'p10',
// case-insensitive, folders compared part by part.
const naturalKey = (name) => name.split(/[\\/]/).flatMap(part => part.split(/(\d+)/).filter(Boolean))
  .map(t => /^\d+$/.test(t) ? [0, Number(t), ''] : [1, 0, t.toLowerCase().replace(/ς/g, 'σ')]);
export function naturalCompare(a, b) {
  const x = naturalKey(a), y = naturalKey(b);
  for (let i = 0; i < Math.min(x.length, y.length); i++)
    for (let j = 0; j < 3; j++) if (x[i][j] !== y[i][j]) return x[i][j] < y[i][j] ? -1 : 1;
  return x.length - y.length;
}
const relName = (f) => (f.webkitRelativePath || f._path || f.name).replace(/^\//, '');

/** Shown in the in-app file browser. */
export function orderInfo() {
  return h('div', { class: 'note' }, h('b', {}, 'Σειρά σελίδων: '),
    'για έναν φάκελο με εικόνες θα δεις τις σελίδες και θα διαλέξεις τη σειρά (όνομα, ημερομηνία, αντίστροφα ή με σύρσιμο) πριν την εισαγωγή.');
}

// ------------------------------------------------------------------ choose the page order (after the system picker)
const SORTS = {
  name: ['Όνομα αρχείου', (a, b) => naturalCompare(a.name, b.name)],
  date: ['Ημερομηνία αρχείου', (a, b) => (a.mtime - b.mtime) || naturalCompare(a.name, b.name)],
};
/** Preview + choose the page order of page images: sort by name or date (optionally reversed), drag thumbnails
 *  to rearrange, ✕ to leave a file out. Entries: {name, mtime (ms), file} for files picked in the browser, or
 *  {name, mtime, thumb, path} for files on disk (in-app file browser). Resolves {items, title, order} in page
 *  order, or null when cancelled. Shared by both entry points, so the rule and the preview are the same.
 *  `insert` {pages, after}: the images go INTO an existing book of `pages` pages — the dialog asks where (after which
 *  page; 0 = before the first) instead of a title, numbers the thumbnails as they will be, and resolves {…, after}. */
export function chooseOrder(entries, title0, insert = null) {
  return new Promise((resolve) => {
    const items = entries.map(e => ({ ...e, url: null }));
    const urlOf = (it) => it.url || (it.url = it.file ? URL.createObjectURL(it.file) : it.thumb);
    let sort = 'name', reverse = false, manual = false, list = [], drag = null, result = null;
    const apply = () => { list = items.filter(x => !x.out).sort(SORTS[sort][1]); if (reverse) list.reverse(); manual = false; };
    const d = openDialog('wide');
    const title = h('input', { type: 'text', value: title0 || '' });
    const after = insert ? h('input', { type: 'number', min: 0, max: insert.pages, step: 1, value: insert.after, style: { width: '7em' },
      'aria-label': 'Μετά τη σελίδα', oninput: () => render() }) : null;
    const at = () => { const v = Math.round(+after.value); return Number.isFinite(v) ? Math.max(0, Math.min(insert.pages, v)) : insert.pages; };
    const bar = h('div', { class: 'row', style: { flexWrap: 'wrap', gap: '8px', margin: '10px 0' } });
    const grid = h('div', { class: 'grid order-grid' });
    const count = h('span', { class: 'small mut' });
    const go_ = h('button', { class: 'primary' });
    const renderBar = () => {
      clear(bar).append(...[h('span', { class: 'small' }, 'Σειρά κατά:'),
        h('div', { class: 'filters', style: { margin: 0 } }, Object.entries(SORTS).map(([k, [label]]) =>
          h('button', { class: !manual && sort === k ? 'on' : '', onclick: () => { sort = k; apply(); render(); } }, label))),
        h('label', { class: 'row small' }, (() => { const cb = h('input', { type: 'checkbox', 'data-norange': '1' }); cb.checked = reverse;
          cb.onchange = () => { if (manual) { list.reverse(); reverse = !reverse; } else { reverse = cb.checked; apply(); } render(); }; return cb; })(), 'Αντίστροφα'),
        manual ? h('span', { class: 'chip' }, 'Χειροκίνητη σειρά') : null, h('span', { class: 'spacer' }), count].filter(Boolean));
    };
    const move = (from, to) => { const [x] = list.splice(from, 1); list.splice(to, 0, x); manual = true; render(); };
    const render = () => {
      renderBar();
      const top = grid.scrollTop;
      clear(grid);
      list.forEach((it, i) => {
        const img = h('img', { src: urlOf(it), loading: 'lazy', alt: it.name, draggable: false });
        img.onerror = () => { img.replaceWith(h('div', { class: 'noimg small mut' }, 'χωρίς προεπισκόπηση')); };
        grid.append(h('div', { class: 'thumb' + (drag === i ? ' sel' : ''), draggable: true, title: `${it.name}\n${new Date(it.mtime).toLocaleString('el-GR')}`,
          ondragstart: (e) => { drag = i; e.dataTransfer.effectAllowed = 'move'; },
          ondragover: (e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; },
          ondrop: (e) => { e.preventDefault(); if (drag !== null && drag !== i) move(drag, i); drag = null; },
          ondragend: () => { drag = null; } },
          img,
          h('button', { class: 'ghost small order-x', title: 'Να μην ανέβει αυτό το αρχείο', 'aria-label': `Εξαίρεση ${it.name}`,
            onclick: (e) => { e.stopPropagation(); it.out = true; list.splice(i, 1); render(); } }, '✕'),
          h('div', { class: 'meta' }, h('b', {}, `σελ. ${insert ? at() + i + 1 : i + 1}`), h('span', { class: 'mut', style: { overflow: 'hidden', textOverflow: 'ellipsis' } }, it.name.split('/').pop()))));
      });
      grid.scrollTop = top;
      const out = items.length - list.length;
      count.textContent = `${list.length} σελίδες${out ? ` · ${out} εξαιρέθηκαν` : ''}`;
      go_.textContent = insert ? `Προσθήκη ${list.length} σελίδων` : `Ανέβασμα ${list.length} σελίδων`; go_.disabled = !list.length;
      if (insert) where.textContent = at() === 0 ? 'Στην αρχή του βιβλίου' : at() >= insert.pages ? `Στο τέλος (μετά τη σελ. ${insert.pages})`
        : `Ανάμεσα στις σελ. ${at()} και ${at() + 1}· οι επόμενες σελίδες αριθμούνται ${at() + list.length + 1} και μετά`;
    };
    const where = h('span', { class: 'small mut' });
    go_.onclick = () => { result = { items: list.slice(), title: title.value.trim() || title0,
      order: manual ? 'manual' : sort + (reverse ? ':reverse' : ''), ...(insert ? { after: at() } : {}) }; d.close(); };
    d.addEventListener('close', () => { for (const it of items) if (it.file && it.url) URL.revokeObjectURL(it.url); resolve(result); });
    d.append(h('h2', {}, insert ? `Προσθήκη σελίδων · ${entries.length} εικόνες` : `Σειρά σελίδων · ${entries.length} εικόνες`),
      ...(insert ? [h('label', { class: 'field' }, 'Θέση: μετά τη σελίδα (0 = στην αρχή)'), h('div', { class: 'row' }, after, where)]
        : [h('label', { class: 'field' }, 'Τίτλος βιβλίου'), title]), bar,
      h('p', { class: 'small mut', style: { margin: '0 0 8px' } }, 'Έτσι θα αριθμηθούν οι σελίδες. Σύρε μια μικρογραφία σε άλλη θέση για να την μετακινήσεις· ✕ την αφήνει έξω. Τα αρχεία σου δεν αλλάζουν.'),
      grid, h('div', { class: 'row end' }, h('button', { onclick: () => d.close() }, 'Άκυρο'), go_));
    apply(); render(); d.showModal();
  });
}

// ------------------------------------------------------------------ upload (file, folder, drag & drop)
export function pickFiles(folder) {          // the system's own file/folder picker, opened directly
  const inp = h('input', { type: 'file', accept: folder ? null : 'application/pdf,image/*', multiple: true });
  if (folder) inp.webkitdirectory = true;
  inp.onchange = () => upload([...inp.files]);
  inp.click();
}
export async function upload(files) {
  const pdfs = files.filter(f => /\.pdf$/i.test(f.name));
  let imgs = files.filter(f => /\.(png|jpe?g|tiff?|bmp|webp|heic|heif)$/i.test(f.name));
  if (!pdfs.length && !imgs.length) return toast('Δεν βρέθηκαν PDF ή εικόνες', { error: true });
  let title = 'Σαρωμένο βιβλίο', order = 'name';
  if (imgs.length) {
    const first = relName(imgs[0]);
    if (first.includes('/')) title = first.split('/')[0];
    const pick = await chooseOrder(imgs.map(f => ({ file: f, name: relName(f), mtime: f.lastModified })), title);
    if (!pick) { if (!pdfs.length) return; imgs = []; }
    else { title = pick.title; order = pick.order; imgs = pick.items.map(x => x.file); }
  }
  let last = null;
  for (const f of pdfs) {
    toast(`Ανέβασμα ${f.name}…`);
    const r = await act(() => api(`/api/books/upload?filename=${encodeURIComponent(f.name)}`, { body: f, raw: true }), null, false);
    last = r.book; toast(r.created ? `Προστέθηκε: ${r.book.title}` : `Υπάρχει ήδη: ${r.book.title}`);
  }
  if (imgs.length) {
    toast(`Ανέβασμα ${imgs.length} εικόνων…`);
    const tokens = [];
    for (const f of imgs) tokens.push((await api(`/api/uploads?filename=${encodeURIComponent(f.name)}`, { body: f, raw: true })).token);
    // tokens are sent IN PAGE ORDER; order tells the server to keep it (and records how it was chosen)
    const r = await act(() => api('/api/books/from-images', { body: { tokens, title, names: imgs.map(relName), order } }), null, false);
    last = r.book; toast(`Δημιουργήθηκε βιβλίο από ${imgs.length} σελίδες`);
  }
  if (last) go(`#/b/${last.id}`);
}
export function installDropZone() {          // drag & drop a PDF, images or a folder anywhere on the page
  let dragDepth = 0;
  window.addEventListener('dragenter', e => { if (e.dataTransfer.types.includes('Files')) { dragDepth++; $('#drop').hidden = false; } });
  window.addEventListener('dragleave', () => { if (--dragDepth <= 0) { dragDepth = 0; $('#drop').hidden = true; } });
  window.addEventListener('dragover', e => { if (e.dataTransfer && [...e.dataTransfer.types].includes('Files')) e.preventDefault(); });
  window.addEventListener('drop', async e => {
    // only files dragged in from the computer are uploads; drags inside the app (reordering rows, text) are not
    if (!e.dataTransfer || ![...e.dataTransfer.types].includes('Files')) { dragDepth = 0; $('#drop').hidden = true; return; }
    e.preventDefault(); dragDepth = 0; $('#drop').hidden = true;
    const files = [];
    const walk = async (entry) => {
      if (entry.isFile) { const f = await new Promise(res => entry.file(res)); f._path = entry.fullPath; files.push(f); }
      else if (entry.isDirectory) { const rd = entry.createReader(); let batch; do { batch = await new Promise(res => rd.readEntries(res)); for (const x of batch) await walk(x); } while (batch.length); }
    };
    for (const it of [...e.dataTransfer.items]) { const en = it.webkitGetAsEntry && it.webkitGetAsEntry(); if (en) await walk(en); else if (it.getAsFile()) files.push(it.getAsFile()); }
    if (files.length) upload(files);
  });
}
