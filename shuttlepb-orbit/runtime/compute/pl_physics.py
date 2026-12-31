# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Exact checkers for physics facts about published trajectory segments (Compute.10).

A trajectory segment is the cubic Hermite curve through two consecutive accepted states of one
vessel. Its content is plain rational data; its identity is the SHA-256 of that content's canonical
JSON. A certificate carries the segment contents it was computed from and returns their digests in
`bound`, so a ledger record can require that a fact is about exactly the committed segments.

 plausibility_step   one segment is a physically possible step for a vessel class: bounded mass
                     change and burn rate, thrust-produced delta-v within the rocket equation
                     (sufficient test, no logarithm), and position consistent with the velocities.
                     Free flight only; contact is not covered.
 segment_separation  two segments stay at least `radius` apart (plus both error envelopes) on their
                     common time window. Exact Bernstein lower bound of the squared distance
                     polynomial with subdivision. Sound; may fail to prove a true statement.

All arithmetic is exact (Fraction). Nothing here proves that a segment equals what a simulator
computed: the checks cover the published data and the declared constants only.
"""
from __future__ import annotations
import hashlib
import re
from fractions import Fraction
from math import comb
from engine import Exhausted, Fault, canonical, exact_keys, req

VERSION = 'pl-physics-1'
NUM = re.compile(r'-?[0-9]{1,60}(/[0-9]{1,60})?')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._ -]{0,63}')
MAX_DEPTH = 8
MAX_WORK = 5_000_000


def rat(x, what='number'):
    req(type(x) is str and NUM.fullmatch(x) is not None, f'Bad rational for {what}: use "n" or "n/d"')
    if '/' in x:
        n, d = x.split('/')
        req(int(d) != 0, 'Zero denominator')
        return Fraction(int(n), int(d))
    return Fraction(int(x))


def fmt(q):
    q = Fraction(q)
    return str(q.numerator) if q.denominator == 1 else f'{q.numerator}/{q.denominator}'


def vec(x, what):
    req(type(x) is list and len(x) == 3, f'{what} must have 3 components')
    return [rat(c, what) for c in x]


SEGMENT_KEYS = ('entity', 't0', 't1', 'p0', 'v0', 'p1', 'v1', 'm0', 'm1')


def normalize_segment(c):
    """Validate segment content and return it in canonical string form (and the parsed values)."""
    exact_keys(c, SEGMENT_KEYS, ('envelope', 'mode'))
    req(type(c['entity']) is str and NAME.fullmatch(c['entity']) is not None, 'Bad entity name')
    t0, t1 = rat(c['t0'], 't0'), rat(c['t1'], 't1')
    req(t0 < t1, 'Segment needs t0 < t1')
    p0, v0, p1, v1 = (vec(c[k], k) for k in ('p0', 'v0', 'p1', 'v1'))
    m0, m1 = rat(c['m0'], 'm0'), rat(c['m1'], 'm1')
    req(m0 > 0 and m1 > 0, 'Masses must be positive')
    env = rat(c.get('envelope', '0'), 'envelope')
    req(env >= 0, 'Envelope must be non-negative')
    mode = c.get('mode', 'FREEFLIGHT')
    req(mode in ('FREEFLIGHT', 'LANDED'), 'Mode must be FREEFLIGHT or LANDED')
    norm = {'entity': c['entity'], 't0': fmt(t0), 't1': fmt(t1), 'p0': [fmt(x) for x in p0], 'v0': [fmt(x) for x in v0],
            'p1': [fmt(x) for x in p1], 'v1': [fmt(x) for x in v1], 'm0': fmt(m0), 'm1': fmt(m1),
            'envelope': fmt(env), 'mode': mode}
    vals = {'t0': t0, 't1': t1, 'p0': p0, 'v0': v0, 'p1': p1, 'v1': v1, 'm0': m0, 'm1': m1, 'env': env, 'mode': mode}
    return norm, vals


def segment_digest(norm):
    return hashlib.sha256(canonical(norm).encode('ascii')).hexdigest()


def hermite(vals):
    """Cubic coefficients per axis in s in [0,1] (s = (t - t0) / T)."""
    T = vals['t1'] - vals['t0']
    out = []
    for k in range(3):
        p0, v0, p1, v1 = vals['p0'][k], vals['v0'][k] * T, vals['p1'][k], vals['v1'][k] * T
        out.append([p0, v0, -3 * p0 - 2 * v0 + 3 * p1 - v1, 2 * p0 + v0 - 2 * p1 + v1])
    return out


def _norm2(v):
    return sum(x * x for x in v)


# ---------------------------------------------------------------- plausibility_step
CONST_KEYS = ('mu', 've', 'f_max', 'm_empty', 'dt_cap', 'tol_v', 'tol_p', 'delta')


def normalize_constants(c):
    exact_keys(c, CONST_KEYS)
    q = {k: rat(c[k], k) for k in CONST_KEYS}
    for k in ('mu', 've', 'f_max', 'm_empty', 'dt_cap'):
        req(q[k] > 0, f'{k} must be positive')
    req(q['tol_v'] >= 0 and q['tol_p'] >= 0, 'Tolerances must be non-negative')
    req(0 < q['delta'] <= Fraction(1, 10 ** 6), 'delta must be in (0, 1e-6]')
    return {k: fmt(v) for k, v in q.items()}, q


def check_plausibility_step(c, limit=MAX_WORK):
    exact_keys(c, ('kind', 'constants', 'segment', 'radius'))
    cn, K = normalize_constants(c['constants'])
    seg, s = normalize_segment(c['segment'])
    exact_keys(c['radius'], ('r0', 'r1'))
    r = [rat(c['radius']['r0'], 'r0'), rat(c['radius']['r1'], 'r1')]
    req(r[0] > 0 and r[1] > 0, 'Radii must be positive')
    fails, T = [], s['t1'] - s['t0']
    if s['mode'] != 'FREEFLIGHT':
        fails.append('contact_not_covered')
    if T > K['dt_cap']:
        fails.append('dt_cap')
    m0, m1 = s['m0'], s['m1']
    if m1 > m0:
        fails.append('mass_created')
    if m1 < K['m_empty']:
        fails.append('below_empty_mass')
    if m0 - m1 > K['f_max'] * T / K['ve']:
        fails.append('burn_rate')
    d = K['delta']
    for i, (p, ri) in enumerate(((s['p0'], r[0]), (s['p1'], r[1]))):
        n2 = _norm2(p)
        if abs(ri * ri - n2) > d * n2:
            fails.append(f'radius_{i}')
    gup = K['mu'] / (min(r) ** 2 * (1 - d))
    gv = []
    for p, ri in ((s['p0'], r[0]), (s['p1'], r[1])):
        gv.append([-K['mu'] * x / ri ** 3 for x in p])
    gbar = [(a + b) / 2 for a, b in zip(*gv)]
    tol_g = 2 * d * gup * T
    dvt = [s['v1'][k] - s['v0'][k] - gbar[k] * T for k in range(3)]
    y = m0 / m1 - 1
    if y > 1:
        fails.append('mass_ratio')
        y = Fraction(1)
    allowed = K['ve'] * (y - y * y / 2) + K['tol_v'] + tol_g if m1 <= m0 else K['tol_v'] + tol_g
    if _norm2(dvt) > allowed * allowed:
        fails.append('rocket_equation')
    A = K['f_max'] / min(m0, m1) + gup
    dp = [s['p1'][k] - s['p0'][k] - (s['v0'][k] + s['v1'][k]) * T / 2 for k in range(3)]
    lim = A * T * T / 4 + K['tol_p']
    if _norm2(dp) > lim * lim:
        fails.append('position_consistency')
    return {'ok': not fails, 'failed': sorted(set(fails)), 'work': 40,
            'bound': [segment_digest(seg)], 'constants_sha256': hashlib.sha256(canonical(cn).encode('ascii')).hexdigest(),
            'margin': {'thrust_dv_sq': fmt(allowed * allowed - _norm2(dvt)), 'position_sq': fmt(lim * lim - _norm2(dp))}}


# ---------------------------------------------------------------- segment_separation
def _compose(coeffs, a, b):
    """Coefficients of p(a + b*u) for p given by coeffs in s."""
    out = [Fraction(0)] * len(coeffs)
    base = [Fraction(1)]
    lin = [a, b]
    for c in coeffs:
        for i, x in enumerate(base):
            out[i] += c * x
        nb = [Fraction(0)] * (len(base) + 1)
        for i, x in enumerate(base):
            nb[i] += x * lin[0]
            nb[i + 1] += x * lin[1]
        base = nb
    return out


def _bernstein(a):
    n = len(a) - 1
    return [sum(Fraction(comb(k, i), comb(n, i)) * a[i] for i in range(k + 1)) for k in range(n + 1)]


def _split(b):
    left, right, row = [], [], list(b)
    while row:
        left.append(row[0])
        right.append(row[-1])
        row = [(row[i] + row[i + 1]) / 2 for i in range(len(row) - 1)]
    return left, right[::-1]


def _lower(b, depth, work):
    work.append(len(b))
    if sum(work) > MAX_WORK:
        raise Exhausted()
    if depth == 0:
        return min(b)
    lo, hi = _split(b)
    return min(_lower(lo, depth - 1, work), _lower(hi, depth - 1, work))


def check_segment_separation(c, limit=MAX_WORK):
    exact_keys(c, ('kind', 'segments', 'radius', 'depth'))
    req(type(c['segments']) is list and len(c['segments']) == 2, 'Exactly two segments are needed')
    D = rat(c['radius'], 'radius')
    req(D >= 0, 'Radius must be non-negative')
    depth = c['depth']
    req(type(depth) is int and 0 <= depth <= MAX_DEPTH, f'Depth must be an integer in 0..{MAX_DEPTH}')
    parts = [normalize_segment(s) for s in c['segments']]
    (na, a), (nb, b) = parts
    req(na['entity'] != nb['entity'], 'The two segments must belong to different entities')
    bound = [segment_digest(na), segment_digest(nb)]
    lo, hi = max(a['t0'], b['t0']), min(a['t1'], b['t1'])
    if not lo < hi:
        return {'ok': False, 'failed': ['no_common_window'], 'work': 1, 'bound': bound, 'radius': fmt(D)}
    polys = []
    for s in (a, b):
        T = s['t1'] - s['t0']
        A0, B0 = (lo - s['t0']) / T, (hi - lo) / T
        polys.append([_compose(cc, A0, B0) for cc in hermite(s)])
    diff = [[x - y for x, y in zip(pa, pb)] for pa, pb in zip(*polys)]
    sq = [Fraction(0)] * 7
    for axis in diff:
        for i in range(4):
            for j in range(4):
                sq[i + j] += axis[i] * axis[j]
    work = []
    lower = _lower(_bernstein(sq), depth, work)
    need = D + a['env'] + b['env']
    ok = lower >= need * need
    out = {'ok': ok, 'failed': [] if ok else ['not_proven'], 'work': sum(work) + 10, 'bound': bound,
           'radius': fmt(D), 'required_squared': fmt(need * need), 'squared_distance_lower_bound': fmt(lower),
           'window': [fmt(lo), fmt(hi)], 'depth': depth}
    return out


CHECKERS = {'plausibility_step': check_plausibility_step, 'segment_separation': check_segment_separation}
