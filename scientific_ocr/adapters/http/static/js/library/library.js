import { api } from '../core/api.js';
import { $, clear, h } from '../core/dom.js';
import { S, go } from '../core/state.js';
import { RELEASE_EL } from '../core/strings.js';
import { chooseOrder, naturalCompare, orderInfo, pickFiles } from '../library/upload.js';
import { act, modal, toast } from '../ui/feedback.js';
import { mergeDialog } from './compose.js';

// ------------------------------------------------------------------ import from disk (server-side copy)
const dirName = (p) => p.replace(/\/+$/, '').split('/').pop();
const diskEntry = (f) => ({ name: f.name, path: f.path, mtime: f.mtime * 1000, thumb: '/api/fs/thumb?w=240&path=' + encodeURIComponent(f.path) });

/** Import chosen items from disk: each PDF is a book; each folder's page images are one book and loose images
 *  are one book, both in the page order the reviewer picks in the order dialog. Returns the books created. */
async function importItems(items) {
  const books = [], pdfs = items.filter(x => x.type === 'pdf').map(x => x.path);
  for (const dir of items.filter(x => x.type === 'dir')) {
    const F = await api('/api/fs?path=' + encodeURIComponent(dir.path));
    pdfs.push(...F.files.filter(f => f.type === 'pdf').map(f => f.path));       // the folder's PDFs: a book each
    const imgs = F.files.filter(f => f.type === 'image');
    if (!imgs.length) continue;
    const pick = await chooseOrder(imgs.map(diskEntry), dirName(dir.path));
    if (pick) books.push(await act(() => api('/api/books/import-images', { body: { paths: pick.items.map(x => x.path), title: pick.title, order: pick.order, base: dir.path } }), null, false));
  }
  const loose = items.filter(x => x.type === 'image');
  if (loose.length) {
    const base = loose[0].dir, pick = await chooseOrder(loose.map(diskEntry), dirName(base));
    if (pick) books.push(await act(() => api('/api/books/import-images', { body: { paths: pick.items.map(x => x.path), title: pick.title, order: pick.order, base } }), null, false));
  }
  if (pdfs.length) books.push(...await act(() => api('/api/books/import', { body: { paths: pdfs } }), null, false));
  if (books.length) { toast(`${books.length} βιβλίο/α · τα αρχεία σου αντιγράφηκαν, δεν μετακινήθηκαν`); go(`#/b/${books[books.length - 1].book.id}`); }
  return books;
}

/** «Από τον υπολογιστή…»: the macOS file picker (files and folders together), shown by the local server, so
 *  files are copied straight from disk. Falls back to the in-app browser where there is no native picker. */
export async function nativeImport() {
  const t = h('div', { class: 'toast' }, 'Άνοιξε το παράθυρο επιλογής αρχείων του macOS (αν δεν φαίνεται, είναι πίσω από τον browser)…');
  $('#toasts').append(t);
  let r;
  try { r = await api('/api/fs/pick', { body: {} }); }
  catch (e) { t.remove(); toast(e.message, { error: true }); return fileBrowser(); }
  t.remove();
  if (!r.available) return fileBrowser();
  if (r.outside_home.length) toast(`Μόνο αρχεία μέσα στον φάκελο χρήστη· παραλείφθηκαν: ${r.outside_home.join(', ')}`, { error: true });
  if (r.items.length) await importItems(r.items);
}

