#!/usr/bin/env python3
# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Build the example ledger for the openai/math exotic four-sphere release, through the library API.

  python3 build_s4_example.py --root /path/to/openai/math/lean --out s4.ledger [--old-root /path/to/lean-at-231fff3d8]

--root     current checkout (a git work tree)
--old-root optional extracted tree of the commit that an outside party reported building on
           5 December (231fff3d8). It is only scanned, to compute that tree's closure digest.

It runs no Lean. The one receipt it records is a REPORTED one, copied from a public report and
marked as such. Whether it still applies to the current files is decided by closure digest.
"""

def _require(condition,message):
    if not condition:raise AssertionError(message)

import argparse
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import pl_ledger as PL  # noqa: E402
import pl_lean as LEAN  # noqa: E402

REPORT_URL = 'https://cryptoslate.com/openais-proof-against-a-major-four-dimensional-math-conjecture-passes-independent-verification/'
REPO = 'https://github.com/openai/math'
OLD_COMMIT = '231fff3d8'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--old-root')
    a = ap.parse_args()
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    led = PL.Ledger(a.out)
    led.create()
    info = LEAN.project_info(a.root)

    claims = {
        'one': led.append('claim', {
            'claim_key': 'smooth-poincare-dim4-false', 'version': 1, 'recorded_at': now,
            'statement': 'The smooth Poincare conjecture fails in dimension four: some Hausdorff smooth 4-manifold '
                         'homotopy equivalent to the standard 4-sphere is not diffeomorphic to it.',
            'source': {'document': 'openai/math lean/ComparatorChallenges/SmoothPoincare.lean',
                       'locator': 'smooth_dimension_four_false (docstring: The smooth Poincare conjecture fails in dimension four.)',
                       'url': f"{REPO}/blob/{info['commit']}/lean/ComparatorChallenges/SmoothPoincare.lean"},
            'scope': 'Existence of one exotic 4-sphere only.'})['id'],
        'many': led.append('claim', {
            'claim_key': 'exotic-four-spheres-infinitely-many', 'version': 1, 'recorded_at': now,
            'statement': 'There are infinitely many pairwise non-diffeomorphic exotic four-spheres, and a common c > 0 such '
                         'that every smooth metric on each has ||R-||_2 >= c and each Yamabe invariant lies in [-8*sqrt(2)*pi, -c].',
            'source': {'document': 'openai/math lean/OAI/Yamabe/Family.lean', 'locator': 'OAI.Yamabe.family (docstring)',
                       'url': f"{REPO}/blob/{info['commit']}/lean/OAI/Yamabe/Family.lean"}})['id'],
    }

    def target(claim, config, theorem):
        cfg = LEAN.read_comparator_config(a.root, config)
        scan_c = LEAN.scan_closure(a.root, cfg['solution_module'])
        s = LEAN.summarize(scan_c)
        blob = led.put_blob(PL.canonical(scan_c).encode('ascii'))
        scan = led.append('declaration_graph', {
            'root_module': cfg['solution_module'], 'project_name': info['name'], 'project_commit': info['commit'],
            'modules': s['modules'], 'lines': s['lines'], 'closure_digest': s['closure_digest'],
            'externals': s['externals'], 'gaps': s['gaps'], 'gap_modules': s['gap_modules'], 'blob': blob,
            'recorded_at': now})
        _require((LEAN.find_declaration(a.root, cfg['solution_module'], theorem) is not None), ('Check failed at build_s4_example.py:68'))
        t = led.append('target', {
            'claim': claim, 'kind': 'lean_theorem',
            'project': {k: info[k] for k in ('name', 'commit', 'toolchain', 'mathlib_rev')},
            'solution_module': cfg['solution_module'], 'theorem': theorem, 'challenge_module': cfg['challenge_module'],
            'challenge_sha256': cfg['challenge_sha256'], 'permitted_axioms': cfg['permitted_axioms'],
            'scan': scan['id'], 'closure_digest': s['closure_digest'], 'recorded_at': now})
        return t['id'], s

    t_one, s_one = target(claims['one'], 'ComparatorChallenges/SmoothPoincare.json',
                          'OAI.Geometry.SmoothPoincare.smooth_dimension_four_false')
    target(claims['one'], 'ComparatorChallenges/SmoothPoincareClearing.json',
           'OAI.Geometry.SmoothPoincareClearing.smooth_dimension_four_false')
    target(claims['many'], 'ComparatorChallenges/YamabeFamily.json', 'OAI.Yamabe.family')

    if a.old_root:
        old = LEAN.summarize(LEAN.scan_closure(a.old_root, 'OAI.Geometry.SmoothPoincare'))
        cfg = LEAN.read_comparator_config(a.root, 'ComparatorChallenges/SmoothPoincare.json')
        r = led.append('check_receipt', {
            'target': t_one, 'provenance': 'reported',
            'checker': {'name': 'Lean build by Is It Solved (as reported)', 'version': 'not stated'},
            'result': 'pass', 'commit': OLD_COMMIT, 'toolchain': info['toolchain'], 'mathlib_rev': info['mathlib_rev'],
            'solution_module': cfg['solution_module'],
            'theorem': 'OAI.Geometry.SmoothPoincare.smooth_dimension_four_false',
            'challenge_sha256': cfg['challenge_sha256'],
            'axioms': ['Classical.choice', 'Quot.sound', 'propext'],
            'closure_digest': old['closure_digest'],
            'source': {'url': REPORT_URL,
                       'note': 'The report states: theorem, commit 231fff3d84, the three standard axioms, pass. The '
                               'challenge hash, Mathlib revision and closure digest were derived by the ingester from the '
                               'repository at that commit; the report does not state them. Not a local run.'},
            'recorded_at': now})
        print('receipt', r['id'][:12])
    entries = led.read()
    for st in PL.all_status(entries):
        print(st['claim_key'], st['status'], [(t['theorem'].split('.')[-1], t['status']) for t in st['targets']], st['flags'])


if __name__ == '__main__':
    main()
