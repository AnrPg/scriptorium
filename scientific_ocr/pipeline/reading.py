"""Stage (publish): the READING MODEL — the canonical document linearised for readers (people, RAG, agents).

One list of nodes, serialised to Markdown (pipeline.markdown) and to HTML for the preview and the PDF
(pipeline.html_preview). It contains only the book's content and the boundaries a reader needs:
  heading   section title at its level
  para      body text; a paragraph the layout split around an insert or a page break is JOINED into one, and
            the inserts that interrupted it follow the paragraph (so no sentence is broken by a figure);
            intercalated TEXT (a side box, flow 'insert') and TABLES go to the end of their chapter (_mark_inserts)
  equation  display formula (LaTeX)
  figure    an insert with its captions (pictures, drawings, charts, tables, captioned equations)
  image     source content kept as an image because it was not transcribed (nothing is dropped silently)
  box       box_start / box_end around a boxed element (example, exercise, definition…)
Export options (all optional; defaults reproduce the book as it is):
  exclude      {'example', 'exercise@margin', 'family:practice', …}: members of VERIFIED entities of these types (or type@placement)
               are left out, with the captions of excluded figures (pipeline.entities.excluded_blocks)
  move         {'figures', 'sidenote', 'example@margin', …}: content moved, grouped by kind, to the end of each
               unit — 'figures' = captioned visual elements with all their caption parts; '<type>[@placement]' =
               VERIFIED entities of that type (see _move_to_unit_end). Equations and untranscribed text never
               move on their own (tables go to the end of the chapter anyway: _mark_inserts).
  images       'keep' (default) | 'drop' — for moved figures: keep the picture or the captions only
  unit_level   heading level that closes a unit for 'move' (1 = chapter, 2 = section …)
Segments the reviewer OMITTED (decision set_output) are left out, with the captions of an omitted figure.
Nothing about provenance, review state, block ids or source pages: that lives in canonical.json and the
normalized JSON. Page furniture is excluded. Node 'blocks' (the canonical blocks behind a node) are for the
in-app preview only and are never serialised by the exporters.
"""
from __future__ import annotations

import re

from ..core.model import CAPTIONABLE_KINDS, EQUATION_KINDS, FIGURE_KINDS, chosen_text, in_output, in_reader_output
from . import tables
from ..core.text import unspace
from ..core.vocabulary import entity_label, family_of
from .entities import excluded_blocks, is_captioned_visual
from .groups import gaps, is_figure_group
from .merge import join_texts

LABELS = {'el': {'figure': 'Εικόνα', 'table': 'Πίνακας', 'figures': 'Εικόνες', 'source': 'απόσπασμα πηγής'},
          'en': {'figure': 'Figure', 'table': 'Table', 'figures': 'Figures', 'source': 'source excerpt'}}


def language(c: dict) -> str:
    greek = latin = 0
    for b in c['blocks'][:400]:
        for ch in (b['chosen'].get('text') or '')[:400]:
            if 'Ͱ' <= ch <= 'Ͽ' or 'ἀ' <= ch <= '῿':
                greek += 1
            elif 'a' <= ch.lower() <= 'z':
                latin += 1
    return 'el' if greek > latin else 'en'


def _image(b) -> str | None:
    return (b.get('source_crop') or {}).get('path')


def excerpt(n: dict) -> str | None:
    """The source crop that must travel WITH machine text that is not settled (display_crop: uncertain symbols,
    engine conflicts, unverified tables, chemical equations): every reader output shows the original next to it."""
    b = n['blocks'][0] if n.get('blocks') else None
    if b and b.get('display_crop') and b['chosen']['type'] in ('text', 'latex') and n['t'] in ('para', 'equation', 'figure', 'heading'):
        return _image(b)
    return None


