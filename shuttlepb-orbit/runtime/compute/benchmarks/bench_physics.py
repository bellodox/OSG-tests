#!/usr/bin/env python3
"""Compute.10 forgery experiment for the physics certificates. Synthetic data only: lunar two-body gravity,
ShuttlePB constants, random thrust. It measures the real exact checkers (pl_physics.py); it does not
touch the simulator and says nothing about real traffic. Deterministic apart from the `timing` section.

usage: bench_physics.py [--out FILE] [--steps N]
"""
import argparse
import json
import math
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
import pl_certs as C          # noqa: E402
import pl_physics as PH       # noqa: E402
import test_physics as T      # noqa: E402


def caught(cert):
    return not C.check_certificate(cert)['ok']


def forge_families(c):
    rat, fmt = PH.rat, PH.fmt
    out = {}
    for d in (0.1, 1, 10, 100):
        out[f'teleport {d} m'] = dict(c, p1=[fmt(rat(c['p1'][0]) + PH.Fraction(d).limit_denominator(100))] + c['p1'][1:])
    for d in (0.001, 0.01, 0.1, 1, 10):
        out[f'free dv {d} m/s'] = dict(c, v1=[c['v1'][0], fmt(rat(c['v1'][1]) + PH.Fraction(d).limit_denominator(1000)), c['v1'][2]])
    out['mass +1 kg'] = dict(c, m1=fmt(rat(c['m0']) + 1))
    out['burn 50 kg/s'] = dict(c, m1=fmt(rat(c['m0']) - 5))
    out['mass reset to empty'] = dict(c, m1='500')
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out')
    ap.add_argument('--steps', type=int, default=120)
    a = ap.parse_args()
    cases = [(s, alt, m) for s, (alt, m) in enumerate(((1e5, 600.0), (5e4, 1200.0), (2e5, 900.0), (8e4, 700.0), (1.5e5, 1000.0)), 1)]
    honest = [c for s, alt, m in cases for c in T.honest(s, alt, m, steps=a.steps)]
    res = {'protocol': 'compute10-physics-forgery-1', 'honest_steps': len(honest)}
    res['honest_false_positives'] = sum(caught(T.step_cert(c)) for c in honest)
    fam = {}
    sample = honest[:200]
    for c in sample:
        for name, f in forge_families(c).items():
            fam.setdefault(name, [0, 0])
            fam[name][0] += caught(T.step_cert(f))
            fam[name][1] += 1
    res['forgery_catch'] = {k: f'{v[0]}/{v[1]}' for k, v in fam.items()}
    res['tolerance_free_dv_per_second'] = PH.fmt(PH.rat(T.CONST['tol_v']) / PH.Fraction(1, 10))
    # separation
    sep = {}
    for dist in (100, 300, 1000):
        for depth in (0, 2, 4):
            ok = forged = n = 0
            for seed in range(10):
                x, y = T.pair(dist, seed * 10)
                d = T.dmin(x, y)
                ok += C.check_certificate({'kind': 'segment_separation', 'segments': [x, y], 'radius': T.S(T.Q(d * 0.95)), 'depth': depth})['ok']
                forged += C.check_certificate({'kind': 'segment_separation', 'segments': [x, y], 'radius': T.S(T.Q(d * 1.05)), 'depth': depth})['ok']
                n += 1
            sep[f'{dist} m, depth {depth}'] = {'certifies_0.95_dmin': f'{ok}/{n}', 'certifies_forged_1.05_dmin': f'{forged}/{n}'}
    res['separation'] = sep
    # timing (not deterministic)
    t = time.perf_counter()
    for c in honest[:300]:
        C.check_certificate(T.step_cert(c))
    step_us = (time.perf_counter() - t) / 300 * 1e6
    x, y = T.pair(300)
    cost = {}
    for depth in (0, 2, 4):
        t = time.perf_counter()
        for _ in range(10):
            C.check_certificate({'kind': 'segment_separation', 'segments': [x, y], 'radius': '1', 'depth': depth})
        cost[f'depth {depth}'] = round((time.perf_counter() - t) / 10 * 1e3, 3)
    res['timing'] = {'plausibility_step_us_per_check': round(step_us, 1), 'segment_separation_ms_per_check': cost,
                     'note': 'exact Fraction arithmetic in CPython on one core; replay cost not measured'}
    text = json.dumps(res, indent=2, sort_keys=True)
    if a.out:
        pathlib.Path(a.out).write_text(text + '\n')
    print(text)


if __name__ == '__main__':
    main()