// ------------------------------------------------------------------ in-app browser (fallback without a native picker)
export async function fileBrowser(start) {
  let sel = new Set();
  const imageFolders = new Set();                  // selected folders whose page images become one book each
  const body = h('div'), d = modal('Από τον υπολογιστή', body, [{ label: 'Άκυρο' }, { label: 'Εισαγωγή επιλεγμένων', cls: 'primary', run: async () => {
    if (!sel.size) { toast('Επίλεξε αρχείο ή φάκελο', { error: true }); return false; }
    const books = await importItems([...sel].map(p => ({ type: imageFolders.has(p) ? 'dir' : 'pdf', path: p })));
    if (!books.length) return false;               // every order dialog was cancelled: stay in the browser
  } }]);
  d.style.width = 'min(640px, 94vw)';
  const load = async (path) => {
    const L = await api('/api/fs' + (path ? '?path=' + encodeURIComponent(path) : ''));
    clear(body).append(h('div', { class: 'fs-crumbs' }, L.crumbs.map((c, i) => [i ? h('span', { class: 'mut' }, '/') : null, h('a', { href: '#', onclick: (e) => { e.preventDefault(); load(c.path); } }, c.name)])));
    const list = h('div', { class: 'fs-list' });
    const pick = (p, cb) => { cb.checked ? sel.add(p) : sel.delete(p); };
    const boxes = [];                               // [checkbox, path] of everything selectable in this folder
    if (L.images) {
      const cb = h('input', { type: 'checkbox' }); boxes.push([cb, L.path]);
      const imgs = L.files.filter(f => f.type === 'image').map(f => f.name).sort(naturalCompare);
      list.append(h('label', { class: 'list-item' }, cb, h('div', { class: 'grow' }, h('div', {}, `Όλος ο φάκελος ως σαρωμένο βιβλίο (${L.images} εικόνες σελίδων${L.pdfs ? ` + ${L.pdfs} PDF` : ''})`),
        h('div', { class: 'small mut' }, `Από ${imgs[0]} έως ${imgs[imgs.length - 1]} · τη σειρά τη διαλέγεις στο επόμενο βήμα`))));
      cb.onchange = () => { pick(L.path, cb); cb.checked ? imageFolders.add(L.path) : imageFolders.delete(L.path); };
    }
    for (const x of L.dirs) list.append(h('div', { class: 'list-item', onclick: () => load(x.path) }, '📁', h('span', { class: 'grow' }, x.name), '›'));
    for (const f of L.files.filter(f => f.type === 'pdf')) { const cb = h('input', { type: 'checkbox' }); boxes.push([cb, f.path]); cb.onchange = () => pick(f.path, cb);
      list.append(h('label', { class: 'list-item' }, cb, '📄', h('span', { class: 'grow' }, f.name), h('span', { class: 'small mut' }, (f.size / 1e6).toFixed(1) + ' MB'))); }
    for (const [cb, path] of boxes) cb.checked = sel.has(path);
    if (boxes.length > 1) {
      const all = h('button', { class: 'ghost small', onclick: () => { const on = !boxes.every(([cb]) => cb.checked);
        for (const [cb] of boxes) { cb.checked = on; cb.onchange(); } all.textContent = on ? 'Αποεπιλογή όλων' : 'Επιλογή όλων'; } }, 'Επιλογή όλων');
      list.prepend(h('div', { class: 'row end', style: { padding: '4px 8px' } }, all));
    }
    if (!L.dirs.length && !L.files.length) list.append(h('div', { class: 'list-item mut' }, 'Κενός φάκελος (εμφανίζονται μόνο PDF και εικόνες σελίδων).'));
    body.append(orderInfo(), list, h('p', { class: 'small mut' }, 'Τα αρχεία αντιγράφονται στη βιβλιοθήκη· τα πρωτότυπα δεν αλλάζουν.'));
  };
  load(start || localStorage.getItem('ocr.lastdir'));
}

