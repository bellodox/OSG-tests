# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Deterministic build-shard planner for an import closure.

A Lean build can run all modules of one dependency layer in parallel; layers are separated by
barriers. This module only plans: it never builds. Weights are source line counts, a proxy that
is not build time. The plan is addressed by a digest so that several machines can show they
followed the same plan; their receipts are then merged through the ledger.
"""
from __future__ import annotations
import math
from engine import req, sha

VERSION = 'pl-shards-1'


def layers(closure):
    mods = closure['modules']
    indeg = {m: len(v['imports']) for m, v in mods.items()}
    rev = {}
    for m, v in mods.items():
        for d in v['imports']:
            rev.setdefault(d, []).append(m)
    cur = sorted(m for m, n in indeg.items() if n == 0)
    out = []
    while cur:
        out.append(cur)
        nxt = []
        for m in cur:
            for r in rev.get(m, ()):
                indeg[r] -= 1
                if indeg[r] == 0:
                    nxt.append(r)
        cur = sorted(nxt)
    req(sum(len(x) for x in out) == len(mods), 'Import cycle in closure')
    return out


def plan(closure, k):
    req(type(k) is int and 1 <= k <= 4096, 'Shard count must be 1..4096')
    mods = closure['modules']
    lay = layers(closure)
    out_layers, path, total = [], {}, 0
    for i, layer in enumerate(lay):
        loads = [0] * k
        buckets = [[] for _ in range(k)]
        for m in sorted(layer, key=lambda x: (-mods[x]['lines'], x)):
            j = min(range(k), key=lambda s: (loads[s], s))
            buckets[j].append(m)
            loads[j] += mods[m]['lines']
        for m in layer:
            path[m] = mods[m]['lines'] + max((path[d] for d in mods[m]['imports']), default=0)
        total += sum(loads)
        out_layers.append({'index': i, 'modules': len(layer), 'weight': sum(loads), 'max_shard_weight': max(loads),
                           'assignments': [sorted(b) for b in buckets]})
    critical = max(path.values()) if path else 0
    barrier_bound = sum(l['max_shard_weight'] for l in out_layers)
    body = {'version': VERSION, 'root_module': closure['root_module'], 'closure_digest': closure_digest_of(closure),
            'shards': k, 'layers': out_layers}
    return {**body, 'plan_digest': sha(body), 'total_weight': total, 'critical_path_weight': critical,
            'layer_barriers': len(out_layers),
            'speedup_upper_bound': round(total / max(critical, math.ceil(total / k), 1), 3),
            'speedup_with_layer_barriers': round(total / max(barrier_bound, 1), 3),
            'weight_unit': 'source lines (proxy, not build time)'}


def closure_digest_of(closure):
    return sha(sorted([m, v['sha256']] for m, v in closure['modules'].items()))
