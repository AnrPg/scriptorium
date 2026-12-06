// Composing books (application/compose.py): new page images INTO a book (Σελίδες tab) and MERGING books (library).
// Both run as a job: the book is rebuilt with its new numbering — every decision and every OCR is kept, the
// previous version goes to the trash (restorable) — and new pages are then processed.
import { api, B } from '../core/api.js';
import { clear, h } from '../core/dom.js';
import { S, go } from '../core/state.js';
import { act, modal, toast } from '../ui/feedback.js';
import { chooseOrder } from './upload.js';

const IMAGE = /\.(png|jpe?g|tiff?|bmp|webp|heic|heif)$/i;
const relName = (f) => (f.webkitRelativePath || f._path || f.name).replace(/^\//, '');
const diskEntry = (f) => ({ name: f.name, path: f.path, mtime: f.mtime * 1000, thumb: '/api/fs/thumb?w=240&path=' + encodeURIComponent(f.path) });

/** «Προσθήκη σελίδων…»: choose page images (files, a folder, or from disk with the macOS picker), see them in
 *  order and where they go, then the book is recomposed. `after0`: the proposed position (a selected page, else
 *  the end). */
export function insertPagesDialog(book, after0) {
  const N = book.pages.length;
  const after = after0 ?? N;
  const pickBrowser = (folder) => {
    const inp = h('input', { type: 'file', accept: folder ? null : 'image/*', multiple: true });
    if (folder) inp.webkitdirectory = true;
    inp.onchange = () => { d.close(); fromBrowser([...inp.files].filter(f => IMAGE.test(f.name))); };
    inp.click();
  };
  const fromBrowser = async (files) => {
    if (!files.length) return toast('Δεν βρέθηκαν εικόνες σελίδων', { error: true });
    const pick = await chooseOrder(files.map(f => ({ file: f, name: relName(f), mtime: f.lastModified })), null, { pages: N, after });
    if (!pick) return;
    toast(`Ανέβασμα ${pick.items.length} εικόνων…`);
    const tokens = [];
    for (const it of pick.items) tokens.push((await api(`/api/uploads?filename=${encodeURIComponent(it.file.name)}`, { body: it.file, raw: true })).token);
    submit(() => api(`${B(book.id)}/pages/insert`, { body: { tokens, names: pick.items.map(x => x.name), order: pick.order, after: pick.after } }), pick);
  };
  const fromDisk = async () => {
    d.close();
    let r;
    try { r = await api('/api/fs/pick', { body: {} }); } catch (e) { return toast(e.message, { error: true }); }
    if (!r.available) return toast('Το παράθυρο επιλογής του macOS δεν είναι διαθέσιμο· χρησιμοποίησε «Εικόνες…» ή «Φάκελος…»', { error: true });
    const entries = [];
    let base = null;
    for (const it of r.items) {
      if (it.type === 'image') { entries.push(diskEntry({ ...it, mtime: it.mtime })); base = base || it.dir; }
      else if (it.type === 'dir') {
        const F = await api('/api/fs?path=' + encodeURIComponent(it.path));
        entries.push(...F.files.filter(f => f.type === 'image').map(diskEntry)); base = base || it.path;
      }
    }
    if (!entries.length) return toast('Δεν βρέθηκαν εικόνες σελίδων', { error: true });
    const pick = await chooseOrder(entries, null, { pages: N, after });
    if (pick) submit(() => api(`${B(book.id)}/pages/insert-from-disk`, { body: { paths: pick.items.map(x => x.path), order: pick.order, after: pick.after, base } }), pick);
  };
  const d = modal('Προσθήκη σελίδων', h('div', {},
    h('p', {}, 'Διάλεξε εικόνες σελίδων· στο επόμενο βήμα τις βλέπεις, ορίζεις τη σειρά τους και μετά από ποια σελίδα μπαίνουν.'),
    h('div', { class: 'row', style: { gap: '8px', flexWrap: 'wrap' } },
      h('button', { onclick: () => pickBrowser(false) }, 'Εικόνες…'),
      h('button', { onclick: () => pickBrowser(true) }, 'Φάκελος…'),
      h('button', { class: 'primary', onclick: fromDisk, title: 'Παράθυρο επιλογής του macOS: αντιγραφή απευθείας από τον δίσκο' }, 'Από τον υπολογιστή…')),
    h('p', { class: 'small mut' }, 'Οι σελίδες μετά το σημείο εισαγωγής αριθμούνται ξανά. Όλες οι αποφάσεις και το OCR κρατιούνται· η προηγούμενη μορφή του βιβλίου μπαίνει στον κάδο (επαναφέρεται). Οι νέες σελίδες επεξεργάζονται αμέσως μετά.')),
    [{ label: 'Άκυρο' }]);
}

async function submit(call, pick) {
  const r = await act(call, null, false);
  const [a, z] = r.pages;
  toast(`Οι σελίδες θα μπουν ως ${a === z ? `σελ. ${a}` : `σελ. ${a}–${z}`}: ανασύνθεση του βιβλίου, ενημέρωση και επεξεργασία των νέων σελίδων (δες «Εργασίες»)`);
  S.selPages.clear();
}

/** «Συγχώνευση…» (library, 2+ books selected): the order of the books (which goes first), the new title. */
export function mergeDialog(books) {
  let order = books.slice();
  const title = h('input', { type: 'text', value: order.map(b => b.title).join(' + ') });
  let edited = false;
  title.oninput = () => { edited = true; };
  const list = h('ol', { class: 'merge-list' });
  const render = () => {
    clear(list);
    let at = 1;
    order.forEach((b, i) => {
      const n = b.page_count + (b.removed || 0);
      list.append(h('li', { class: 'row', style: { gap: '8px', padding: '4px 0' } },
        h('div', { class: 'grow' }, h('b', {}, b.title), h('div', { class: 'small mut' }, `${n} σελίδες → σελ. ${at}–${at + n - 1} του ενιαίου βιβλίου`)),
        h('button', { class: 'ghost small', disabled: i === 0, title: 'Πιο πριν', 'aria-label': `Πιο πριν: ${b.title}`, onclick: () => { [order[i - 1], order[i]] = [order[i], order[i - 1]]; render(); } }, '↑'),
        h('button', { class: 'ghost small', disabled: i === order.length - 1, title: 'Πιο μετά', 'aria-label': `Πιο μετά: ${b.title}`, onclick: () => { [order[i + 1], order[i]] = [order[i], order[i + 1]]; render(); } }, '↓')));
      at += n;
    });
    if (!edited) title.value = order.map(b => b.title).join(' + ');
  };
  render();
  modal(`Συγχώνευση ${books.length} βιβλίων`, h('div', {},
    h('p', { class: 'small' }, 'Σειρά στο ενιαίο βιβλίο (το πρώτο μπαίνει πρώτο):'), list,
    h('label', { class: 'field' }, 'Τίτλος του ενιαίου βιβλίου'), title,
    h('p', { class: 'small mut' }, 'Οι αποφάσεις κάθε βιβλίου κρατιούνται και μένουν δικές του (κανόνες και μαζικές αποδοχές ισχύουν μόνο στις σελίδες του). Οι ρυθμίσεις έρχονται από το πρώτο. Τα αρχικά βιβλία μπαίνουν στον κάδο (επαναφέρονται). Χρειάζεται και τα δύο να δείχνουν το ίδιο προφίλ εξόδου.')),
    [{ label: 'Άκυρο' }, { label: 'Συγχώνευση', cls: 'primary', run: async () => {
      const r = await act(() => api('/api/books/merge', { body: { ids: order.map(b => b.id), title: title.value.trim() } }), null, false);
      (S.selBooks || new Set()).clear();
      toast(`Η συγχώνευση μπήκε στην ουρά· το νέο βιβλίο θα εμφανιστεί όταν ολοκληρωθεί («${title.value.trim()}»)`);
      go('#/');
      return r;
    } }]);
}