export async function renderLibrary() {
  S.books = await api('/api/books');
  const v = clear($('#view')), page = h('div', { class: 'view-page' });
  v.append(page);
  page.append(h('div', { class: 'row', style: { marginBottom: '16px' } }, h('h1', { class: 'grow' }, 'Βιβλία'),
    h('button', { onclick: () => pickFiles(true), title: 'Παράθυρο επιλογής φακέλου του συστήματος' }, 'Ανέβασμα φακέλου'),
    h('button', { onclick: () => pickFiles(false), title: 'Παράθυρο επιλογής αρχείου του συστήματος' }, 'Ανέβασμα PDF'),
    h('button', { class: 'primary', title: 'Παράθυρο επιλογής του macOS: αρχεία και φάκελοι μαζί· αντιγραφή απευθείας από τον δίσκο', onclick: () => nativeImport() }, 'Από τον υπολογιστή…')));
  if (!S.books.length) {
    page.append(h('div', { class: 'empty' }, h('h2', {}, 'Η βιβλιοθήκη είναι άδεια'),
      h('p', {}, 'Σύρε εδώ ένα PDF ή έναν φάκελο με σαρωμένες σελίδες, ή χρησιμοποίησε τα κουμπιά επάνω.'),
      h('p', { class: 'small' }, 'Όλα μένουν σε αυτόν τον υπολογιστή.')));
    return;
  }
  S.selBooks = new Set([...(S.selBooks || [])].filter(id => S.books.some(b => b.id === id)));
  const tb = h('tbody', { 'data-range-list': 'books' });
  const allCb = h('input', { type: 'checkbox', 'data-norange': '1', 'aria-label': 'Επιλογή όλων των βιβλίων', onclick: (e) => {
    e.stopPropagation(); S.selBooks = new Set(allCb.checked ? S.books.map(b => b.id) : []); renderLibrary(); } });
  allCb.checked = S.selBooks.size === S.books.length;
  for (const b of S.books) {
    const pct = b.page_count ? Math.round(100 * b.processed / b.page_count) : 0;
    const cb = h('input', { type: 'checkbox', 'aria-label': `Επιλογή «${b.title}»`, onclick: (e) => {
      e.stopPropagation(); cb.checked ? S.selBooks.add(b.id) : S.selBooks.delete(b.id); renderLibrary(); } });
    cb.checked = S.selBooks.has(b.id);
    tb.append(h('tr', { class: 'click', onclick: () => go(`#/b/${b.id}`) },
      h('td', { onclick: (e) => e.stopPropagation() }, cb),
      h('td', {}, h('div', { style: { fontWeight: 600 } }, b.title), h('div', { class: 'small mut' }, (b.source || {}).filename || '')),
      h('td', {}, b.release_status ? h('span', { class: 'chip st-' + b.release_status }, RELEASE_EL[b.release_status]) : h('span', { class: 'chip st-not_processed' }, 'Χωρίς επεξεργασία')),
      h('td', {}, h('div', { class: 'row' }, h('div', { class: 'bar grow' }, h('i', { style: { width: pct + '%' } })), h('span', { class: 'small mut' }, `${b.processed}/${b.page_count}`))),
      h('td', {}, b.required ? h('span', { class: 'chip rv-required' }, `${b.required} για έλεγχο`) : h('span', { class: 'mut small' }, '—')),
      h('td', { class: 'small mut' }, b.job ? h('span', { class: 'row' }, h('span', { class: 'spin' }), b.job.label) : (b.updated ? new Date(b.updated * 1000).toLocaleString('el-GR') : '')),
      h('td', {}, h('button', { class: 'ghost small', title: 'Μεταφορά στον κάδο (επαναφέρεται)', 'aria-label': `Διαγραφή «${b.title}»`, disabled: !!b.job,
        onclick: (e) => { e.stopPropagation(); trashBooks([b]); } }, '🗑'))));
  }
  if (S.selBooks.size) {
    const chosen = S.books.filter(b => S.selBooks.has(b.id));
    page.append(h('div', { class: 'actionbar' }, `${chosen.length} επιλεγμένα`,
      h('button', { class: 'ghost', style: { color: '#fff' }, onclick: () => { S.selBooks.clear(); renderLibrary(); } }, 'Καθαρισμός'),
      chosen.length >= 2 ? h('button', { disabled: chosen.some(b => b.job), title: chosen.some(b => b.job) ? 'Σταμάτησε πρώτα τις εργασίες που τρέχουν' : 'Ένα βιβλίο από τα επιλεγμένα· διαλέγεις τη σειρά τους',
        onclick: () => mergeDialog(chosen) }, 'Συγχώνευση…') : null,
      h('button', { class: 'danger', disabled: chosen.some(b => b.job), title: chosen.some(b => b.job) ? 'Σταμάτησε πρώτα τις εργασίες που τρέχουν' : '', onclick: () => trashBooks(chosen) }, 'Μεταφορά στον κάδο')));
  }
  page.append(h('div', { class: 'card' }, h('table', { class: 'table' },
    h('thead', {}, h('tr', {}, h('th', { style: { width: '28px' } }, allCb), h('th', {}, 'Τίτλος'), h('th', {}, 'Κατάσταση'), h('th', {}, 'Σελίδες'), h('th', {}, 'Έλεγχος'), h('th', {}, 'Τελευταία αλλαγή'), h('th', { style: { width: '40px' } }))), tb)));
  page.append(h('p', { class: 'small mut' }, 'Συμβουλή: σύρε αρχεία οπουδήποτε σε αυτό το παράθυρο.'));
}

/** Move books to the library trash, with one "restore" for all of them. */
function trashBooks(books) {
  modal(books.length === 1 ? 'Διαγραφή βιβλίου;' : `Διαγραφή ${books.length} βιβλίων;`,
    h('div', {}, h('p', {}, books.length === 1 ? `«${books[0].title}» θα μεταφερθεί στον κάδο.` : 'Θα μεταφερθούν στον κάδο:'),
      books.length > 1 ? h('ul', { class: 'small' }, books.map(b => h('li', {}, b.title))) : null,
      h('p', { class: 'small mut' }, 'Τίποτα δεν σβήνεται οριστικά· επαναφέρονται από το μήνυμα που θα εμφανιστεί.')),
    [{ label: 'Άκυρο' }, { label: 'Μεταφορά στον κάδο', cls: 'danger', run: async () => {
      const done = [];
      for (const b of books) {
        try { done.push((await api(`/api/books/${encodeURIComponent(b.id)}/trash`, { body: {} })).trash_name); }
        catch (e) { toast(`${b.title}: ${e.message}`, { error: true }); }
      }
      (S.selBooks || new Set()).clear();
      await renderLibrary();
      if (!done.length) return;
      const t = h('div', { class: 'toast' }, done.length === 1 ? 'Διαγράφηκε' : `Διαγράφηκαν ${done.length}`, h('button', { onclick: async () => {
        t.remove(); for (const n of done) await api(`/api/trash/${encodeURIComponent(n)}/restore`, { body: {} }); renderLibrary(); } }, 'Επαναφορά'));
      $('#toasts').append(t); setTimeout(() => t.remove(), 15000);
    } }]);
}