def nodes(c: dict, pages: set | None = None, options: dict | None = None) -> list[dict]:
    opt = options or {}
    gone = excluded_blocks(c.get('entities') or [], set(opt.get('exclude') or ()))
    omitted = {b['id'] for b in c['blocks'] if in_output(b) and not in_reader_output(b)}
    exc = {x['id']: x for x in c.get('excursus') or []}
    gone |= {b['id'] for b in c['blocks'] if exc.get(b.get('excursus'), {}).get('placement') == 'remove'}
    blocks = [b for b in c['blocks'] if in_reader_output(b) and b.get('flow') != 'furniture'
              and (pages is None or b['page'] in pages) and b['id'] not in gone
              and b['relations'].get('caption_for') not in gone and b['relations'].get('caption_for') not in omitted]
    blocks = _parts_together(blocks, exc)
    by_id = {b['id']: b for b in blocks}
    # a chapter's label («CHAPTER 4», pipeline.openers) is read as part of its title: one heading
    labels = {b['opener_for']: b for b in blocks if b.get('opener_for') in by_id and chosen_text(b).strip()}
    if labels:
        blocks = [b for b in blocks if b['id'] not in {x['id'] for x in labels.values()}]
        by_id = {b['id']: b for b in blocks}
    # a continuation is one link, recorded on both segments; a link known on one side only (a page rebuilt alone
    # since) still joins the paragraph — the text must read on as the book does
    nxt = {b['id']: b['relations']['continues_in'] for b in blocks if b['relations'].get('continues_in') in by_id}
    nxt.update({b['relations']['continues_from']: b['id'] for b in blocks
                if b['relations'].get('continues_from') in by_id and b['relations']['continues_from'] not in nxt})
    prv = {v: k for k, v in nxt.items()}
    pos = {b['id']: i for i, b in enumerate(blocks)}
    boxes = _boxes(c, pos, blocks)
    starts, ends = {}, {}
    for g in boxes:
        starts.setdefault(g['first'], []).append(g)
        ends.setdefault(g['last'], []).append(g)
    for x in exc.values():                               # an excursus box encloses the groups inside it
        if x.get('root') in exc:
            continue                                     # a later part: inside its first part's box
        mem = [m for xid in [x['id']] + [p for p in x.get('parts') or [] if p in exc]
               for m in exc[xid].get('members') or [] if m in pos]
        mem.sort(key=pos.get)
        if mem:
            box = {'first': mem[0], 'last': mem[-1], 'type': 'excursus', 'name': x.get('name') or '', 'figure': False,
                   'captions': [], 'excursus': x}
            starts.setdefault(mem[0], []).insert(0, box)
            ends.setdefault(mem[-1], []).append(box)
    out, done = [], set()
    group_caps = {cid for g in boxes for cid in g['captions'] if cid in by_id}   # rendered at the end of their group

    def emit(b):
        if b['id'] in done:
            return
        for g in starts.get(b['id'], []):
            out.append({'t': 'box_start', 'type': g['type'], 'name': g['name'], 'figure': g['figure'], 'blocks': [],
                        **({'excursus': g['excursus']['id'], 'excursus_type': g['excursus']['type'],
                            'placement': g['excursus']['placement']} if g.get('excursus') else {})})
        done.add(b['id'])
        if b['id'] in group_caps:
            pass                                          # the caption of a whole group: rendered at its end
        elif b['kind'] == 'caption' and b['relations'].get('caption_for') in by_id:
            pass                                          # rendered inside its figure
        elif b['id'] in nxt and (b['id'] not in prv or _equation_between(by_id.get(prv[b['id']]), b)):
            chain = [b]
            while (n2 := by_id.get(nxt.get(chain[-1]['id']))) and n2['id'] not in done \
                    and not _equation_between(chain[-1], n2):
                chain.append(n2)
            texts = [chosen_text(x) for x in chain]
            if all(texts):
                out.append({'t': 'para', 'text': join_texts(texts, 'paragraph', linked=True), 'blocks': chain})
                done.update(x['id'] for x in chain)
                first, last = pos[chain[0]['id']], pos[chain[-1]['id']]
                for mid in blocks[first + 1:last]:        # what interrupted the paragraph follows it
                    emit(mid)
                for x in chain[1:]:
                    _close(x)
            else:
                out.append(_node(b, by_id))
        else:
            out.append(_node(b, by_id))
        _close(b)

    def _equation_between(a, z) -> bool:
        """A display formula lies between two parts of a paragraph: the sentence runs THROUGH it («…is given by
        $$…$$ where x is…»), so the parts are not joined around it — formula and text stay in the book's order (an
        equation is part of the text, never an insert moved out of the way)."""
        if a is None or a['id'] not in pos or z['id'] not in pos:
            return False
        return any(_is_equation(m) and m.get('excursus') == a.get('excursus')
                   for m in blocks[pos[a['id']] + 1:pos[z['id']]])

    def _close(b):
        for g in ends.get(b['id'], []):
            caps = [by_id[c] for c in g['captions'] if c in by_id]
            if caps:
                out.append({'t': 'group_caption', 'figure': g['figure'], 'blocks': caps,
                            'captions': [{'text': chosen_text(x), 'role': x.get('caption_role') or 'text',
                                          'label': x.get('caption_label')} for x in caps if chosen_text(x)],
                            'caption_images': [_image(x) for x in caps if not chosen_text(x) and _image(x)]})
                done.update(x['id'] for x in caps)
            out.append({'t': 'box_end', 'type': g['type'], 'figure': g['figure'], 'blocks': [],
                        **({'excursus': g['excursus']['id']} if g.get('excursus') else {})})

    for b in blocks:
        emit(b)
    for n in out:
        lab = labels.get(n['blocks'][0]['id']) if n and n['t'] == 'heading' and n.get('blocks') else None
        if lab is not None:
            n['text'] = f"{unspace(re.sub(r'[*_#`]', '', chosen_text(lab)))} · {n['text']}"
            n['blocks'] = [lab] + n['blocks']
    out = _place_excursus(_mark_inserts([n for n in out if n]), int(opt.get('unit_level') or 1))
    move = set(opt.get('move') or ())
    return _move_to_unit_end(out, move, opt.get('images', 'keep'), int(opt.get('unit_level') or 1), c) if move else out


