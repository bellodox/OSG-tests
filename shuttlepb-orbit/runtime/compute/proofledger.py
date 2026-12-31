#!/usr/bin/env python3
# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Proof ledger command line. Operator-side, offline. Never runs Lean and never runs plugins:
it ingests what they reported and re-checks small certificates. See docs/proofledger/."""
import argparse
import json
import sys
import time
from pathlib import Path
from engine import Fault, req, canonical
import pl_ledger as PL
import pl_lean as LEAN
import pl_certs as CERTS
import pl_shards as SHARDS


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def out(x):
    print(json.dumps(x, sort_keys=True, indent=2, ensure_ascii=True))


def by_id(entries, rid, kind):
    hits = [e for e in entries if e['id'] == rid or (len(rid) >= 12 and e['id'].startswith(rid))]
    req(len(hits) == 1 and hits[0]['kind'] == kind, f'Expected exactly one {kind} for that id', 'NOT_FOUND')
    return hits[0]


def cmd_init(a):
    out(PL.Ledger(a.ledger).create())


def cmd_scan(a):
    c = LEAN.scan_closure(a.root, a.module)
    s = LEAN.summarize(c)
    if a.ledger:
        info = LEAN.project_info(a.root)
        req('commit' in info, 'Project commit unknown; scan a git checkout', 'NOT_FOUND')
        led = PL.Ledger(a.ledger)
        blob = led.put_blob(canonical(c).encode('ascii'))
        s['record'] = led.append('declaration_graph', {
            'root_module': a.module, 'project_name': info['name'], 'project_commit': info['commit'],
            'modules': s['modules'], 'lines': s['lines'], 'closure_digest': s['closure_digest'],
            'externals': s['externals'], 'gaps': s['gaps'], 'gap_modules': s['gap_modules'],
            'blob': blob, 'recorded_at': a.now or now()})
    out(s)


def cmd_compare(a):
    cfg = LEAN.read_comparator_config(a.root, a.config)
    req(a.theorem in cfg['theorems'], 'Theorem is not in the Comparator config')
    sol = LEAN.module_path(a.root, cfg['solution_module'])
    res = LEAN.compare_statement(Path(cfg['challenge_path']).read_text(encoding='utf-8'),
                                 sol.read_text(encoding='utf-8'), a.theorem)
    out({**res, 'challenge_sha256': cfg['challenge_sha256']})


def cmd_claim(a):
    body = {'claim_key': a.key, 'version': a.version, 'statement': a.statement,
            'source': {'document': a.document, 'locator': a.locator}, 'recorded_at': a.now or now()}
    if a.url:
        body['source']['url'] = a.url
    if a.scope:
        body['scope'] = a.scope
    out(PL.Ledger(a.ledger).append('claim', body, a.expected_head))


def cmd_target(a):
    led = PL.Ledger(a.ledger)
    entries = led.read()
    claim = by_id(entries, a.claim, 'claim')['id']
    cfg = LEAN.read_comparator_config(a.root, a.config)
    req(a.theorem in cfg['theorems'], 'Theorem is not in the Comparator config')
    short_mod = cfg['solution_module']
    req(LEAN.find_declaration(a.root, short_mod, a.theorem) is not None,
        'Theorem declaration not found in the solution module (static scan)', 'NOT_FOUND')
    info = LEAN.project_info(a.root)
    req('commit' in info and 'toolchain' in info, 'Project commit or toolchain unknown', 'NOT_FOUND')
    body = {'claim': claim, 'kind': 'lean_theorem',
            'project': {k: info[k] for k in ('name', 'commit', 'toolchain', 'mathlib_rev') if k in info},
            'solution_module': short_mod, 'theorem': a.theorem, 'challenge_module': cfg['challenge_module'],
            'challenge_sha256': cfg['challenge_sha256'], 'permitted_axioms': cfg['permitted_axioms'],
            'recorded_at': a.now or now()}
    if a.scan:
        scan = by_id(entries, a.scan, 'declaration_graph')
        req(scan['body']['root_module'] == short_mod and scan['body']['project_commit'] == info['commit'],
            'The scan must be of the solution module at the project commit')
        body['scan'] = scan['id']
        body['closure_digest'] = scan['body']['closure_digest']
    if a.note:
        body['note'] = a.note
    out(led.append('target', body, a.expected_head))


def cmd_receipt(a):
    led = PL.Ledger(a.ledger)
    entries = led.read()
    t = by_id(entries, a.target, 'target')
    tb = t['body']
    if a.axiom_report:
        axioms = PL.parse_axiom_report(Path(a.axiom_report).read_text())
    else:
        axioms = [x for x in (a.axioms or '').split(',') if x]
    if a.like_target:
        base = {'commit': tb['project']['commit'], 'toolchain': tb['project']['toolchain'],
                'solution_module': tb['solution_module'], 'theorem': tb['theorem'],
                'challenge_sha256': tb['challenge_sha256']}
        if 'mathlib_rev' in tb['project']:
            base['mathlib_rev'] = tb['project']['mathlib_rev']
        if 'closure_digest' in tb:
            base['closure_digest'] = tb['closure_digest']
    else:
        base = {k: getattr(a, k) for k in ('commit', 'toolchain', 'solution_module', 'theorem', 'challenge_sha256')}
        req(all(base.values()), 'Give --commit --toolchain --solution-module --theorem --challenge-sha256, or --like-target')
        if a.mathlib_rev:
            base['mathlib_rev'] = a.mathlib_rev
        if a.closure_digest:
            base['closure_digest'] = a.closure_digest
    body = {'target': t['id'], 'provenance': a.provenance, 'checker': {'name': a.checker, 'version': a.checker_version},
            'result': a.result, 'axioms': axioms, 'recorded_at': a.now or now(), **base}
    if a.source_url or a.source_note:
        body['source'] = {k: v for k, v in (('url', a.source_url), ('note', a.source_note)) if v}
    out(led.append('check_receipt', body, a.expected_head))


def cmd_review(a):
    led = PL.Ledger(a.ledger)
    c = by_id(led.read(), a.claim, 'claim')
    body = {'claim': c['id'], 'reviewer': {'name': a.reviewer}, 'verdict': a.verdict, 'scope': a.scope,
            'basis': a.basis, 'recorded_at': a.now or now()}
    if a.affiliation:
        body['reviewer']['affiliation'] = a.affiliation
    if a.source:
        body['source'] = a.source
    out(led.append('review', body, a.expected_head))


def cmd_status(a):
    entries = PL.Ledger(a.ledger).read()
    out(PL.claim_status(entries, by_id(entries, a.claim, 'claim')['id']) if a.claim else PL.all_status(entries))


def cmd_verify(a):
    res = PL.Ledger(a.ledger).verify(check_blobs=not a.skip_blobs)
    out(res)
    return 0 if res['ok'] else 1


def cmd_recheck(a):
    """Recompute every physics_fact's certificate from files named <input_sha256>.json in --certs and compare
    with the recorded check. Read-only: this is how a validator confirms facts without trusting the recorder."""
    entries = PL.Ledger(a.ledger).read()
    by = {e['id']: e for e in entries}
    rows, ok_all = [], True
    for e in entries:
        if e['kind'] != 'physics_fact':
            continue
        rec = by[e['body']['cert_check']]['body']
        row = {'fact': e['id'], 'kind': e['body']['fact'], 'cert_sha256': rec['input_sha256']}
        path = Path(a.certs) / (rec['input_sha256'] + '.json')
        try:
            raw = path.read_bytes()
            req(len(raw) <= CERTS.MAX_CERT_BYTES, 'Certificate file too large', 'SIZE_LIMIT')
            cert = json.loads(raw)
            res = CERTS.check_certificate(cert)
            same = (res['input_sha256'] == rec['input_sha256'] and res.get('ok') is True
                    and res['bound'] == rec['outcome'].get('bound')
                    and res.get('constants_sha256') == rec['outcome'].get('constants_sha256')
                    and res.get('radius') == rec['outcome'].get('radius'))
            row['result'] = 'confirmed' if same else 'mismatch'
        except FileNotFoundError:
            row['result'] = 'certificate_missing'
        except (Fault, ValueError) as err:
            row['result'] = 'error: ' + str(getattr(err, 'message', err))[:200]
        ok_all &= row['result'] == 'confirmed'
        rows.append(row)
    out({'ok': ok_all, 'facts': rows})
    return 0 if ok_all else 2


def cmd_merge(a):
    out(PL.merge(a.base, a.incoming, a.out))


def cmd_cert(a):
    raw = Path(a.file).read_bytes()
    req(len(raw) <= CERTS.MAX_CERT_BYTES, 'Certificate file too large', 'SIZE_LIMIT')
    res = CERTS.check_certificate(json.loads(raw), a.seed)
    if a.ledger:
        led = PL.Ledger(a.ledger)
        body = {'cert_kind': res['cert_kind'], 'input_sha256': res['input_sha256'],
                'checker_version': res['checker_version'], 'recorded_at': a.now or now(),
                'outcome': {k: v for k, v in res.items() if k not in ('cert_kind', 'input_sha256', 'checker_version')}}
        if a.claim:
            body['claim'] = by_id(led.read(), a.claim, 'claim')['id']
        res['record'] = led.append('cert_check', body)
    out(res)
    return 0 if res.get('ok') and res.get('verdict') != 'refuted' else 2


def cmd_shards(a):
    c = LEAN.scan_closure(a.root, a.module)
    p = SHARDS.plan(c, a.shards)
    if a.ledger:
        p['record'] = PL.Ledger(a.ledger).append('shard_plan', {
            'plan_digest': p['plan_digest'], 'root_module': a.module, 'shards': a.shards,
            'layers': p['layer_barriers'], 'closure_digest': p['closure_digest'], 'recorded_at': a.now or now()})
    if not a.full:
        for l in p['layers']:
            l.pop('assignments')
    out(p)


def build():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='cmd', required=True)

    def add(name, fn, *args, ledger=True, mutate=False):
        p = sub.add_parser(name)
        if ledger:
            p.add_argument('--ledger', required=True)
        for a in args:
            p.add_argument(*a[0], **a[1])
        if mutate:
            p.add_argument('--expected-head')
        p.add_argument('--now', help='Override the recorded timestamp (YYYY-MM-DDTHH:MM:SSZ)')
        p.set_defaults(fn=fn)
        return p

    A = lambda *n, **k: (n, k)
    add('init', cmd_init)
    p = add('scan', cmd_scan, A('--root', required=True), A('--module', required=True), ledger=False)
    p.add_argument('--ledger')
    add('compare', cmd_compare, A('--root', required=True), A('--config', required=True), A('--theorem', required=True), ledger=False)
    add('claim', cmd_claim, A('--key', required=True), A('--version', type=int, default=1), A('--statement', required=True),
        A('--document', required=True), A('--locator', required=True), A('--url'), A('--scope'), mutate=True)
    add('target', cmd_target, A('--claim', required=True), A('--root', required=True), A('--config', required=True),
        A('--theorem', required=True), A('--scan'), A('--note'), mutate=True)
    add('receipt', cmd_receipt, A('--target', required=True), A('--result', required=True, choices=['pass', 'fail', 'error']),
        A('--provenance', required=True, choices=['local_run', 'reported']), A('--checker', required=True),
        A('--checker-version', required=True), A('--axioms'), A('--axiom-report'), A('--like-target', action='store_true'),
        A('--commit'), A('--toolchain'), A('--solution-module'), A('--theorem'), A('--challenge-sha256'), A('--mathlib-rev'), A('--closure-digest'),
        A('--source-url'), A('--source-note'), mutate=True)
    add('review', cmd_review, A('--claim', required=True), A('--reviewer', required=True),
        A('--verdict', required=True, choices=['accepts', 'rejects', 'partial']), A('--scope', required=True),
        A('--basis', required=True, choices=['read_paper', 'read_lean', 'recomputed', 'other']),
        A('--affiliation'), A('--source'), mutate=True)
    add('status', cmd_status, A('--claim'))
    add('verify', cmd_verify, A('--skip-blobs', action='store_true'))
    add('recheck-facts', cmd_recheck, A('--certs', required=True))
    p = sub.add_parser('merge')
    p.add_argument('--base', required=True)
    p.add_argument('--incoming', nargs='+', required=True)
    p.add_argument('--out', required=True)
    p.set_defaults(fn=cmd_merge)
    p = add('check-cert', cmd_cert, A('--file', required=True), A('--seed'), A('--claim'), ledger=False)
    p.add_argument('--ledger')
    p = add('plan-shards', cmd_shards, A('--root', required=True), A('--module', required=True),
            A('--shards', type=int, required=True), A('--full', action='store_true'), ledger=False)
    p.add_argument('--ledger')
    return ap


def main(argv=None):
    a = build().parse_args(argv)
    try:
        return a.fn(a) or 0
    except Fault as e:
        print(json.dumps({'ok': False, 'error': {'code': e.code, 'message': e.message}}), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError) as e:
        print(json.dumps({'ok': False, 'error': {'code': 'INPUT', 'message': str(e)}}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
