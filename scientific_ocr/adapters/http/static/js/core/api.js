// ------------------------------------------------------------------ API client
export const actor = () => localStorage.getItem('ocr.actor') || 'reviewer';
export async function api(path, opts = {}) {
  const init = { method: opts.method || (opts.body !== undefined ? 'POST' : 'GET'), headers: { 'X-OCR-Client': '1', 'X-OCR-Actor': actor() } };
  if (opts.body !== undefined) {
    if (opts.raw) { init.body = opts.body; } else { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(opts.body); }
  }
  const r = await fetch(path, init);
  const ct = r.headers.get('Content-Type') || '';
  const data = ct.includes('json') ? await r.json() : await r.text();
  if (!r.ok) throw new Error((data && data.error) || r.statusText);
  return data;
}
export const B = id => '/api/books/' + encodeURIComponent(id);
/** A page's image. The browser caches it (an hour), so its address names the book's SOURCE as well as the page
 *  number: inserting pages or merging books renumbers them, and the new source gives every page a new address. */
export const pageImage = (book, n, w) => `${B(book.id)}/pages/${n}/image?w=${w}&v=${String(book.source?.sha256 || '').slice(0, 12)}`;