def _is_equation(b) -> bool:
    """A display formula of the text (not one the reviewer or the layout made a captioned figure)."""
    return (b['kind'] in EQUATION_KINDS or b['chosen'].get('type') == 'latex') and not b['relations'].get('captions')


def _parts_together(blocks: list[dict], exc: dict) -> list[dict]:
    """The later parts of an excursus (pipeline.excursus: course text interrupted it, it resumes further on) read
    right after its first part: their segments are moved there, so the excursus is one stretch (one box, its
    sentences joined across the interruption) and the course text that lay between follows it."""
    roots = {xid: x for xid, x in exc.items() if x.get('parts')}
    if not roots:
        return blocks
    move = {}
    for r in roots.values():
        for xid in r['parts']:
            for m in (exc.get(xid) or {}).get('members') or ():
                move[m] = r['id']
    present = {b['id'] for b in blocks}
    anchor = {}                                          # root -> its last member present here (parts follow it)
    for r in roots.values():
        mem = [m for m in r.get('members') or () if m in present]
        if mem:
            anchor[r['id']] = mem[-1]
    tail = {rid: [] for rid in anchor}
    for b in blocks:
        rid = move.get(b['id'])
        if rid in tail:
            tail[rid].append(b)
    out = []
    for b in blocks:
        if move.get(b['id']) in tail:
            continue
        out.append(b)
        for rid, last in anchor.items():
            if b['id'] == last:
                out.extend(tail[rid])
    return out


def _insert_text(n: dict) -> bool:
    """A node made only of TEXT the layout marked as intercalated (flow 'insert': a side box, a definition box —
    «Ένα γραμμομόριο (mole) ισούται με…»), outside any excursus. Figures, tables and equations are not: they keep
    their place (a figure follows the paragraph it interrupts, an equation is part of the text)."""
    bl = n.get('blocks') or []
    return n['t'] in ('para', 'heading') and bool(bl) and all(
        b.get('flow') == 'insert' and b['kind'] in ('paragraph', 'list_item', 'heading') and not b.get('excursus')
        for b in bl)


