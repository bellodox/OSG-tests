# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Proof ledger: append-only, hash-chained, content-addressed claim -> formal target
-> check receipt -> review records. Operator-side; no network; no change to Compute.7
capability records or wire formats.

Every record is data. A receipt states what a checker reported; this module never
runs Lean and never upgrades a statement beyond what the ingested fields support.
Reviews are assertions by a named person, supplied by whoever appends them; they are
not authenticated here.
"""
from __future__ import annotations
import contextlib
import hashlib
import os
import re
from pathlib import Path
try:
    import fcntl
    msvcrt = None
except ImportError:  # Windows
    fcntl = None
    try:
        import msvcrt
    except ImportError:
        msvcrt = None
from engine import Fault, req, exact_keys, canonical, sha
import pl_physics as PH

PROTOCOL = 'osg-proofledger-1'
HEX = re.compile(r'[0-9a-f]{64}')
TS = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ')
KEY = re.compile(r'[a-z0-9][a-z0-9._-]{0,127}')
MAX_LINE = 1 << 20
MAX_ENTRIES = 200_000
AXIOMS_OK = ('propext', 'Classical.choice', 'Quot.sound')
HARD_GAPS = ('sorry', 'admit', 'native_decide', 'axiom')
KIND_ORDER = {'claim': 0, 'declaration_graph': 1, 'shard_plan': 1, 'target': 2,
              'check_receipt': 3, 'cert_check': 3, 'review': 4,
              'trajectory_segment': 0, 'physics_fact': 5, 'interaction_bubble': 6}
BUBBLE_OUTCOMES = ('open', 'closed_separated', 'docked', 'collided')


def _s(x, hi=256, lo=1):
    req(type(x) is str and lo <= len(x) <= hi and '\x00' not in x, 'Invalid text field')
    return x


def _h(x):
    req(type(x) is str and HEX.fullmatch(x) is not None, 'Expected 64 lowercase hex characters')
    return x


def _ts(x):
    req(type(x) is str and TS.fullmatch(x) is not None, 'Timestamp must be YYYY-MM-DDTHH:MM:SSZ')
    return x


def _n(x, lo=0, hi=10 ** 9):
    req(type(x) is int and lo <= x <= hi, 'Integer out of range')
    return x


def _names(x, hi=64):
    req(type(x) is list and len(x) <= hi, 'Expected a short list')
    out = [_s(v, 256) for v in x]
    req(len(set(out)) == len(out), 'Duplicate list entries')
    return sorted(out)


def _url(x):
    _s(x, 512)
    req(re.match(r'https?://', x) is not None, 'URL must be http(s)')
    return x


def _project(p):
    exact_keys(p, ('name', 'commit', 'toolchain'), ('mathlib_rev',))
    out = {'name': _s(p['name']), 'commit': _s(p['commit'], 64), 'toolchain': _s(p['toolchain'], 64)}
    req(re.fullmatch(r'[0-9a-f]{7,64}', out['commit']) is not None, 'Commit must be hex')
    if 'mathlib_rev' in p:
        out['mathlib_rev'] = _s(p['mathlib_rev'], 64)
    return out


def validate(kind, body):
    """Return (canonical body, required reference ids). Strict: unknown fields refused."""
    req(kind in KIND_ORDER, 'Unknown record kind')
    req(type(body) is dict, 'Body must be an object')
    if kind == 'claim':
        exact_keys(body, ('claim_key', 'version', 'statement', 'source', 'recorded_at'), ('scope',))
        req(type(body['claim_key']) is str and KEY.fullmatch(body['claim_key']) is not None, 'Bad claim key')
        src = body['source']
        exact_keys(src, ('document', 'locator'), ('url',))
        out = {'claim_key': body['claim_key'], 'version': _n(body['version'], 1, 10 ** 6),
               'statement': _s(body['statement'], 4096),
               'source': {'document': _s(src['document'], 512), 'locator': _s(src['locator'], 512)},
               'recorded_at': _ts(body['recorded_at'])}
        if 'url' in src:
            out['source']['url'] = _url(src['url'])
        if 'scope' in body:
            out['scope'] = _s(body['scope'], 1024)
        return out, []
    if kind == 'declaration_graph':
        exact_keys(body, ('root_module', 'project_name', 'project_commit', 'modules', 'lines', 'closure_digest',
                          'externals', 'gaps', 'gap_modules', 'recorded_at'), ('blob',))
        gaps = body['gaps']
        req(type(gaps) is dict and len(gaps) <= 16, 'Bad gap counts')
        gm = body['gap_modules']
        req(type(gm) is dict and set(gm) <= set(gaps), 'Bad gap module map')
        out = {'root_module': _s(body['root_module']), 'project_name': _s(body['project_name']),
               'project_commit': _s(body['project_commit'], 64), 'modules': _n(body['modules']),
               'lines': _n(body['lines']), 'closure_digest': _h(body['closure_digest']),
               'externals': _names(body['externals'], 4096),
               'gaps': {_s(k, 32): _n(v) for k, v in sorted(gaps.items())},
               'gap_modules': {_s(k, 32): _names(v, 64) for k, v in sorted(gm.items())},
               'recorded_at': _ts(body['recorded_at'])}
        if 'blob' in body:
            out['blob'] = _h(body['blob'])
        return out, []
    if kind == 'shard_plan':
        exact_keys(body, ('plan_digest', 'root_module', 'shards', 'layers', 'closure_digest', 'recorded_at'))
        return {'plan_digest': _h(body['plan_digest']), 'root_module': _s(body['root_module']),
                'shards': _n(body['shards'], 1, 4096), 'layers': _n(body['layers']),
                'closure_digest': _h(body['closure_digest']), 'recorded_at': _ts(body['recorded_at'])}, []
    if kind == 'target':
        exact_keys(body, ('claim', 'kind', 'project', 'solution_module', 'theorem', 'challenge_sha256',
                          'permitted_axioms', 'recorded_at'), ('challenge_module', 'scan', 'note', 'closure_digest'))
        req(body['kind'] == 'lean_theorem', 'Only lean_theorem targets are defined')
        out = {'claim': _h(body['claim']), 'kind': 'lean_theorem', 'project': _project(body['project']),
               'solution_module': _s(body['solution_module']), 'theorem': _s(body['theorem']),
               'challenge_sha256': _h(body['challenge_sha256']),
               'permitted_axioms': _names(body['permitted_axioms'], 16), 'recorded_at': _ts(body['recorded_at'])}
        refs = [out['claim']]
        if 'challenge_module' in body:
            out['challenge_module'] = _s(body['challenge_module'])
        if 'scan' in body and body['scan'] is not None:
            out['scan'] = _h(body['scan'])
            refs.append(out['scan'])
        if 'note' in body:
            out['note'] = _s(body['note'], 1024)
        if 'closure_digest' in body:
            out['closure_digest'] = _h(body['closure_digest'])
        return out, refs
    if kind == 'check_receipt':
        exact_keys(body, ('target', 'provenance', 'checker', 'result', 'commit', 'toolchain', 'solution_module',
                          'theorem', 'challenge_sha256', 'axioms', 'recorded_at'),
                   ('mathlib_rev', 'source', 'environment', 'closure_digest'))
        prov = body['provenance']
        req(prov in ('local_run', 'reported'), 'Provenance must be local_run or reported')
        chk = body['checker']
        exact_keys(chk, ('name', 'version'))
        req(body['result'] in ('pass', 'fail', 'error'), 'Result must be pass, fail or error')
        out = {'target': _h(body['target']), 'provenance': prov,
               'checker': {'name': _s(chk['name'], 64), 'version': _s(chk['version'], 64)},
               'result': body['result'], 'commit': _s(body['commit'], 64), 'toolchain': _s(body['toolchain'], 64),
               'solution_module': _s(body['solution_module']), 'theorem': _s(body['theorem']),
               'challenge_sha256': _h(body['challenge_sha256']), 'axioms': _names(body['axioms'], 64),
               'recorded_at': _ts(body['recorded_at'])}
        if 'mathlib_rev' in body:
            out['mathlib_rev'] = _s(body['mathlib_rev'], 64)
        if 'closure_digest' in body:
            out['closure_digest'] = _h(body['closure_digest'])
        if 'source' in body:
            exact_keys(body['source'], (), ('url', 'note'))
            out['source'] = {}
            if 'url' in body['source']:
                out['source']['url'] = _url(body['source']['url'])
            if 'note' in body['source']:
                out['source']['note'] = _s(body['source']['note'], 1024)
        if prov == 'reported':
            req('source' in out and 'url' in out['source'], 'A reported receipt must name its source URL')
        if 'environment' in body:
            env = body['environment']
            req(type(env) is dict and len(env) <= 16 and len(canonical(env)) <= 2048, 'Bad environment')
            out['environment'] = env
        return out, [out['target']]
    if kind == 'review':
        exact_keys(body, ('claim', 'reviewer', 'verdict', 'scope', 'basis', 'recorded_at'), ('source',))
        rv = body['reviewer']
        exact_keys(rv, ('name',), ('affiliation',))
        req(body['verdict'] in ('accepts', 'rejects', 'partial'), 'Bad verdict')
        req(body['basis'] in ('read_paper', 'read_lean', 'recomputed', 'other'), 'Bad basis')
        out = {'claim': _h(body['claim']), 'reviewer': {'name': _s(rv['name'], 128)},
               'verdict': body['verdict'], 'scope': _s(body['scope'], 1024), 'basis': body['basis'],
               'recorded_at': _ts(body['recorded_at'])}
        if 'affiliation' in rv:
            out['reviewer']['affiliation'] = _s(rv['affiliation'], 128)
        if 'source' in body:
            out['source'] = _url(body['source'])
        return out, [out['claim']]
    if kind == 'trajectory_segment':
        exact_keys(body, ('content', 'content_sha256', 'prev', 'recorded_at'), ('authority',))
        norm, _ = PH.normalize_segment(body['content'])
        req(_h(body['content_sha256']) == PH.segment_digest(norm), 'content_sha256 does not match the content')
        out = {'content': norm, 'content_sha256': body['content_sha256'],
               'prev': None if body['prev'] is None else _h(body['prev']), 'recorded_at': _ts(body['recorded_at'])}
        if 'authority' in body:
            out['authority'] = _s(body['authority'], 256)
        return out, ([out['prev']] if out['prev'] else [])
    if kind == 'physics_fact':
        exact_keys(body, ('fact', 'segments', 'cert_check', 'recorded_at'), ('constants_sha256', 'radius'))
        req(body['fact'] in PH.CHECKERS, 'Unknown fact kind')
        segs = body['segments']
        want = 1 if body['fact'] == 'plausibility_step' else 2
        req(type(segs) is list and len(segs) == want and len(set(segs)) == want, f'This fact needs {want} distinct segment records')
        out = {'fact': body['fact'], 'segments': [_h(x) for x in segs], 'cert_check': _h(body['cert_check']),
               'recorded_at': _ts(body['recorded_at'])}
        if body['fact'] == 'plausibility_step':
            req('constants_sha256' in body and 'radius' not in body, 'plausibility_step needs constants_sha256 and no radius')
            out['constants_sha256'] = _h(body['constants_sha256'])
        else:
            req('radius' in body and 'constants_sha256' not in body, 'segment_separation needs radius and no constants_sha256')
            out['radius'] = PH.fmt(PH.rat(body['radius'], 'radius'))
        return out, out['segments'] + [out['cert_check']]
    if kind == 'interaction_bubble':
        exact_keys(body, ('entities', 'radius', 't0', 't1', 'segments', 'outcome', 'recorded_at'), ('fact', 'closes', 'resolution'))
        ents = body['entities']
        req(type(ents) is list and len(ents) == 2 and ents[0] != ents[1], 'Two distinct entities are needed')
        req(all(type(e) is str and PH.NAME.fullmatch(e) is not None for e in ents), 'Bad entity name')
        segs = body['segments']
        req(type(segs) is list and len(segs) == 2 and len(set(segs)) == 2, 'Two distinct segment records are needed')
        req(body['outcome'] in BUBBLE_OUTCOMES, 'Bad bubble outcome')
        t0, t1 = PH.rat(body['t0'], 't0'), PH.rat(body['t1'], 't1')
        D = PH.rat(body['radius'], 'radius')
        req(t0 < t1 and D > 0, 'Need t0 < t1 and a positive radius')
        out = {'entities': sorted(ents), 'radius': PH.fmt(D), 't0': PH.fmt(t0), 't1': PH.fmt(t1),
               'segments': [_h(x) for x in segs], 'outcome': body['outcome'], 'recorded_at': _ts(body['recorded_at'])}
        refs = list(out['segments'])
        req((body['outcome'] == 'closed_separated') == ('fact' in body), 'A fact is required for closed_separated and allowed for nothing else')
        req((body['outcome'] == 'open') == ('closes' not in body), 'Only an open bubble omits closes; any other outcome closes an earlier bubble')
        if 'fact' in body:
            out['fact'] = _h(body['fact'])
            refs.append(out['fact'])
        if 'closes' in body:
            out['closes'] = _h(body['closes'])
            refs.append(out['closes'])
        if 'resolution' in body:
            out['resolution'] = _s(body['resolution'], 1024)
        return out, refs
    # cert_check
    exact_keys(body, ('cert_kind', 'input_sha256', 'outcome', 'checker_version', 'recorded_at'), ('claim',))
    out = {'cert_kind': _s(body['cert_kind'], 64), 'input_sha256': _h(body['input_sha256']),
           'checker_version': _s(body['checker_version'], 64), 'recorded_at': _ts(body['recorded_at'])}
    req(type(body['outcome']) is dict and len(canonical(body['outcome'])) <= 16384, 'Outcome too large')
    out['outcome'] = body['outcome']
    refs = []
    if 'claim' in body and body['claim'] is not None:
        out['claim'] = _h(body['claim'])
        refs.append(out['claim'])
    return out, refs


REF_KINDS = {'target': {'claim': 'claim', 'scan': 'declaration_graph'}, 'check_receipt': {'target': 'target'},
             'review': {'claim': 'claim'}, 'cert_check': {'claim': 'claim'},
             'trajectory_segment': {'prev': 'trajectory_segment'}, 'physics_fact': {'cert_check': 'cert_check'},
             'interaction_bubble': {'fact': 'physics_fact', 'closes': 'interaction_bubble'}}


def check_semantics(kind, body, by_id):
    """Checks that need the earlier records: reference kinds, a target's agreement with its scan,
    and one content per (claim_key, version). `by_id` maps record id to entry."""
    for field, want in REF_KINDS.get(kind, {}).items():
        rid = body.get(field)
        if rid is not None:
            e = by_id.get(rid)
            req(e is not None, 'Referenced record is not in the ledger', 'NOT_FOUND')
            req(e['kind'] == want, f'{field} must reference a {want} record')
    if kind in ('physics_fact', 'interaction_bubble'):
        for rid in body['segments']:
            e = by_id.get(rid)
            req(e is not None, 'Referenced record is not in the ledger', 'NOT_FOUND')
            req(e['kind'] == 'trajectory_segment', 'segments must reference trajectory_segment records')
    if kind == 'trajectory_segment':
        c = body['content']
        if body['prev'] is not None:
            pc = by_id[body['prev']]['body']['content']
            req(pc['entity'] == c['entity'], 'prev belongs to another entity')
            req(pc['t1'] == c['t0'] and pc['p1'] == c['p0'] and pc['v1'] == c['v0'] and pc['m1'] == c['m0'],
                'Segment does not continue from the end state of prev')
        for e in by_id.values():
            if e['kind'] == 'trajectory_segment' and e['body']['prev'] == body['prev'] and \
                    e['body']['content']['entity'] == c['entity'] and e['body']['content_sha256'] != body['content_sha256']:
                raise Fault('INVALID_INPUT', 'Segment chain would fork: another segment already continues from prev')
    if kind == 'physics_fact':
        cb = by_id[body['cert_check']]['body']
        segs = [by_id[x]['body'] for x in body['segments']]
        req(cb['cert_kind'] == body['fact'], 'The certificate check is of a different kind than the fact')
        out = cb['outcome']
        req(out.get('ok') is True, 'The certificate check did not succeed')
        req(out.get('bound') == [s['content_sha256'] for s in segs],
            'The certificate was not computed from exactly these segments, in this order')
        if body['fact'] == 'plausibility_step':
            req(out.get('constants_sha256') == body['constants_sha256'], 'The certificate used other vessel constants')
        else:
            req(out.get('radius') == body['radius'], 'The certificate proves another radius')
            req(segs[0]['content']['entity'] != segs[1]['content']['entity'], 'Separation needs two entities')
    if kind == 'interaction_bubble':
        segs = [by_id[x]['body'] for x in body['segments']]
        req(sorted(s['content']['entity'] for s in segs) == body['entities'], 'Segments do not belong to the bubble entities')
        if 'closes' in body:
            ob = by_id[body['closes']]['body']
            req(ob['outcome'] == 'open' and ob['entities'] == body['entities'], 'closes must reference an open bubble of the same entities')
            for e in by_id.values():
                if e['kind'] == 'interaction_bubble' and e['body'].get('closes') == body['closes'] and e['body'] != body:
                    raise Fault('INVALID_INPUT', 'That bubble is already closed')
        if 'fact' in body:
            fb = by_id[body['fact']]['body']
            req(fb['fact'] == 'segment_separation', 'closed_separated needs a segment_separation fact')
            req(PH.rat(fb['radius']) >= PH.rat(body['radius']), 'The separation fact proves a smaller radius than the bubble radius')
            req(sorted(fb['segments']) == sorted(body['segments']), 'The fact is about other segments than the bubble')
    if kind == 'target' and body.get('scan') is not None:
        sb = by_id[body['scan']]['body']
        req(sb['root_module'] == body['solution_module'], 'The scan root module differs from the solution module')
        req('closure_digest' not in body or body['closure_digest'] == sb['closure_digest'],
            'The target closure digest differs from its scan')
    if kind == 'claim':
        for e in by_id.values():
            if (e['kind'] == 'claim' and e['body']['claim_key'] == body['claim_key']
                    and e['body']['version'] == body['version']):
                raise Fault('INVALID_INPUT', 'Claim key and version are already used with different content')


def record_id(kind, body):
    return sha({'kind': kind, 'body': body})


def chain_hash(prev, rid):
    return sha({'prev': prev, 'id': rid})


def parse_axiom_report(text):
    """Parse the text of Lean's `#print axioms` for one declaration."""
    t = text.strip()
    if re.search(r"does not depend on any axioms", t):
        return []
    m = re.search(r"depends on axioms: \[([^\]]*)\]", t)
    req(m is not None, 'Unrecognized axiom report')
    return sorted(x.strip() for x in m.group(1).split(',') if x.strip())


