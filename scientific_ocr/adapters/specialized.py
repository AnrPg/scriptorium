"""Adapter for specialised models (UniMERNet, MolScribe, RxnScribe), each in its own venv as a subprocess.

Implements ports.SpecializedRunner. Results are cached by crop SHA-256 (content-addressed) as each one comes;
only successful inference is cached, so failures are retried next time. Outputs are candidates, never content.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from pathlib import Path

from .. import config
from ..core import joblog

MODEL_IDS = {e: config.CKPT[e].name for e in ('unimernet', 'molscribe', 'rxnscribe')}   # checkpoint = version
COMMANDS = {
    'unimernet': lambda ocr: [config.PY['unimernet'], config.ENGINES_DIR / 'unimernet_infer.py',
                              '--model-dir', config.CKPT['unimernet']],
    'molscribe': lambda ocr: [config.PY['chem'], config.ENGINES_DIR / 'chem_infer.py', '--engine', 'molscribe',
                              '--ckpt', config.CKPT['molscribe']],
    'rxnscribe': lambda ocr: [config.PY['chem'], config.ENGINES_DIR / 'chem_infer.py', '--engine', 'rxnscribe',
                              '--ckpt', config.CKPT['rxnscribe'], '--molscribe-ckpt', config.CKPT['molscribe']]
                             + (['--ocr', '--ocr-dir', config.CKPT['easyocr']] if ocr else []),
}


def _cache_dir(out: Path, engine: str) -> Path:
    d = out / 'raw' / 'specialized' / engine
    d.mkdir(parents=True, exist_ok=True)
    return d


IDLE_LIMIT = 900            # seconds without a new result (or the model loading) before a batch is stopped
POLL = 2.0


def run(engine: str, jobs: list[dict], out: Path, allow_inference: bool, log=print, progress=None) -> dict:
    """jobs: [{'id': block_id, 'image': abs_path, 'sha256': crop_sha}] -> {block_id: result}.
    The model writes each result as it goes (<results>.partial.jsonl); each one is cached AT ONCE, so a batch of
    thousands of crops shows its progress (progress(done, total)) and, if stopped, keeps what it did. A batch is
    stopped only when it makes no progress for IDLE_LIMIT seconds — never for its length."""
    ocr = engine == 'rxnscribe' and (config.CKPT['easyocr'] / 'english_g2.pth').exists()
    cache = _cache_dir(out, engine + ('-ocr' if ocr else ''))   # OCR changes outputs -> separate cache
    results, todo = {}, []
    for j in jobs:
        f = cache / f'{j["sha256"][:24]}.json'
        if f.exists():
            results[j['id']] = {'model': MODEL_IDS[engine], **json.loads(f.read_text()), 'cached': True,
                                'raw_file': str(f.relative_to(out))}
        else:
            todo.append(j)
    if todo and not allow_inference:
        for j in todo:
            results[j['id']] = {'status': 'NOT_RUN', 'error': 'render-only mode: no cached result'}
        return results
    if not todo:
        return results
    run_id = f'{os.getpid()}-{uuid.uuid4().hex[:8]}'          # a page preview and a full build may run at once
    inp, res = cache / f'_jobs.{run_id}.json', cache / f'_results.{run_id}.json'
    part = Path(str(res) + '.partial.jsonl')
    errf = cache / f'_stderr.{run_id}.log'
    inp.write_text(json.dumps(todo))
    cmd = [str(c) for c in COMMANDS[engine](ocr)] + ['--input', str(inp), '--output', str(res)]
    log(f'[{engine}] {len(todo)} crops: {" ".join(cmd)}')
    log(joblog.fact('models', engine=engine, crops=len(todo)))
    by_id = {j['id']: j for j in todo}
    got: dict[str, dict] = {}
    report = progress or (lambda done, total, **d: None)

    def store(r: dict) -> None:
        j = by_id.get(r.get('id'))
        if j is None or j['id'] in got:
            return
        r = {**r, 'engine': engine, 'command': ' '.join(cmd), 'crop_sha256': j['sha256'], 'model': MODEL_IDS[engine]}
        got[j['id']] = r
        if r.get('status') == 'OK':          # only successful inference is cached (atomically)
            dest = cache / f'{j["sha256"][:24]}.json'
            tmp = dest.with_name(f'{dest.name}.{run_id}.tmp')
            tmp.write_text(json.dumps(r, ensure_ascii=False, indent=2))
            os.replace(tmp, dest)

    def read_partial(pos: int) -> int:
        if not part.exists():
            return pos
        with open(part, encoding='utf-8') as f:
            f.seek(pos)
            while (line := f.readline()).endswith('\n'):
                try:
                    store(json.loads(line))
                except ValueError:
                    pass
                pos = f.tell()
        return pos

    err = None
    try:
        with open(errf, 'w') as ef:
            p = subprocess.Popen(cmd, stdout=ef, stderr=subprocess.STDOUT, env=config.subprocess_env())
            pos, last, seen = 0, time.time(), 0
            report(0, len(todo), engine=engine)
            while p.poll() is None:
                time.sleep(POLL)
                pos = read_partial(pos)
                if len(got) != seen:
                    seen, last = len(got), time.time()
                    report(seen, len(todo), engine=engine)
                elif time.time() - last > IDLE_LIMIT:
                    p.kill()
                    p.wait()
                    err = f'stopped: no result for {IDLE_LIMIT} s ({len(got)}/{len(todo)} done)'
                    break
            read_partial(pos)
        stderr = errf.read_text(errors='replace')
        (cache / '_last_run.log').write_text(f'$ {" ".join(cmd)}\nexit {p.returncode}\n{stderr[-20000:]}')
        if res.exists():
            for r in json.loads(res.read_text()):
                store(r)
        if err is None and p.returncode != 0:
            err = f'exit {p.returncode}: {stderr[-1500:]}'
    except Exception as exc:  # recorded, never hidden
        err = f'{type(exc).__name__}: {exc}'
    finally:
        for f in (inp, res, part, errf):
            f.unlink(missing_ok=True)
    for j in todo:
        r = got.get(j['id']) or {'status': 'FAILED', 'error': err or 'no result returned', 'engine': engine,
                                  'command': ' '.join(cmd), 'crop_sha256': j['sha256'], 'model': MODEL_IDS[engine]}
        if r.get('status') != 'OK':
            log(f'[{engine}] {j["id"]}: {r.get("status")} {str(r.get("error"))[:300]}')
        cached = cache / f'{j["sha256"][:24]}.json'
        results[j['id']] = {**r, 'cached': False, 'raw_file': str(cached.relative_to(out)) if cached.exists() else None}
    if err:
        log(f'[{engine}] {err}')
    return results