def _insert_table(n: dict) -> bool:
    """A TABLE (with its captions) placed into the text as an insert (its default; pipeline.flow), outside any
    excursus: it goes to the end of the chapter like intercalated text (user, 2026-12-07). A table the reviewer set
    to «Κείμενο» (flow main) keeps its place."""
    bl = n.get('blocks') or []
    return n['t'] == 'figure' and n.get('kind') == 'table' and bool(bl) and bl[0].get('flow') == 'insert' \
        and not bl[0].get('excursus')


def _insert_node(n: dict) -> bool:
    return _insert_text(n) or _insert_table(n)


def _anchor(n: dict) -> bool:
    """What makes a run of inserts a span of its own (a heading alone is not one)."""
    return n['t'] == 'para' or _insert_table(n)


def _mark_inserts(nodes_: list[dict]) -> list[dict]:
    """Intercalated text (_insert_text) and tables (_insert_table) never interrupt the course text: every run of
    them (consecutive insert nodes, at least one a paragraph or a table), or a box holding nothing else, becomes a
    span placed at the END OF THE CHAPTER by _place_excursus, in book order, inside an <aside>-like box. It does not
    depend on the course paragraph around it being joined: the insert moves either way."""
    out, i, k = [], 0, 0
    while i < len(nodes_):
        n = nodes_[i]
        if n['t'] == 'box_start':                         # a box keeps its content: it moves whole, or not at all
            j, depth = i + 1, 1
            while j < len(nodes_) and depth:
                depth += {'box_start': 1, 'box_end': -1}.get(nodes_[j]['t'], 0)
                j += 1
            inner = [m for m in nodes_[i + 1:j - 1] if m['t'] not in ('box_start', 'box_end', 'group_caption')]
            if depth == 0 and not n.get('excursus') and inner and all(_insert_node(m) for m in inner) \
                    and any(_anchor(m) for m in inner) and (not n.get('figure') or any(_insert_table(m) for m in inner)):
                k += 1
                out.append({**n, 'placement': 'chapter_end', 'span': f'ins{k}'})
                out.extend(nodes_[i + 1:j - 1])
                out.append({**nodes_[j - 1], 'span': f'ins{k}'})
            else:
                out.extend(nodes_[i:j])
            i = j
            continue
        if _insert_node(n):
            j = i
            while j < len(nodes_) and _insert_node(nodes_[j]):
                j += 1
            run = nodes_[i:j]
            if any(_anchor(m) for m in run):
                k += 1
                out.append({'t': 'box_start', 'type': 'insert', 'name': '', 'figure': False, 'blocks': [],
                            'placement': 'chapter_end', 'span': f'ins{k}'})
                out.extend(run)
                out.append({'t': 'box_end', 'type': 'insert', 'figure': False, 'blocks': [], 'span': f'ins{k}'})
            else:
                out.extend(run)
            i = j
            continue
        out.append(n)
        i += 1
    return out


def _place_excursus(nodes_: list[dict], level: int) -> list[dict]:
    """An excursus never interrupts the course text (pipeline.excursus): its box goes, by the reviewer's choice,
    to the end of its SECTION ('inplace': right before the next title of the book, like a picture's caption), to the
    end of its chapter ('chapter_end': before the next heading of level <= `level`), or after everything
    ('book_end'), in book order. A box's own titles (labels of examples, questions) are not section titles.
    Intercalated text and tables (_mark_inserts: spans with a 'span' id) go to the end of their chapter the same way."""
    out, book_end, chapter, section, span = [], [], [], [], None
    for n in nodes_:
        if span is not None:
            span['nodes'].append(n)
            if n['t'] == 'box_end' and (n.get('span') or n.get('excursus')) == span['id']:
                {'book_end': book_end, 'chapter_end': chapter}.get(span['placement'], section).extend(span['nodes'])
                span = None
            continue
        if n['t'] == 'box_start' and n.get('placement') in ('inplace', 'chapter_end', 'book_end'):
            span = {'id': n.get('span') or n['excursus'], 'placement': n['placement'], 'nodes': [n]}
            continue
        if n['t'] == 'heading' and not n.get('generated') and not _box_label(n):
            out.extend(section)
            section = []
            if n.get('level', 9) <= level:
                out.extend(chapter)
                chapter = []
        out.append(n)
    if span is not None:                                  # unterminated (filtered end): keep it where it is
        out.extend(span['nodes'])
    return out + section + chapter + book_end


