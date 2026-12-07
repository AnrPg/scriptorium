"""Use cases — read views: page, segment history, review queue, output preview, files of a book."""
from __future__ import annotations

import json
from pathlib import Path

from ...adapters import pdf as pdfio
from ...adapters.check_store import CheckStore
from ...adapters.storage import Book, NotFound
from ...core import lineage
from ...core.model import REVIEW_PRIORITY, chosen_text, in_reader_output
from ...core.reasons import REASONS
from ...core.text import symbol_plain
from ...core.vocabulary import entity_label
from ...pipeline import flow, html_preview, markdown, rag, tables
from ...pipeline.inline import inline_html
from ...pipeline.triage import critical
from .base import PROFILES, ServiceBase, ServiceError, _now  # noqa: F401
from .. import exports
from .export import _export_options


class ViewsService(ServiceBase):
    def page(self, book_id: str, page: int) -> dict:
        b = self._book(book_id)
        c = b.canonical() or {}
        info = next((p for p in c.get('pages', []) if p['page'] == page), None)
        dims = (c.get('source') or {}).get('page_dims_pt', {}).get(str(page))
        if dims is None:
            dims = next((p['dims'] for p in b.pages() if p['page'] == page), None) or _dims(b, page)
        pv = b.page_preview(page)                      # the page rebuilt alone after your last actions
        if pv:
            info = pv['info']
        blocks = [_block_view(x) for x in (pv['blocks'] if pv else [x for x in c.get('blocks', []) if x['page'] == page])]
        st = b.events.state()
        # A dismissal is book-wide (banked until the next full rebuild), but the reviewer's own list must drop the
        # dismissed suggestion at once; undoing the dismissal brings it back just as fast (live event state).
        dismissed = set(st['dismissed'])
        view_info = {k: (info or {}).get(k) for k in ('state', 'suggestions', 'hidden', 'replaced_by_region',
                                                       'engines', 'required', 'recommended')}
        view_info['suggestions'] = [s for s in (view_info['suggestions'] or []) if s.get('key') not in dismissed]
        chk = CheckStore(b.dir).get(page) or {}
        done = dismissed | {e.get('key') for e in st['history'] if e.get('type') == 'check_accept' and e['seq'] in st['applies']}
        props = [x for x in (c.get('checks') or {}).get('proposals') or [] if x['page'] == page and x['key'] not in done]
        return {'page': page, 'page_count': b.page_count(), 'dims': dims, 'blocks': blocks,
                'check': {'checked': bool(chk.get('checked')), 'via': chk.get('via'), 'ts': chk.get('ts'),
                          'proposals': props,
                          'changes': [x for x in (c.get('checks') or {}).get('changes') or [] if x['page'] == page]},
                'preview': {'applied': pv['applied'], 'built_utc': pv['built_utc']} if pv else None,
                'info': view_info,
                'regions': [r for r in st['regions'] if int(r['page']) == page],
                'profile': st['profiles'].get(page, 'standard')}

    def block_history(self, book_id: str, block_id: str) -> dict:
        """Every version a segment has had: machine readings, model proposals, reviewer decisions (incl. undone)."""
        b = self._book(book_id)
        blk = self._block(b, block_id)
        st = b.events.state()
        evs = [{**e, 'active': e['seq'] in st['active'], 'applies': e['seq'] in st['applies'],
                'scope': e.get('scope') or st['scope_of'].get(e['seq'])} for e in st['history']
               if e.get('block_id') == block_id or (e.get('type') == 'region_add' and e['region']['id'] == blk.get('region_id'))]
        props = [{k: r.get(k) for k in ('ts', 'note', 'proposal', 'valid', 'errors', 'model')}
                 for r in b.proposals() if r.get('block_id') == block_id]
        machine = [{'engine': c['engine'], 'text': c.get('text'), 'latex': c.get('latex') if isinstance(c.get('latex'), str)
                    else ' '.join(c.get('latex') or []) or None} for c in blk['candidates'] if c.get('text') or c.get('latex')]
        return {'machine': machine, 'proposals': props, 'events': evs, 'current': blk['chosen']}

    def continue_options(self, book_id: str, block_id: str) -> dict:
        """The paragraphs a segment may continue (set_continuation with from_block): the last text segment of every
        strand (course text, each box, each excursus) before it, on its page and the CONTINUE_PAGES pages before,
        most recent first; an open one (no sentence end) is likelier. Strands come from the full projection."""
        b = self._book(book_id)
        c = b.canonical() or {}
        blk = self._block(b, block_id)
        last: dict[str, dict] = {}
        for x in c.get('blocks', []):
            if x['id'] == block_id:
                break
            k = _strand(x)
            if k and x['page'] >= blk['page'] - CONTINUE_PAGES:
                last[k] = x
        cur = (blk.get('relations') or {}).get('continues_from')
        seen = self._blocks_seen(b)
        if cur and cur in seen and cur not in {x['id'] for x in last.values()}:
            last.setdefault(_strand(seen[cur]) or 'main', seen[cur])
        names = _strand_names(c)
        opts = [{'id': x['id'], 'page': x['page'], 'strand': k, 'label': names(k),
                 'tail': ' '.join(chosen_text(x).split())[-90:], 'open': not flow._closed(x), 'current': x['id'] == cur,
                 'hint': x['id'] == blk.get('continue_hint')}
                for k, x in last.items()]
        opts.sort(key=lambda o: (not o['current'], not o['hint'], not o['open'], -o['page']))
        return {'block': block_id, 'options': opts[:CONTINUE_MAX]}

    def render_inline(self, text: str) -> dict:
        """A segment's text rendered EXACTLY as the output renders it (same function as the exports and the page
        preview; formulas are left for KaTeX), for the reviewer's preview of a version or a draft."""
        if not isinstance(text, str) or len(text) > 50000:
            raise ServiceError('text must be a string (<= 50000 chars)')
        return {'html': inline_html(text)}

    def queue(self, book_id: str, level: str = 'required', order: str = 'priority') -> list[dict]:
        """Review queue. level: 'required', 'recommended' or 'all' (both). order 'priority': critical findings
        first, then content where errors matter most (equations, tables, captions, headings), then prose, then
        image-only material, page order within; order 'book': page then reading order (the review loop)."""
        if level not in ('required', 'recommended', 'all') or order not in ('priority', 'book'):
            raise ServiceError("level: required|recommended|all; order: priority|book")
        levels = ('required', 'recommended') if level == 'all' else (level,)
        items = [x for x in self._seen_list(self._book(book_id)) if x['review'] in levels and in_reader_output(x)]
        if order == 'book':
            items.sort(key=lambda x: (x['page'], x['reading_order']))
        else:
            items.sort(key=lambda x: (not any(critical(r) for r in x['reasons']),
                                      REVIEW_PRIORITY.get(x.get('original_kind') or x['kind'], 4), x['page'], x['reading_order']))
        return [{'id': x['id'], 'page': x['page'], 'kind': x['kind'], 'review': x['review'], 'reasons': x['reasons'][:4],
                 'reading_order': x['reading_order'], 'critical': any(critical(r) for r in x['reasons'])} for x in items]

    def preview(self, book_id: str, style: str, images: bool, chars: int = 6000, options: dict | None = None) -> str:
        """First part of the linear output in a given style (for the export dialog)."""
        c = self._book(book_id).canonical()
        if not c:
            raise ServiceError('nothing processed yet')
        if style == 'rag':                             # the RAG text of a book (application.exports.rag_settings)
            return rag.markdown(c, exports.rag_settings(c))[:chars]
        return markdown.markdown(c, images=images, style=style, options=_export_options(options))[:chars]

    def page_output(self, book_id: str, page: int, style: str = 'tags') -> dict:
        """The final output AROUND a page, as one continuous text: its chapter (pipeline.reading's unit: what an
        excursus placed at the end of the chapter or section and a paragraph continued from an earlier page need),
        at least OUTPUT_SPAN pages on each side, at most OUTPUT_MAX_PAGES. Readable HTML (every element names its
        segments and page: the view scrolls to the selection) + the exact Markdown of the export, in pieces."""
        b = self._book(book_id)
        c = b.canonical()
        if not c or page not in c['source']['pages_processed']:
            raise ServiceError('page not processed yet')
        if style not in markdown.STYLES:
            raise ServiceError('unknown style')
        win = output_window(c, page)
        pvs = {p: pv for p in win if (pv := b.page_preview(p))}          # pages rebuilt after your last actions
        if pvs:                                         # each previewed page in its place in the book's order
            blocks, put = [], set()
            for x in c['blocks']:
                if x['page'] in pvs:
                    if x['page'] not in put:
                        put.add(x['page'])
                        blocks.extend(pvs[x['page']]['blocks'])
                    continue
                blocks.append(x)
            c = {**c, 'blocks': blocks}
        url = lambda rel: f'/api/books/{b.id}/{rel}' if rel else ''
        rag_book = ((c.get('profile') or {}).get('settings') or {}).get('name') == 'rag'
        pages = set(win)
        # «Αποτέλεσμα» shows THE output of the profile in force: RAG's own rendering (same units as its export)
        if rag_book:
            pieces = rag.markdown(c, exports.rag_settings(c), pages, with_ids=True)
            html = rag.html(c, exports.rag_settings(c), pages)
        else:
            pieces = markdown.markdown(c, style=style, pages=pages, with_ids=True)
            html = html_preview.page_html(c, page, url, pages=pages)
        return {'page': page, 'pages': [win[0], win[-1]], 'html': html, 'preview': page in pvs, 'rag': rag_book,
                'pieces': pieces, 'markdown': '\n\n'.join(x['text'] for x in pieces) + '\n',
                'release_status': c['release_status']}

    def raw_fragment(self, book_id: str, raw_file: str, pointer: str | None) -> dict:
        """The exact piece of an engine's raw output a candidate came from (read-only)."""
        b = self._book(book_id)
        root = (b.dir / 'raw').resolve()
        p = (b.dir / raw_file).resolve()
        if root not in p.parents or not p.is_file() or p.suffix != '.json':
            raise NotFound(raw_file)
        node = json.loads(p.read_text(encoding='utf-8'))
        for part in [x for x in (pointer or '').lstrip('#').split('/') if x]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        return {'file': raw_file, 'pointer': pointer, 'fragment': node}

    def page_image(self, book_id: str, page: int, width: int) -> Path:
        b = self._book(book_id)
        width = max(120, min(2400, int(width)))
        if not 1 <= page <= b.page_count():
            raise ServiceError('page out of range')
        return pdfio.thumbnail(b.source_pdf, page, width, b.dir / 'cache' / 'pages' / f'p{page:04d}-w{width}.jpg')

    def asset(self, book_id: str, rel: str) -> Path:
        b = self._book(book_id)
        root = (b.dir / 'assets').resolve()
        p = (b.dir / rel).resolve()
        if root not in p.parents or not p.is_file():
            raise NotFound(rel)
        return p


