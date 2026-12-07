"""Stage (before furniture): CHAPTER OPENERS — the numbered label printed above a chapter's title.

A chapter often opens with a band or a line of its own: «CHAPTER 4», «ΚΕΦΑΛΑΙΟ 5», «Unit 2», often letter-spaced
(«C H A P T E R 4»), in a coloured band above the title. Engines label it a page header (Marker), read it in pieces
(Docling: «CHAPTER» + «4») or not at all, so on its own it looks like a running head: same place on every opener,
same words with the number masked. It is not furniture and not an insert: it is the LABEL OF THE TITLE that follows.

Detection (evidence, never one word list alone):
  form      a short label: one to three words and a number (arabic or roman), letter-spacing collapsed;
  place     it comes before the first heading of its page, with nothing but furniture or other labels between;
  wording   its words are a known chapter word (sections.CHAPTER_LABEL lexicon)           -> hint 'chapter_label'
  sequence  the same words occur as a label on other pages with DIFFERENT numbers (a running head repeats the
            same number on the pages of its chapter; openers count chapters)             -> hint 'chapter_sequence'
  not       words that label this book's captions («Figure», «Πίνακας»: measured on the book, caption_words)
A label with neither wording nor sequence is left alone. The title gets the hints (pipeline.sections: two
independent kinds -> applied as level 1; one -> a proposal). The label segment gets `opener_for` (= the title's
id): it is never furniture (pipeline.furniture), never a section of its own (pipeline.sections), and the outputs
read it as part of the title («CHAPTER 4 · Human Genetic Diversity»; pipeline.reading). The title it labels is
not furniture either. Every link is a document fix the reviewer can dismiss (key doc:opener:<label id>).
"""
from __future__ import annotations

import re
from collections import defaultdict

from ..core.model import chosen_text
from ..core.text import unspace
from .captions import caption_label
from .sections import CHAPTER_LABEL, contents_pages_of, strip_marks_lower
from .structure import key as skey

_LABEL = re.compile(r'^\W*((?:[^\W\d_]+\s+){0,2}[^\W\d_]+)\s*[.:]?\s*(\d{1,3}|[ivxlc]{1,6})\W*$', re.I)
_PAGE_REF = re.compile(r'[,/…]\s*\d{1,4}\W*$')       # a title ending with its page number
MAX_BETWEEN = 2                     # furniture/labels allowed between the label and the title


def _label_text(b: dict) -> str:
    """The label as read: the chosen text, else the engines' readings (Docling reads a band in pieces)."""
    t = chosen_text(b) if b['chosen'].get('type') == 'text' else ''
    if not t.strip():
        t = ' '.join(c.get('text') or '' for c in b.get('candidates') or [] if c.get('engine') == 'docling')
    return unspace(re.sub(r'[*_#`]', '', t))


def parse(b: dict) -> tuple[str, str] | None:
    """(words, number) of a short numbered label, else None."""
    m = _LABEL.match(_label_text(b))
    if not m or b['kind'] in ('figure', 'table', 'math', 'caption'):
        return None
    return strip_marks_lower(m.group(1)), m.group(2).lower()


def caption_words(blocks: list[dict]) -> set[str]:
    """The words that label this book's captions («Figure», «Πίνακας»), measured: captions an engine LINKED to a
    figure or table. Engines also type running heads as captions («CHAPTER 2 — INTRODUCTION…»), but those are
    linked to nothing, so a word counts only when at least half of its captions are linked."""
    total, linked = defaultdict(int), defaultdict(int)
    for b in blocks:
        lab = caption_label(chosen_text(b))[0] if b['kind'] == 'caption' else None
        if lab:
            w = strip_marks_lower(lab.split()[0])
            total[w] += 1
            linked[w] += bool(b['relations'].get('caption_for')) and not b['relations'].get('inferred')
    return {w for w, n in total.items() if linked[w] >= max(1, n / 2)}


def annotate(blocks: list[dict], dismissed=frozenset()) -> list[dict]:
    """Mutates blocks (in reading order): label['opener_for'], title['chapter_opener']; returns document fixes."""
    for b in blocks:
        b.pop('opener_for', None)
        b.pop('chapter_opener', None)
    by_page = defaultdict(list)
    for b in blocks:
        by_page[b['page']].append(b)
    found = []                                         # (label, title, words, number)
    contents = contents_pages_of(blocks)               # a contents page lists chapters: no chapter opens there
    for page, bl in by_page.items():
        if page in contents:
            continue
        first = next((i for i, b in enumerate(bl) if b['kind'] == 'heading' and parse(b) is None
                      and b['chosen'].get('type') == 'text' and chosen_text(b).strip()), None)
        if first is None or _PAGE_REF.search(chosen_text(bl[first])):
            continue                                   # «Identifying the Genetic Basis…, 203»: a contents entry
        for j in range(first - 1, max(-1, first - 2 - MAX_BETWEEN), -1):
            p = parse(bl[j])
            if p:
                found.append((bl[j], bl[first], *p))
                break
            x = bl[j]
            if not (x.get('excluded') or x.get('role') in ('page_header', 'page_footer') or not chosen_text(x).strip()):
                break                                  # read content between: not the title's label (furniture and
                                                       # unread pieces — a big chapter digit Docling saw as a picture —
                                                       # do not separate them)
    found = [f for f in found if f[2].split()[0] not in caption_words(blocks)]   # «Figure» never opens a chapter
    numbers = defaultdict(set)
    for _, _, words, num in found:
        numbers[words].add(num)
    fixes = []
    for label, title, words, num in found:
        lexicon = bool(CHAPTER_LABEL.match(f'{words} {num}'))
        sequence = len(numbers[words]) >= 2
        k = skey('doc:opener', [label['id']])
        if not (lexicon or sequence) or k in dismissed:
            continue
        label['opener_for'] = title['id']
        title['chapter_opener'] = {'label': label['id'], 'text': _label_text(label), 'lexicon': lexicon,
                                   'sequence': sequence}
        ev = [x for x, ok in (('λέξη κεφαλαίου', lexicon), ('αρίθμηση σε σειρά σε άλλες σελίδες', sequence)) if ok]
        fixes.append({'key': k, 'kind': 'chapter_opener', 'rule': 'numbered label right before the first title of the page',
                      'blocks': [label['id'], title['id']], 'pages': [label['page']], 'before': None, 'after': 'label',
                      'subject': _label_text(label)[:90], 'before_el': 'κεφαλίδα/παρεμβολή',
                      'after_el': f'ετικέτα του τίτλου «{chosen_text(title)[:40]}»',
                      'explanation_el': f'«{_label_text(label)}» πριν τον πρώτο τίτλο της σελίδας: ' + ' + '.join(ev),
                      'evidence': {'lexicon': lexicon, 'sequence': sequence}})
    return fixes