BOX_LABEL_SOURCES = {'labelled_element', 'box_heading'}      # pipeline.sections: titles of boxes, not of sections


def _box_label(n: dict) -> bool:
    return any(b.get('heading_level_source') in BOX_LABEL_SOURCES for b in n.get('blocks') or ())


def _entity_routes(ents: list[dict], move: set) -> dict[str, str]:
    """block id -> selection that moves it. Placement criteria ('<type>@margin', '*@margin', margin notes) are
    geometric, so detected entities qualify; a whole type anywhere is a classification: verified entities only."""
    route = {}
    for e in ents:
        margin = e['placement'] == 'margin'
        fam = family_of(e['type'])
        cands = [(f"{e['type']}@{e['placement']}", margin), (f"family:{fam}@{e['placement']}", margin), ('*@margin', margin),
                 (e['type'], e['type'] == 'sidenote'), (f'family:{fam}', False)]
        for sel, by_placement in cands:
            if sel in move and sel != 'figures' and (by_placement or e.get('verified')):
                for m in e['members']:
                    route.setdefault(m, sel)
                break
    return route


def _move_to_unit_end(nodes_: list[dict], move: set, images: str, level: int, c: dict) -> list[dict]:
    """Selected kinds of content leave the text flow and are placed, grouped by kind, at the end of each unit
    (closed by a heading of level <= `level`):
      'figures'           captioned visual elements with ALL their caption parts (entities.is_captioned_visual);
                          images='drop' keeps the captions only
      '<type>@margin', '*@margin', 'sidenote'
                          entities in the margin (placement is geometric: detected entities qualify), whole
      '<type>'            a type anywhere: VERIFIED entities of that type only (classification needs the reviewer)
    Equations, tables and untranscribed text never move unless the reviewer verified them as a selected entity."""
    lang = language(c)
    ents = c.get('entities') or []
    etype = {m: e['type'] for e in ents if e['granularity'] == 'block' for m in e['members'][:1]}
    etype.update({e['members'][0]: e['type'] for e in ents if e['granularity'] == 'human'})   # the reviewer's type wins
    route = _entity_routes(ents, move)
    by_id = {b['id']: b for b in c['blocks']}
    for g in c.get('groups') or []:                     # a group moves WHOLE or not at all (never half an example)
        cats = {route[m] for m in g['members'] if m in route}
        if len(cats) == 1:
            cat = cats.pop()
            for m in g['members']:
                route.setdefault(m, cat)

    grouped = {m for g in c.get('groups') or [] if len(g['members']) >= 2 for m in g['members']}

    def category(n) -> str | None:
        b = n['blocks'][0] if n['blocks'] else None
        if b is None:
            return None
        if n['t'] == 'figure' and 'figures' in move and b['id'] not in route and b['id'] not in grouped:
            # (a picture inside an example/exercise group stays with it unless the whole group moves)
            caps = [by_id[x] for x in b['relations'].get('captions', []) if x in by_id]
            if is_captioned_visual(b, etype.get(b['id']), caps):
                return 'figures'
        return route.get(b['id'])

    def title(cat) -> str:
        if cat == 'figures':
            return LABELS[lang]['figures']
        if cat == '*@margin':
            return 'Περιθώριο' if lang == 'el' else 'Margin'
        return entity_label(cat.split('@')[0], lang)

    out, pending, order = [], {}, []
    box_route = None

    def push(cat, n):
        if cat not in pending:
            pending[cat] = []
            order.append(cat)
        pending[cat].append(n)

    def flush():
        for cat in order:
            out.append({'t': 'heading', 'level': min(level + 1, 6), 'text': title(cat), 'generated': True, 'blocks': []})
            out.extend(pending[cat])
        pending.clear()
        order.clear()
    for i, n in enumerate(nodes_):
        if n['t'] == 'heading' and n['level'] <= level and box_route is None:
            flush()
        if n['t'] == 'box_start':                         # a box moves as a whole with its first member
            nxt = next((m for m in nodes_[i + 1:] if m['blocks']), None)
            box_route = category(nxt) if nxt else None
            (push(box_route, n) if box_route else out.append(n))
            continue
        if n['t'] == 'box_end':
            (push(box_route, n) if box_route else out.append(n))
            box_route = None
            continue
        cat = box_route or category(n)
        if cat:
            if cat == 'figures' and images == 'drop' and n['t'] == 'figure':
                n = {**n, 'image': None}
            push(cat, n)
        else:
            out.append(n)
    flush()
    return out