def _dims(b: Book, page: int):
    info = pdfio.page_info(b.source_pdf)
    if not 1 <= page <= len(info):
        raise ServiceError('page out of range')
    return info[page - 1]['width'], info[page - 1]['height']


CONTINUE_PAGES = 2         # continue_options: how many pages back a continued paragraph is looked for
CONTINUE_MAX = 8


def _strand(x: dict) -> str | None:
    """The strand of a text segment (pipeline.flow); for a book built before strands were recorded, its box as the
    segment's groups/entities show it."""
    if x.get('strand'):
        return x['strand']
    if x.get('flow') in (None, 'furniture') or x['kind'] in flow.NEVER_CONTINUES or 'strand' in x:
        return None
    if x['flow'] == 'main':
        return 'main'
    ent = next((e.get('key') for e in x.get('entities') or [] if e.get('family') != 'insert'), None)
    return f'e:{ent}' if ent else f'g:{x["groups"][0]}' if x.get('groups') else None


def _strand_names(c: dict):
    """strand key (pipeline.flow.strand_of) -> a name the reviewer recognises."""
    ents = {e.get('key'): e for e in c.get('entities') or []}
    grps = {g.get('id'): g for g in c.get('groups') or []}
    exc = {x.get('id'): x for x in c.get('excursus') or []}
    plain = lambda t: ' '.join((t or '').replace('*', '').split())[:50]

    def name(k: str) -> str:
        if k == 'main':
            return 'Κυρίως κείμενο'
        kind, _, ref = k.partition(':')
        if kind == 'e' and ref in ents:
            e = ents[ref]
            label = plain(e.get('label'))
            return entity_label(e.get('type') or '') + (f' · {label}' if label else '')
        if kind == 'g' and ref in grps:
            return f'Ομάδα · {plain(grps[ref].get("name")) or grps[ref].get("type") or ref}'
        if kind == 'x' and ref in exc:
            return f'Παρέκβαση · {exc[ref].get("name") or ref}'
        return {'e': 'Κατηγορία', 'g': 'Ομάδα', 'x': 'Παρέκβαση'}.get(kind, k)
    return name