@contextlib.contextmanager
def _locked(f, exclusive):
    """Advisory lock on the open ledger file. POSIX: flock (shared for readers). Windows:
    an exclusive lock on byte 0 for readers and writers alike (no shared mode in msvcrt).
    The Windows branch is not exercised by this release's tests."""
    if fcntl is not None:
        fcntl.flock(f, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    elif msvcrt is not None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        raise Fault('STORE_ERROR', 'No file locking available on this platform')


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.blobs = Path(str(path) + '.blobs')

    def create(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(self.path, 'xb'):
                pass
        except FileExistsError:
            raise Fault('STORE_ERROR', 'Ledger already exists')
        return {'ok': True, 'head': 'ROOT'}

    def read(self):
        """Parse and fully verify the ledger; returns the list of entries."""
        try:
            with open(self.path, 'rb') as f:
                with _locked(f, False):
                    raw = f.read()
        except FileNotFoundError:
            raise Fault('NOT_FOUND', 'Ledger does not exist')
        return self._verify(raw)

    @staticmethod
    def _verify(raw):
        import json
        entries, ids, prev, by_id = [], set(), 'ROOT', {}
        req(not raw or raw.endswith(b'\n'), 'Ledger does not end with a newline', 'STORE_ERROR')
        for n, line in enumerate(raw.split(b'\n')[:-1] if raw else []):
            req(len(line) <= MAX_LINE and len(entries) < MAX_ENTRIES, 'Ledger entry too large', 'STORE_ERROR')
            try:
                e = json.loads(line)
            except ValueError:
                raise Fault('STORE_ERROR', f'Line {n + 1} is not JSON')
            req(type(e) is dict and set(e) == {'seq', 'id', 'kind', 'body', 'prev', 'chain'}, 'Bad entry shape', 'STORE_ERROR')
            req(line.decode('ascii') == canonical(e), f'Line {n + 1} is not canonical', 'STORE_ERROR')
            body, refs = validate(e['kind'], e['body'])
            req(body == e['body'], f'Line {n + 1} body is not normalized', 'STORE_ERROR')
            req(e['seq'] == n + 1 and e['prev'] == prev, f'Line {n + 1} breaks the chain', 'STORE_ERROR')
            rid = record_id(e['kind'], body)
            req(e['id'] == rid, f'Line {n + 1} id mismatch', 'STORE_ERROR')
            req(e['chain'] == chain_hash(prev, rid), f'Line {n + 1} chain hash mismatch', 'STORE_ERROR')
            req(rid not in ids, f'Line {n + 1} duplicates a record', 'STORE_ERROR')
            req(all(r in ids for r in refs), f'Line {n + 1} references a record that is not earlier', 'STORE_ERROR')
            try:
                check_semantics(e['kind'], body, by_id)
            except Fault as err:
                raise Fault('STORE_ERROR', f'Line {n + 1}: {err.message}')
            ids.add(rid)
            by_id[rid] = e
            prev = e['chain']
            entries.append(e)
        return entries

    def head(self):
        e = self.read()
        return e[-1]['chain'] if e else 'ROOT'

    def append(self, kind, body, expected_head=None):
        """Append one record. Idempotent by content id. expected_head is a CAS guard."""
        body, refs = validate(kind, body)
        rid = record_id(kind, body)
        with open(self.path, 'ab+') as f, _locked(f, True):
            f.seek(0)
            entries = self._verify(f.read())
            head = entries[-1]['chain'] if entries else 'ROOT'
            if any(e['id'] == rid for e in entries):
                return {'ok': True, 'noop': True, 'id': rid, 'head': head}
            if expected_head is not None:
                req(expected_head == head, 'Ledger head changed; review and retry', 'STALE_HEAD')
            have = {e['id']: e for e in entries}
            req(all(r in have for r in refs), 'Referenced record is not in the ledger', 'NOT_FOUND')
            check_semantics(kind, body, have)
            e = {'seq': len(entries) + 1, 'id': rid, 'kind': kind, 'body': body, 'prev': head,
                 'chain': chain_hash(head, rid)}
            line = (canonical(e) + '\n').encode('ascii')
            req(len(line) <= MAX_LINE, 'Record too large', 'SIZE_LIMIT')
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
            return {'ok': True, 'noop': False, 'id': rid, 'seq': e['seq'], 'head': e['chain']}

    # ---- blob store (content-addressed side files for large payloads) ----
    def put_blob(self, data: bytes):
        d = hashlib.sha256(data).hexdigest()
        self.blobs.mkdir(parents=True, exist_ok=True)
        p = self.blobs / d
        if not p.exists():
            tmp = self.blobs / (d + '.tmp')
            tmp.write_bytes(data)
            os.replace(tmp, p)
        return d

    def get_blob(self, digest):
        _h(digest)
        data = (self.blobs / digest).read_bytes()
        req(hashlib.sha256(data).hexdigest() == digest, 'Blob content does not match its digest', 'STORE_ERROR')
        return data

    def verify(self, check_blobs=True):
        entries = self.read()
        missing = []
        if check_blobs:
            for e in entries:
                b = e['body'].get('blob') if e['kind'] == 'declaration_graph' else None
                if b is not None:
                    try:
                        self.get_blob(b)
                    except (OSError, Fault):
                        missing.append(b)
        return {'ok': not missing, 'entries': len(entries), 'head': entries[-1]['chain'] if entries else 'ROOT',
                'missing_or_corrupt_blobs': missing}


def merge(base, incoming, out):
    """Keep base bytes exactly; append unique verified records from the incoming ledgers in
    a deterministic order (kind rank, then id) that respects references. The result does
    not depend on the order of the incoming paths. Refuses to overwrite `out`."""
    out = Path(out)
    req(not out.exists(), 'Output exists', 'STORE_ERROR')
    base_raw = Path(base).read_bytes() if Path(base).exists() else b''
    have = {e['id'] for e in Ledger._verify(base_raw)}
    pending = {}
    for p in incoming:
        for e in Ledger(p).read():
            if e['id'] not in have:
                pending.setdefault(e['id'], (e['kind'], e['body']))
    ordered = sorted(pending.items(), key=lambda kv: (KIND_ORDER[kv[1][0]], kv[0]))
    out.write_bytes(base_raw)
    led = Ledger(out)
    added = 0
    # Blobs referenced by incoming declaration graphs travel with them (content-addressed, verified).
    blob_refs = {rid: body['blob'] for rid, (kind, body) in pending.items()
                 if kind == 'declaration_graph' and body.get('blob')}
    sources = [Ledger(base)] + [Ledger(p) for p in incoming]
    for rid, digest in blob_refs.items():
        for s in sources:
            try:
                led.put_blob(s.get_blob(digest))
                break
            except (OSError, Fault):
                continue
    # Resolve references iteratively without re-reading the file every record.
    known = set(have)
    queue = [(rid, kind, body, validate(kind, body)[1]) for rid, (kind, body) in ordered]
    while queue:
        progressed, rest = False, []
        for item in queue:
            rid, kind, body, refs = item
            if all(r in known for r in refs):
                led.append(kind, body)
                known.add(rid)
                added += 1
                progressed = True
            else:
                rest.append(item)
        if not progressed:
            out.unlink()
            raise Fault('NOT_FOUND', f'{len(rest)} incoming record(s) reference records that are in no input')
        queue = rest
    return {'ok': True, 'added': added, 'head': led.head(), 'out': str(out)}


# ---- status ----
RANK = ['unformalized', 'formalized', 'checked_stale', 'reported_checked', 'checked', 'reviewed']


def _receipt_matches(r, t):
    """A receipt applies to a target when it checked the same content. If both carry a closure
    digest, equal digests suffice (the commit may differ); otherwise the commits must be equal."""
    p = t['project']
    if 'closure_digest' in t and 'closure_digest' in r:
        content = r['closure_digest'] == t['closure_digest']
    else:
        content = r['commit'] == p['commit']
    return (content and r['toolchain'] == p['toolchain']
            and r['solution_module'] == t['solution_module'] and r['theorem'] == t['theorem']
            and r['challenge_sha256'] == t['challenge_sha256']
            and ('mathlib_rev' not in p or r.get('mathlib_rev') == p['mathlib_rev'])
            and set(r['axioms']) <= set(t['permitted_axioms']))


def claim_status(entries, claim_id):
    by_id = {e['id']: e for e in entries}
    c = by_id.get(claim_id)
    req(c is not None and c['kind'] == 'claim', 'Not a claim id', 'NOT_FOUND')
    targets = [e for e in entries if e['kind'] == 'target' and e['body']['claim'] == claim_id]
    flags, per_target = [], []
    best = 'unformalized' if not targets else 'formalized'
    for t in targets:
        rs = [e for e in entries if e['kind'] == 'check_receipt' and e['body']['target'] == t['id']]
        passing = [r for r in rs if r['body']['result'] == 'pass']
        ok_local = [r for r in passing if r['body']['provenance'] == 'local_run' and _receipt_matches(r['body'], t['body'])]
        ok_rep = [r for r in passing if r['body']['provenance'] == 'reported' and _receipt_matches(r['body'], t['body'])]
        stale = [r for r in passing if not _receipt_matches(r['body'], t['body'])]
        failed = [r for r in rs if r['body']['result'] != 'pass']
        st = ('checked' if ok_local else 'reported_checked' if ok_rep else 'checked_stale' if stale else 'formalized')
        per_target.append({'target': t['id'], 'theorem': t['body']['theorem'], 'status': st,
                           'receipts': len(rs), 'failed_receipts': len(failed)})
        if RANK.index(st) > RANK.index(best):
            best = st
        scan = by_id.get(t['body'].get('scan'))
        if scan is not None:
            g = scan['body']['gaps']
            if any(g.get(k) for k in HARD_GAPS):
                flags.append('gap_tokens_in_closure:' + t['body']['theorem'])
            if any(v for k, v in g.items() if k not in HARD_GAPS):
                flags.append('opaque_or_unsafe_tokens_in_closure:' + t['body']['theorem'])
        if failed:
            flags.append('failed_receipt:' + t['body']['theorem'])
    reviews = [e for e in entries if e['kind'] == 'review' and e['body']['claim'] == claim_id]
    if any(r['body']['verdict'] == 'rejects' for r in reviews):
        flags.append('has_rejecting_review')
    if best == 'checked' and any(r['body']['verdict'] == 'accepts' for r in reviews):
        best = 'reviewed'
    newer = [e for e in entries if e['kind'] == 'claim' and e['body']['claim_key'] == c['body']['claim_key']
             and e['body']['version'] > c['body']['version']]
    if newer:
        flags.append('superseded_by_version:' + str(max(e['body']['version'] for e in newer)))
    return {'claim': claim_id, 'claim_key': c['body']['claim_key'], 'version': c['body']['version'],
            'status': best, 'targets': per_target, 'reviews': len(reviews), 'flags': sorted(set(flags))}


def all_status(entries):
    return [claim_status(entries, e['id']) for e in entries if e['kind'] == 'claim']