def _node(b, by_id) -> dict | None:
    ch = b['chosen']
    caps = [by_id[cid] for cid in b['relations'].get('captions', []) if cid in by_id]
    if b['kind'] == 'heading' and ch['type'] == 'text' and b.get('toc_entry'):    # a contents entry: text, not a section
        return {'t': 'para', 'text': chosen_text(b), 'blocks': [b]}
    if b['kind'] == 'heading' and ch['type'] == 'text':
        return {'t': 'heading', 'level': b.get('heading_level') or 1, 'text': re.sub(r'^#+\s*', '', chosen_text(b)), 'blocks': [b]}
    if b['kind'] in FIGURE_KINDS or b['kind'] in CAPTIONABLE_KINDS or caps or b['kind'] == 'caption':
        body = None
        if ch['type'] == 'latex':
            body = {'latex': ch['latex']}
        elif ch['type'] == 'text' and b['kind'] != 'caption':
            body = {'text': chosen_text(b)}
            if b['kind'] == 'table' and (lst := tables.as_list(b, body['text'])):   # a table read as a list
                body = {'text': tables.markdown(lst), 'items': lst['items'], 'list': lst}
        cap_blocks = caps if b['kind'] != 'caption' else [b]
        return {'t': 'figure', 'kind': 'table' if b['kind'] == 'table' else 'figure',
                'image': None if body or b['kind'] == 'caption' else _image(b), 'body': body,
                'captions': [{'text': chosen_text(x), 'role': x.get('caption_role') or 'text', 'label': x.get('caption_label')}
                             for x in cap_blocks if chosen_text(x)],
                # a caption without usable text (image-only, unreadable, withheld) keeps its crop: never lost
                'caption_images': [_image(x) for x in cap_blocks if not chosen_text(x) and _image(x)],
                'blocks': [b] + (caps if b['kind'] != 'caption' else [])}
    if ch['type'] == 'latex':
        return {'t': 'equation', 'latex': ch['latex'], 'blocks': [b]}
    if ch['type'] == 'text' and chosen_text(b):
        return {'t': 'para', 'text': chosen_text(b), 'blocks': [b]}
    if _image(b):
        return {'t': 'image', 'image': _image(b), 'blocks': [b]}
    return None


def _boxes(c, pos, flow_blocks) -> list[dict]:
    """Non-overlapping, contiguous boxed elements (groups) in reading order; nested, crossing or broken groups are
    not boxed (broken ones are reported by the document stage)."""
    out, end, ids = [], -1, list(pos)
    cands, kinds = [], {b['id']: b['kind'] for b in flow_blocks}
    for g in c.get('groups', []):
        idx = sorted(pos[m] for m in g['members'] if m in pos)
        if len(idx) >= 2:
            cands.append((idx[0], idx[-1], g))
    for a, z, g in sorted(cands, key=lambda x: (x[0], -x[1])):
        if a <= end or gaps(g['members'], flow_blocks):
            continue
        figure = is_figure_group(g, kinds)
        out.append({'first': ids[a], 'last': ids[z], 'type': g['type'], 'name': g.get('name') or '', 'id': g.get('id'),
                    'figure': figure, 'captions': list(g.get('captions') or [])})
        end = z
    return out