def _block_view(x: dict) -> dict:
    keep = ('id', 'page', 'kind', 'original_kind', 'role', 'source', 'region_id', 'reading_order', 'review', 'reasons',
            'human_notes', 'heading_level', 'heading_level_source', 'section_path', 'flow', 'engine_label',
            'lineage', 'content_source', 'caption_role', 'caption_label', 'caption_role_source', 'references', 'references_dismissed',
            'merge_id', 'merged_from', 'groups', 'entities', 'excluded', 'omitted', 'profile_omitted', 'kept', 'text_norm', 'notation',
            'chosen', 'display_crop', 'rule_corrections', 'evidence', 'decisions', 'figure_text_candidates', 'relations',
            'match', 'flow_override', 'continues_override', 'continues_target', 'continues_target_broken', 'strand', 'continue_hint', 'opener_for', 'chapter_opener', 'flow_frozen', 'frozen', 'excursus', 'glossary', 'glossary_letter', 'table_layout', 'table_key', 'table_list', 'table_default')
    v = {k: x.get(k) for k in keep if x.get(k) not in (None, [], {})}
    v['reasons'] = x['reasons']                        # always present in the view model, even when empty
    if x.get('flow_frozen'):                           # kept by a page check (pipeline.freeze), not the reviewer's choice
        v.pop('flow_override', None)
    if x['kind'] == 'table' and (lst := tables.as_list(x, chosen_text(x))):
        v['list_items'] = lst                          # how the outputs read it (pipeline.tables): shown as such
    if x['kind'] == 'table' and (src := tables.source_text(x)) and (ax := tables.axes(src[0])):
        # what the key column / row is picked from (plain text: button labels)
        v['table_axes'] = {k: [symbol_plain(t) or str(i + 1) for i, t in enumerate(ls)] for k, ls in ax.items()}
    v['lineage_dag'] = lineage.dag(x)
    v['bbox'] = x['geometry']['bbox']
    v['crop'] = (x.get('source_crop') or {}).get('path')
    v['candidates'] = [{k: (json.dumps(c[k], ensure_ascii=False)[:300] if k == 'rdkit' else c[k])
                        for k in ('engine', 'status', 'text', 'latex', 'smiles', 'error', 'rdkit')
                        if c.get(k) not in (None, '', [])} for c in x['candidates']]
    for c in v['candidates']:
        if isinstance(c.get('latex'), list):
            c['latex'] = ' '.join(c['latex'])
    v['severity'] = 'critical' if any(REASONS[r].finding and REASONS[r].finding[1] == 'critical'
                                      for r in x['reasons'] if r in REASONS) else None
    return v


