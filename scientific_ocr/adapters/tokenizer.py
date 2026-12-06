"""Token counter of the embedding model the chunks are made for: a Hugging Face `tokenizer.json`, read offline
(the `tokenizers` library; nothing is downloaded). pipeline.rag uses it to size chunks in that model's tokens."""
from __future__ import annotations

import functools
from pathlib import Path


class TokenizerUnavailable(ValueError):
    pass


@functools.lru_cache(maxsize=4)
def _load(path: str, mtime_ns: int):
    try:
        from tokenizers import Tokenizer
    except ImportError as exc:                       # the app's environment ships it; a bare one may not
        raise TokenizerUnavailable(f'the tokenizers library is not installed: {exc}')
    try:
        return Tokenizer.from_file(path)
    except Exception as exc:
        raise TokenizerUnavailable(f'not a tokenizer.json: {exc}')


def counter(path: str):
    """(count(text) -> tokens, label) for a tokenizer.json (a file, or a folder holding one). Special tokens the
    model adds (e.g. [CLS] [SEP]) are counted too: they take room in the model's limit."""
    p = Path(path).expanduser()
    if p.is_dir():
        p = p / 'tokenizer.json'
    if not p.is_file():
        raise TokenizerUnavailable(f'no tokenizer.json at {path}')
    tok = _load(str(p.resolve()), p.stat().st_mtime_ns)
    return (lambda text: len(tok.encode(text).ids)), str(p)
