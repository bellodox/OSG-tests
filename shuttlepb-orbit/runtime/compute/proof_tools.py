# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""MCP-side handlers for osg_cert_check, osg_lean_graph and osg_proof_ledger.

No Lean is run and no subprocess is started. Lean sources are read only from operator-configured
roots (OSG_LEAN_ROOTS) and only files whose real path stays under the root. The ledger is a single
operator-configured file (OSG_PROOF_LEDGER); appends need local publication to be enabled and an
expected head, like capability publication. Receipts and reviews are unauthenticated assertions.
"""
from __future__ import annotations
import json
import os
import re
from pathlib import Path
from engine import Fault, req
import pl_certs
import pl_ledger as PL
import pl_lean as LEAN
import pl_shards as SHARDS

ROOT_NAME = re.compile(r'[a-z0-9][a-z0-9._-]{0,63}')
MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_']{0,63}(\.[A-Za-z_][A-Za-z0-9_']{0,63}){0,15}")
CONFIG = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}(/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}){0,5}\.json')
MAX_MODULES = 6000
LIST_MAX = 50


def parse_roots(spec):
    """OSG_LEAN_ROOTS="name=/abs/path:name2=/abs/path2" (os.pathsep separated)."""
    roots = {}
    for part in (spec or '').split(os.pathsep):
        if not part:
            continue
        name, sep, path = part.partition('=')
        req(sep == '=' and ROOT_NAME.fullmatch(name) is not None and os.path.isabs(path), 'Bad OSG_LEAN_ROOTS entry')
        req(Path(path).is_dir(), 'Lean root is not a directory')
        roots[name] = Path(path).resolve()
    return roots


class ProofTools:
    def __init__(self, roots_spec=None, ledger_path=None, allow_publish=False):
        # A bad setting must not take the other tools down: remember it and report it from the tool that needs it.
        self.roots, self.ledger, self.root_error, self.ledger_error = {}, None, None, None
        try:
            self.roots = parse_roots(roots_spec)
        except Fault as e:
            self.root_error = e.message
        try:
            if ledger_path:
                req(os.path.isabs(ledger_path), 'OSG_PROOF_LEDGER must be an absolute path')
                self.ledger = PL.Ledger(ledger_path)
        except Fault as e:
            self.ledger_error = e.message
        self.allow_publish = allow_publish

    # ---- osg_cert_check -------------------------------------------------
    def cert_check(self, a, b):
        res = pl_certs.check_certificate(a['certificate'], a.get('seed'), work_limit=b.limit - b.used)
        b.charge('cert_work', max(1, int(res.get('work', 1))))
        outcome = res['verdict'] if 'verdict' in res else ('valid' if res['ok'] else 'invalid')
        return {'outcome': outcome, 'check': res}

    # ---- osg_lean_graph -------------------------------------------------
    def _root(self, a):
        req(self.root_error is None, 'OSG_LEAN_ROOTS is invalid: ' + str(self.root_error), 'LEAN_ROOTS_DISABLED')
        req(self.roots, 'No Lean roots configured; operator must set OSG_LEAN_ROOTS', 'LEAN_ROOTS_DISABLED')
        req(a['root'] in self.roots, 'Unknown Lean root', 'NOT_FOUND')
        return self.roots[a['root']]

    def lean_graph(self, a, b):
        root = self._root(a)
        action = a['action']
        req(MODULE.fullmatch(a['module']) is not None, 'Bad module name')
        c = LEAN.scan_closure(root, a['module'], limit=MAX_MODULES, charge=b.charge)
        s = LEAN.summarize(c)
        if action == 'scan':
            return {'scan': s, 'missing_internal': c['missing_internal'],
                    'note': 'Lexical scan: comments and strings stripped, tokens matched. Lean was not run.'}
        if action == 'plan_shards':
            req('shards' in a, 'plan_shards needs shards')
            p = SHARDS.plan(c, a['shards'])
            for layer in p['layers']:
                layer.pop('assignments')
            return {'plan': p}
        req(action == 'compare', 'Unknown action')
        req('config' in a and 'theorem' in a, 'compare needs config and theorem')
        req(CONFIG.fullmatch(a['config']) is not None, 'Bad config path')
        cfg_path = (root / a['config']).resolve()
        req(cfg_path.is_file() and cfg_path.is_relative_to(root), 'Config not found under root', 'NOT_FOUND')
        cfg = LEAN.read_comparator_config(root, a['config'])
        req(a['theorem'] in cfg['theorems'], 'Theorem is not in the Comparator config')
        ch = Path(cfg['challenge_path']).resolve()
        sol = LEAN.module_path(root, cfg['solution_module']).resolve()
        for p in (ch, sol):
            req(p.is_file() and p.is_relative_to(root), 'Challenge or solution file not found under root', 'NOT_FOUND')
        b.charge('lean_compare', 1 + (ch.stat().st_size + sol.stat().st_size) // 64)
        res = LEAN.compare_statement(ch.read_text(encoding='utf-8'), sol.read_text(encoding='utf-8'), a['theorem'])
        return {'compare': {**res, 'challenge_sha256': cfg['challenge_sha256']}, 'scan': s}

    # ---- osg_proof_ledger ----------------------------------------------
    def _entries(self):
        req(self.ledger_error is None, 'OSG_PROOF_LEDGER is invalid: ' + str(self.ledger_error), 'LEDGER_DISABLED')
        req(self.ledger is not None, 'No proof ledger configured; operator must set OSG_PROOF_LEDGER', 'LEDGER_DISABLED')
        if not self.ledger.path.exists():
            return []
        return self.ledger.read()

    def proof_ledger(self, a, b):
        action = a['action']
        entries = self._entries()
        b.charge('ledger_entries', 1 + len(entries))
        head = entries[-1]['chain'] if entries else 'ROOT'
        if action == 'status':
            if 'claim' in a:
                hit = [e for e in entries if e['id'] == a['claim'] and e['kind'] == 'claim']
                req(len(hit) == 1, 'Claim not found', 'NOT_FOUND')
                return {'head': head, 'status': PL.claim_status(entries, a['claim'])}
            return {'head': head, 'status': PL.all_status(entries)}
        if action == 'verify':
            res = self.ledger.verify(check_blobs=False) if entries else {'ok': True, 'entries': 0, 'head': 'ROOT'}
            return {**res, 'blobs_checked': False}
        if action == 'get':
            req('id' in a, 'get needs id')
            hit = [e for e in entries if e['id'] == a['id']]
            req(len(hit) == 1, 'Record not found', 'NOT_FOUND')
            return {'head': head, 'entry': hit[0]}
        if action == 'list':
            after = a.get('after', 0)
            rows = [e for e in entries if e['seq'] > after and ('kind' not in a or e['kind'] == a['kind'])][:min(a.get('limit', 20), LIST_MAX)]
            return {'head': head, 'entries': [{'seq': e['seq'], 'id': e['id'], 'kind': e['kind']} for e in rows]}
        req(action == 'append', 'Unknown action')
        req(a.get('publish') is True and 'kind' in a and 'body' in a, 'append needs publish, expected_head, kind and body')
        if not self.ledger.path.exists():
            self.ledger.create()
        r = self.ledger.append(a['kind'], a['body'], expected_head=a['expected_head'])
        return {'appended': r, 'note': 'Recorded as an unauthenticated assertion; no Lean was run.'}