OUTPUT_SPAN = 2            # pages on each side of the page, at least, in the continuous output view
OUTPUT_MAX_PAGES = 80      # at most (a chapter longer than this is shown around the page)


def output_window(c: dict, page: int) -> list[int]:
    """The processed pages the output view shows around `page`: from the chapter title (heading level 1, the unit
    of pipeline.reading) at or before it to the next one (included: what goes to the end of the chapter is shown
    right before it), widened to OUTPUT_SPAN pages each side, then to the page a paragraph at its start continues
    from; capped at OUTPUT_MAX_PAGES around the page."""
    done = sorted(c['source']['pages_processed'])
    titles = sorted({x['page'] for x in c['blocks'] if x['kind'] == 'heading' and (x.get('heading_level') or 9) <= 1
                     and in_reader_output(x) and x.get('flow') != 'furniture' and not x.get('toc_entry')})
    a = max([p for p in titles if p <= page], default=done[0])
    z = min([p for p in titles if p > page], default=done[-1])
    a, z = min(a, page - OUTPUT_SPAN), max(z, page + OUTPUT_SPAN)
    for x in c['blocks']:                               # a paragraph at the window's start continued from before it
        if x['page'] == a and (frm := (x.get('relations') or {}).get('continues_from')):
            a = min(a, int(frm[1:frm.index('_')]) if frm[1:frm.index('_')].isdigit() else a)
    if z - a + 1 > OUTPUT_MAX_PAGES:
        a = max(a, page - OUTPUT_MAX_PAGES // 2)
        z = min(z, a + OUTPUT_MAX_PAGES - 1)
    win = [p for p in done if a <= p <= z]
    return win or [page]
