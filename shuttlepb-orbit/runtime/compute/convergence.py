# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Bounded verified append-only convergence; no solver or graph schema changes."""
import json
import os
import tempfile
from pathlib import Path
from engine import canonical, req, sha
from native_bridge import MAX_FILE, MAX_RECORDS, descriptors, verify_portable

MAX_INPUTS = 8
MAX_INPUT_BYTES = 128 * 1024 * 1024


def checked_rows(file, stage, index, remaining):
    # Verify and parse the same private snapshot, never the mutable source twice.
    with Path(file).open('rb') as src:
        raw = src.read(min(MAX_FILE, remaining) + 1)
    req(len(raw) <= min(MAX_FILE, remaining), 'Input byte budget exceeded', 'SIZE_LIMIT')
    copy = stage / f'input-{index}.jsonl'
    copy.write_bytes(raw)
    verify_portable(copy)
    return raw, [json.loads(line) for line in raw.splitlines()]


def merge_journals(base, incoming, out):
    """Keep base bytes exactly; append unique verified records in deterministic
    dependency order. Deduplicate assets across inputs. No existing output overwrite.
    Input order does not affect the result for a fixed base."""
    out = Path(out)
    req(not out.exists(), 'Output already exists', 'STORE_ERROR')
    req(1 <= len(incoming) <= MAX_INPUTS, 'Expected 1..8 incoming journals', 'SIZE_LIMIT')
    with tempfile.TemporaryDirectory(prefix='.compute-merge-', dir=out.parent) as tmp:
        stage = Path(tmp)
        prefix, rows = checked_rows(base, stage, 0, MAX_INPUT_BYTES)
        used = len(prefix)
        seen = {r['record']['id']: r['record'] for r in rows}
        emitted = {a['digest'] for r in rows for a in r['assets']}
        pending = {}
        assets = {}
        duplicate = 0
        for i, file in enumerate(incoming, 1):
            raw, extra = checked_rows(file, stage, i, MAX_INPUT_BYTES - used)
            used += len(raw)
            for row in extra:
                r = row['record']
                cid = r['id']
                prior = seen.get(cid, pending.get(cid))
                if prior is not None:
                    req(prior == r, 'Conflicting capability identity', 'VERIFY_FAILED')
                    duplicate += 1
                else:
                    pending[cid] = r
                for a in row['assets']:
                    h = a['digest']
                    if h in assets:
                        req(assets[h] == a, 'Conflicting asset identity', 'VERIFY_FAILED')
                    elif h not in emitted:
                        assets[h] = a
            req(len(seen) + len(pending) <= MAX_RECORDS, 'Merged journal exceeds capability limit', 'SIZE_LIMIT')
        target = stage / 'merged.jsonl'
        size = len(prefix)
        added = []
        with target.open('wb') as f:
            f.write(prefix)
            while pending:
                ready = sorted(cid for cid, r in pending.items() if all(d in seen for d in r['body']['depends_on']))
                req(ready, 'Missing dependency or cycle', 'VERIFY_FAILED')
                for cid in ready:
                    r = pending.pop(cid)
                    refs = sorted({d['digest'] for d in descriptors(r)} - emitted)
                    req(all(h in assets for h in refs), 'Missing referenced asset', 'VERIFY_FAILED')
                    line = (canonical({'version': 'compute-capability-v2', 'record': r,
                                       'assets': [assets[h] for h in refs]}) + '\n').encode('ascii')
                    size += len(line)
                    req(size <= MAX_FILE, 'Merged journal exceeds native byte limit', 'SIZE_LIMIT')
                    f.write(line)
                    emitted.update(refs)
                    seen[cid] = r
                    added.append(cid)
            f.flush()
            os.fsync(f.fileno())
        result = verify_portable(target)
        # Exclusive atomic destination creation, never replace an unrelated file.
        os.link(target, out)
        return {'base_capabilities': len(rows), 'added': len(added),
                'duplicate_records': duplicate, 'capability_ids_added': added,
                'bytes': size, 'counts': result['counts'], 'head': result['head'],
                'noop': not added}


def find_journals(files, *, kind=None, model_hash=None, domain=None):
    """Verified metadata lookup across bounded journals. Model hash is canonical
    normalized model identity, not mathematical equivalence. Context labels untrusted."""
    req(1 <= len(files) <= MAX_INPUTS, 'Expected 1..8 journals', 'SIZE_LIMIT')
    used = 0
    matches = {}
    with tempfile.TemporaryDirectory(prefix='compute-find-') as tmp:
        for i, file in enumerate(files):
            raw, rows = checked_rows(file, Path(tmp), i, MAX_INPUT_BYTES - used)
            used += len(raw)
            for row in rows:
                rec = row['record']; body = rec['body']; data = body['data']
                mh = sha(data['model']) if 'model' in data else None
                if kind and body['kind'] != kind: continue
                if model_hash and mh != model_hash: continue
                if domain and not any(r['domain'] == domain for r in body['context_refs']): continue
                entry = matches.setdefault(rec['id'], {'capability_id': rec['id'], 'kind': body['kind'],
                    'model_hash': mh, 'depends_on': body['depends_on'], 'context_refs': body['context_refs'],
                    'representation': data.get('representation'), 'verification': 'numeric_sample_checked'
                    if body['kind'] == 'rotation_family' else 'exact_verified', 'sources': []})
                entry['sources'].append(i)
    return {'matches': [matches[k] for k in sorted(matches)], 'context_refs_verified': False}
