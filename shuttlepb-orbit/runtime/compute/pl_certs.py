# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Exact checkers for certificates produced by external algebra plugins (FLINT, PARI, Sage,
Khovanov programs). The plugin does the heavy search; this module only re-checks a small
witness with exact integer arithmetic.

 rank_gfp       rank of a matrix over GF(p): a nonzero r x r minor (rank >= r) and n-r independent
                kernel vectors (rank <= r). Both bounds are verified, so the rank is certain.
 snf_z          Smith normal form over Z: U*A*V = D with integer inverses of U and V and a
                divisibility chain on D. Exact.
 plausibility_step, segment_separation: exact physics facts about trajectory segments, see pl_physics.py.
 srs_matrix_natural  natural-matrix certificate for relative top-termination of a string rewriting system (Collatz-style
                rewriting, Yolcu-Aaronson-Heule): exact integer check that listed strict end-only rules can be removed.
 srs_matrix_arctic  the same with max-plus matrices over {-inf} + naturals (null = -inf), end-only strict rules, no negative entries.
 srs_loop       a cycle w ->+ w of a string rewriting system replayed exactly; with a strict rule it refutes relative termination.
 identity_gfp   randomized identity test of two straight-line programs over GF(p), in two rings:
                'affine' (variables are field elements) or 'sl2' (variables are random SL2(F_p)
                matrices; operations may take traces of words). Can refute an identity for sure; can only
                fail to find a difference. An error bound is given for the affine ring only.
"""
from __future__ import annotations
import hashlib
import os
from fractions import Fraction
from engine import Budget, Exhausted, Fault, canonical, exact_keys, prime, req, sha
import pl_physics as PH

MAX_CERT_BYTES = 8 * 1024 * 1024
MAX_WORK = 30_000_000
SAFE = 1 << 53
VERSION = 'pl-certs-1'


class Work:
    def __init__(self, limit=MAX_WORK):
        self.limit, self.used = limit, 0

    def charge(self, n=1):
        self.used += n
        if self.used > self.limit:
            raise Exhausted()


def _int(x):
    req(type(x) is int and -SAFE <= x <= SAFE, 'Integer outside the safe range')
    return x


def _matrix(m, rows=None, cols=None, maxdim=256):
    req(type(m) is list and 1 <= len(m) <= maxdim, 'Bad matrix')
    w = len(m[0]) if type(m[0]) is list else -1
    req(1 <= w <= maxdim and all(type(r) is list and len(r) == w for r in m), 'Ragged or empty matrix')
    if rows is not None:
        req(len(m) == rows, 'Wrong row count')
    if cols is not None:
        req(w == cols, 'Wrong column count')
    return [[_int(x) for x in r] for r in m]


def _prime(p):
    return prime(_int(p), Budget())


# ---------------- GF(p) linear algebra ----------------
def _rank_mod(rows, p, work):
    A = [[x % p for x in r] for r in rows]
    rank, ncols = 0, len(A[0]) if A else 0
    for c in range(ncols):
        piv = next((r for r in range(rank, len(A)) if A[r][c]), None)
        if piv is None:
            continue
        A[rank], A[piv] = A[piv], A[rank]
        inv = pow(A[rank][c], -1, p)
        for r in range(rank + 1, len(A)):
            f = A[r][c] * inv % p
            if f:
                work.charge(ncols - c)
                A[r] = [(x - f * y) % p for x, y in zip(A[r], A[rank])]
        rank += 1
    return rank


def check_rank_gfp(c, limit=MAX_WORK):
    exact_keys(c, ('kind', 'p', 'matrix', 'rank', 'rows', 'cols', 'kernel'))
    p = _prime(c['p'])
    A = _matrix(c['matrix'])
    m, n = len(A), len(A[0])
    r = c['rank']
    req(type(r) is int and 0 <= r <= min(m, n), 'Bad rank')
    rows, cols = c['rows'], c['cols']
    for idx, lim in ((rows, m), (cols, n)):
        req(type(idx) is list and len(idx) == r and all(type(i) is int and 0 <= i < lim for i in idx)
            and len(set(idx)) == r, 'Bad minor index set')
    ker = c['kernel']
    req(type(ker) is list and len(ker) == n - r, 'Kernel must have n - rank vectors')
    ker = [[_int(x) % p for x in v] for v in ker]
    req(all(len(v) == n for v in ker), 'Kernel vector length')
    work = Work(limit)
    sub = [[A[i][j] % p for j in cols] for i in rows]
    if r and _rank_mod(sub, p, work) < r:
        return {'ok': False, 'reason': 'the given minor is singular mod p'}
    work.charge(len(ker) * m * n)
    for v in ker:
        for row in A:
            if sum(a * b for a, b in zip(row, v)) % p:
                return {'ok': False, 'reason': 'a kernel vector is not in the kernel'}
    if ker and _rank_mod(ker, p, work) < len(ker):
        return {'ok': False, 'reason': 'kernel vectors are dependent mod p'}
    return {'ok': True, 'rank': r, 'p': p, 'shape': [m, n], 'work': work.used}


# ---------------- Smith normal form over Z ----------------
def _mul(A, B, work):
    work.charge(len(A) * len(B) * len(B[0]))
    cols = list(zip(*B))
    return [[sum(a * b for a, b in zip(row, col)) for col in cols] for row in A]


def check_snf_z(c, limit=MAX_WORK):
    exact_keys(c, ('kind', 'matrix', 'U', 'V', 'Uinv', 'Vinv', 'diagonal'))
    A = _matrix(c['matrix'], maxdim=128)
    m, n = len(A), len(A[0])
    U, Ui = _matrix(c['U'], m, m, 128), _matrix(c['Uinv'], m, m, 128)
    V, Vi = _matrix(c['V'], n, n, 128), _matrix(c['Vinv'], n, n, 128)
    d = c['diagonal']
    k = min(m, n)
    req(type(d) is list and len(d) == k, 'Diagonal length must be min(m, n)')
    d = [_int(x) for x in d]
    work = Work(limit)
    if any(x < 0 for x in d):
        return {'ok': False, 'reason': 'negative diagonal entry'}
    D = [[d[i] if i == j and i < k else 0 for j in range(n)] for i in range(m)]
    if _mul(_mul(U, A, work), V, work) != D:
        return {'ok': False, 'reason': 'U*A*V is not the stated diagonal matrix'}
    if _mul(U, Ui, work) != [[int(i == j) for j in range(m)] for i in range(m)]:
        return {'ok': False, 'reason': 'Uinv is not the inverse of U'}
    if _mul(V, Vi, work) != [[int(i == j) for j in range(n)] for i in range(n)]:
        return {'ok': False, 'reason': 'Vinv is not the inverse of V'}
    for a, b in zip(d, d[1:]):
        if not ((b == 0) if a == 0 else (b % a == 0)):
            return {'ok': False, 'reason': 'divisibility chain d_i | d_(i+1) fails'}
    nz = [x for x in d if x]
    return {'ok': True, 'rank': len(nz), 'invariant_factors': nz, 'shape': [m, n], 'work': work.used}


# ---------------- randomized identity testing over GF(p) ----------------
MAX_OPS = 4096
MAX_WORD = 256


def _slp(slp, nvars, ring):
    """Validate a straight-line program: operands refer to earlier operations only."""
    req(type(slp) is list and 1 <= len(slp) <= MAX_OPS, 'Bad program length')
    for k, op in enumerate(slp):
        req(type(op) is dict and 'op' in op, 'Bad operation')
        o = op['op']
        if o == 'var':
            exact_keys(op, ('op', 'i'))
            req(ring == 'affine' and type(op['i']) is int and 0 <= op['i'] < nvars, 'Bad variable')
        elif o == 'const':
            exact_keys(op, ('op', 'c'))
            _int(op['c'])
        elif o in ('add', 'sub', 'mul'):
            exact_keys(op, ('op', 'a', 'b'))
            for t in (op['a'], op['b']):
                req(type(t) is int and 0 <= t < k, 'Operands must be earlier operations')
        elif o == 'trace':
            exact_keys(op, ('op', 'word'))
            w = op['word']
            req(ring == 'sl2' and type(w) is list and 1 <= len(w) <= MAX_WORD
                and all(type(x) is int and x != 0 and abs(x) <= nvars for x in w), 'Bad trace word')
        else:
            raise Fault('INVALID_INPUT', 'Unknown operation')


def _deg_bound(slp):
    """Structural degree upper bound of the program's output as a polynomial in the variables."""
    degs = []
    for op in slp:
        o = op['op']
        if o == 'var':
            degs.append(1)
        elif o == 'const':
            degs.append(0)
        else:
            a, b = degs[op['a']], degs[op['b']]
            degs.append(a + b if o == 'mul' else max(a, b))
    return degs[-1]


def _h(seed, *parts):
    return int.from_bytes(hashlib.sha256((seed + '|' + '|'.join(map(str, parts))).encode()).digest(), 'big')


def _sl2(seed, t, g, p):
    a = _h(seed, t, g, 'a') % (p - 1) + 1
    b, c = _h(seed, t, g, 'b') % p, _h(seed, t, g, 'c') % p
    d = (1 + b * c) * pow(a, -1, p) % p
    return (a, b, c, d)


def _m2(x, y, p):
    return ((x[0] * y[0] + x[1] * y[2]) % p, (x[0] * y[1] + x[1] * y[3]) % p,
            (x[2] * y[0] + x[3] * y[2]) % p, (x[2] * y[1] + x[3] * y[3]) % p)


def _word_trace(word, gens, inv, p):
    acc = (1, 0, 0, 1)
    for x in word:
        acc = _m2(acc, gens[x - 1] if x > 0 else inv[-x - 1], p)
    return (acc[0] + acc[3]) % p


def _eval(slp, point, ring, p, gens=None, inv=None):
    v = []
    for op in slp:
        o = op['op']
        if o == 'var':
            v.append(point[op['i']])
        elif o == 'const':
            v.append(op['c'] % p)
        elif o == 'add':
            v.append((v[op['a']] + v[op['b']]) % p)
        elif o == 'sub':
            v.append((v[op['a']] - v[op['b']]) % p)
        elif o == 'mul':
            v.append(v[op['a']] * v[op['b']] % p)
        else:
            v.append(_word_trace(op['word'], gens, inv, p))
    return v[-1]


def check_identity_gfp(c, seed=None, limit=MAX_WORK):
    exact_keys(c, ('kind', 'p', 'ring', 'nvars', 'lhs', 'rhs', 'points'), ('seed',))
    p = _prime(c['p'])
    req(p > 3, 'Modulus too small')
    ring = c['ring']
    req(ring in ('affine', 'sl2'), 'Ring must be affine or sl2')
    nv, k = c['nvars'], c['points']
    req(type(nv) is int and 1 <= nv <= 64 and type(k) is int and 1 <= k <= 4096, 'Bad nvars or points')
    for side in ('lhs', 'rhs'):
        _slp(c[side], nv, ring)
    seed_source = 'supplied'
    seed = seed if seed is not None else c.get('seed')
    if seed is None:
        seed, seed_source = os.urandom(16).hex(), 'generated'
    req(type(seed) is str and 1 <= len(seed) <= 128, 'Bad seed')
    out = {'ok': True, 'p': p, 'ring': ring, 'points': k, 'seed': seed, 'seed_source': seed_source}
    bound = None
    if ring == 'affine':
        D = max(_deg_bound(c['lhs']), _deg_bound(c['rhs']))
        out['degree_bound'] = D
        if D < p:
            f = Fraction(D, p) ** k
            bound = {'per_point': f'{D}/{p}', 'total': f'{f.numerator}/{f.denominator}', 'total_float': float(f),
                     'valid_if': 'the seed was chosen by the verifier after the certificate was fixed'}
    out['error_bound'] = bound
    per_point = sum(1 + (len(o['word']) * 8 if o['op'] == 'trace' else 0) for s in (c['lhs'], c['rhs']) for o in s)
    work = Work(limit)
    for t in range(k):
        work.charge(per_point)
        if ring == 'affine':
            pt = [_h(seed, t, i) % p for i in range(nv)]
            a, b = _eval(c['lhs'], pt, ring, p), _eval(c['rhs'], pt, ring, p)
        else:
            gens = [_sl2(seed, t, g, p) for g in range(nv)]
            inv = [(g[3], (-g[1]) % p, (-g[2]) % p, g[0]) for g in gens]
            a, b = _eval(c['lhs'], None, ring, p, gens, inv), _eval(c['rhs'], None, ring, p, gens, inv)
        if a != b:
            out.update({'verdict': 'refuted', 'first_difference_at_point': t, 'work': work.used})
            return out
    out['work'] = work.used
    out['verdict'] = 'no_difference_found'
    return out


# ---------------- Termination of a string rewriting system by natural matrices ----------------
SRS_ARROWS = ('->', '->=', '->|', '|->')


def check_srs_matrix_natural(c, limit=MAX_WORK):
    """Natural-matrix certificate for (relative top-) termination of a string rewriting system, in the
    Yolcu-Aaronson-Heule setting (github.com/emreyolcu/rewriting-collatz). The checker does its own exact
    integer arithmetic and does not use their code.

    Rules use the file convention: '->' strict, '->=' weak, '->|' strict and only at the right end of a word,
    '|->' strict and only at the left end of a word. Letters are single characters. A system may use '->|' or
    '|->' for its strict rules, not both. Every letter gets a d x d matrix M and a vector v over the natural
    numbers; the word s1..sn means x -> I(s1)(I(s2)(...I(sn)(x))), with the letters read from the end that the
    strict rules act on (the right end when the strict rules are '->|'; the words are then reversed).

    Facts verified: all entries are naturals; for every rule M(l) >= M(r) and v(l) >= v(r) componentwise
    (so I(l)(y) >= I(r)(y) for all y >= 0, and every rewrite step, inside any word, keeps the value of the whole
    word from growing). A strict end-only rule is *removable* when also v(l)[0] > v(r)[0]: its application lowers
    the first coordinate of the word's value at 0 by at least one, and no step raises any coordinate, so a
    derivation cannot use removable rules infinitely often. Removing them does not change whether the rest
    terminates relative to them. Plain strict rules '->' (not end-only) are accepted only when every letter has
    M[0][0] >= 1 (then a strict decrease survives any context); otherwise the certificate is rejected.
    Not covered: arctic and tropical matrices (rejected as unsupported)."""
    exact_keys(c, ('kind', 'dimension', 'rules', 'interpretation'), ('domain', 'removed'))
    req(c.get('domain', 'natural') == 'natural', 'Only natural-number matrices are supported by this checker', 'UNSUPPORTED')
    d = c['dimension']
    req(type(d) is int and 1 <= d <= 8, 'Dimension must be 1..8')
    rules = c['rules']
    req(type(rules) is list and 1 <= len(rules) <= 512, 'Bad rule list')
    parsed = []
    for r in rules:
        exact_keys(r, ('left', 'right', 'arrow'))
        l, rt, a = r['left'], r['right'], r['arrow']
        req(type(l) is str and type(rt) is str and 1 <= len(l) <= 64 and 1 <= len(rt) <= 64, 'Bad rule words')
        req(a in SRS_ARROWS, 'Bad arrow')
        parsed.append((l, rt, a))
    req(not ({a for _, _, a in parsed} >= {'->|', '|->'}), 'A system cannot mix right-end and left-end rules')
    reverse = any(a == '->|' for _, _, a in parsed)
    letters = set(''.join(l + rt for l, rt, _ in parsed))
    I = c['interpretation']
    req(type(I) is dict and set(I) >= letters and len(I) <= 128, 'Every letter of the rules needs an interpretation')
    mats = {}
    for ch, e in I.items():
        req(type(ch) is str and len(ch) == 1, 'Interpretation keys are single letters')
        exact_keys(e, ('M', 'v'))
        M = _matrix(e['M'], d, d, 8)
        v = e['v']
        req(type(v) is list and len(v) == d, 'Bad vector')
        v = [_int(x) for x in v]
        req(all(x >= 0 for r_ in M for x in r_) and all(x >= 0 for x in v), 'Entries must be natural numbers')
        mats[ch] = (M, v)
    work = Work(limit)

    def word(w):
        w = w[::-1] if reverse else w
        M, v = mats[w[0]]
        M = [row[:] for row in M]
        v = v[:]
        for ch in w[1:]:
            A, b = mats[ch]
            work.charge(d * d * d + d * d)
            # (M, v) o (A, b): x -> M(Ax + b) + v
            v = [sum(M[i][k] * b[k] for k in range(d)) + v[i] for i in range(d)]
            M = [[sum(M[i][k] * A[k][j] for k in range(d)) for j in range(d)] for i in range(d)]
        return M, v

    full_ok = all(mats[ch][0][0][0] >= 1 for ch in letters)
    removable, details = [], []
    for idx, (l, rt, a) in enumerate(parsed):
        (LM, Lv), (RM, Rv) = word(l), word(rt)
        if not (all(LM[i][j] >= RM[i][j] for i in range(d) for j in range(d)) and all(Lv[i] >= Rv[i] for i in range(d))):
            return {'ok': False, 'reason': 'rule %d does not decrease: %s %s %s' % (idx, l, a, rt), 'work': work.used}
        strict_val = Lv[0] > Rv[0]
        if a == '->':
            if not full_ok:
                return {'ok': False, 'reason': 'plain strict rule %d needs M[0][0] >= 1 for every letter' % idx, 'work': work.used}
            if strict_val:
                removable.append(idx)
        elif a in ('->|', '|->') and strict_val:
            removable.append(idx)
        details.append({'rule': idx, 'strict_value': bool(strict_val)})
    claimed = c.get('removed')
    if claimed is not None:
        req(type(claimed) is list and all(type(i) is int for i in claimed), 'Bad removed list')
        if not set(claimed) <= set(removable):
            return {'ok': False, 'reason': 'claimed removable rules %s are not all removable (computed %s)' % (sorted(set(claimed)), removable),
                    'work': work.used}
    remaining = [{'left': l, 'right': rt, 'arrow': a} for i, (l, rt, a) in enumerate(parsed) if i not in set(removable)]
    return {'ok': True, 'dimension': d, 'domain': 'natural', 'removable': removable, 'remaining_rules': remaining,
            'remaining_strict': sum(1 for r in remaining if r['arrow'] != '->='), 'work': max(1, work.used)}


def _parse_srs(rules):
    req(type(rules) is list and 1 <= len(rules) <= 512, 'Bad rule list')
    parsed = []
    for r in rules:
        exact_keys(r, ('left', 'right', 'arrow'))
        l, rt, a = r['left'], r['right'], r['arrow']
        req(type(l) is str and type(rt) is str and 1 <= len(l) <= 64 and 1 <= len(rt) <= 64, 'Bad rule words')
        req(a in SRS_ARROWS, 'Bad arrow')
        parsed.append((l, rt, a))
    return parsed


def check_srs_matrix_arctic(c, limit=MAX_WORK):
    """Arctic-matrix certificate (max-plus, entries in {-inf} + naturals; -inf is JSON null) for relative top-termination
    of a string rewriting system whose strict rules are all end-only ('->|' or '|->'); weak rules '->=' may occur anywhere.
    Plain strict rules '->' are rejected (UNSUPPORTED). Negative finite entries and tropical matrices are not supported.
    The checker does its own exact integer arithmetic.

    Words are read from the end the strict rules act on (reversed for '->|'); a word s1..sn is the map
    x -> I(s1)(I(s2)(...I(sn)(x))) with I(s)(x) = M_s (x) x (+) v_s, (+) = max, (x) = max-plus product, -inf least.
    Facts verified: for every rule M(l) >= M(r) and v(l) >= v(r) entrywise. All these maps are monotone, so I(l)(y) >= I(r)(y)
    for every y, and any rewrite step, inside any word, keeps V(w) = I(w)(bottom) (bottom = all -inf) from growing in any coordinate.
    A strict end-only rule is *removable* when in addition v(l)[0] is finite, v(l)[0] > v(r)[0] (-inf below every number) and for
    each column j either M(l)[0][j] > M(r)[0][j] or both are -inf. Then for every y the first coordinate of I(l)(y) exceeds that
    of I(r)(y): every term of the right side is beaten by the corresponding left term and v(l)[0] beats v(r)[0]. A strict step at
    the end of a word w = l u has V(w) = I(l)(I(u)(bottom)), so V[0] strictly drops, and V[0] never rises under any other step.
    V[0] lives in {-inf} + N, which has no infinite descending chain, so a removable rule is used only finitely often in any
    derivation; the other rules terminate relative to the system without it."""
    exact_keys(c, ('kind', 'dimension', 'rules', 'interpretation'), ('domain', 'removed'))
    req(c.get('domain', 'arctic') == 'arctic', 'Domain must be arctic', 'UNSUPPORTED')
    d = c['dimension']
    req(type(d) is int and 1 <= d <= 8, 'Dimension must be 1..8')
    parsed = _parse_srs(c['rules'])
    req(all(a != '->' for _, _, a in parsed), 'Plain strict rules are not supported for arctic certificates', 'UNSUPPORTED')
    req(not ({a for _, _, a in parsed} >= {'->|', '|->'}), 'A system cannot mix right-end and left-end rules')
    reverse = any(a == '->|' for _, _, a in parsed)
    letters = set(''.join(l + rt for l, rt, _ in parsed))
    I = c['interpretation']
    req(type(I) is dict and set(I) >= letters and len(I) <= 128, 'Every letter of the rules needs an interpretation')

    def ent(x):
        if x is None:
            return None
        x = _int(x)
        req(x >= 0, 'Arctic entries must be null (-inf) or natural numbers')
        return x
    mats = {}
    for ch, e in I.items():
        req(type(ch) is str and len(ch) == 1, 'Interpretation keys are single letters')
        exact_keys(e, ('M', 'v'))
        M = e['M']
        req(type(M) is list and len(M) == d and all(type(r_) is list and len(r_) == d for r_ in M), 'Bad matrix')
        v = e['v']
        req(type(v) is list and len(v) == d, 'Bad vector')
        mats[ch] = ([[ent(x) for x in r_] for r_ in M], [ent(x) for x in v])
    work = Work(limit)

    def mx(a, b):
        return b if a is None else a if b is None else max(a, b)

    def pl(a, b):
        return None if a is None or b is None else a + b

    def word(w):
        w = w[::-1] if reverse else w
        M, v = mats[w[0]]
        for ch in w[1:]:
            A, b = mats[ch]
            work.charge(d * d * d + d * d)
            nv = []
            for i in range(d):
                t = v[i]
                for k in range(d):
                    t = mx(t, pl(M[i][k], b[k]))
                nv.append(t)
            nM = []
            for i in range(d):
                row = []
                for j in range(d):
                    t = None
                    for k in range(d):
                        t = mx(t, pl(M[i][k], A[k][j]))
                    row.append(t)
                nM.append(row)
            M, v = nM, nv
        return M, v

    def ge(a, b):
        return b is None or (a is not None and a >= b)

    def gt(a, b):
        return a is not None and (b is None or a > b)
    removable = []
    for idx, (l, rt, a) in enumerate(parsed):
        (LM, Lv), (RM, Rv) = word(l), word(rt)
        if not (all(ge(LM[i][j], RM[i][j]) for i in range(d) for j in range(d)) and all(ge(Lv[i], Rv[i]) for i in range(d))):
            return {'ok': False, 'reason': 'rule %d does not decrease: %s %s %s' % (idx, l, a, rt), 'work': work.used}
        if a != '->=' and gt(Lv[0], Rv[0]) and all(gt(LM[0][j], RM[0][j]) or (LM[0][j] is None and RM[0][j] is None) for j in range(d)):
            removable.append(idx)
    claimed = c.get('removed')
    if claimed is not None:
        req(type(claimed) is list and all(type(i) is int for i in claimed), 'Bad removed list')
        if not set(claimed) <= set(removable):
            return {'ok': False, 'reason': 'claimed removable rules %s are not all removable (computed %s)' % (sorted(set(claimed)), removable),
                    'work': work.used}
    remaining = [{'left': l, 'right': rt, 'arrow': a} for i, (l, rt, a) in enumerate(parsed) if i not in set(removable)]
    return {'ok': True, 'dimension': d, 'domain': 'arctic', 'removable': removable, 'remaining_rules': remaining,
            'remaining_strict': sum(1 for r in remaining if r['arrow'] != '->='), 'work': max(1, work.used)}


def check_srs_loop(c, limit=MAX_WORK):
    """A cycle w ->+ w of a string rewriting system, replayed exactly. Rules use the file convention ('->' and '->=' anywhere,
    '->|' only at the right end, '|->' only at the left end). steps is a list of [rule index, position]: rule l -> r is applied
    to the current word at the character position (0-based) where l occurs. The final word must equal the start word and at least
    one step is needed. Repeating the cycle is an infinite derivation that uses every listed rule infinitely often, so it refutes
    termination of any system containing those rules; 'strict_rules' lists the indices of the strict ones used (arrow other
    than '->='): a system whose strict rules include one of them does not terminate relative to its weak rules."""
    exact_keys(c, ('kind', 'rules', 'start', 'steps'))
    parsed = _parse_srs(c['rules'])
    w = c['start']
    req(type(w) is str and 1 <= len(w) <= 4096, 'Bad start word')
    steps = c['steps']
    req(type(steps) is list and 1 <= len(steps) <= 100000, 'Bad steps')
    work = Work(limit)
    used = set()
    for n, st in enumerate(steps):
        req(type(st) is list and len(st) == 2 and all(type(x) is int for x in st), 'Bad step')
        idx, pos = st
        req(0 <= idx < len(parsed), 'Bad rule index')
        l, rt, a = parsed[idx]
        work.charge(len(w) + 1)
        if pos < 0 or w[pos:pos + len(l)] != l:
            return {'ok': False, 'reason': 'step %d: rule %d does not match at position %d' % (n, idx, pos), 'work': work.used}
        if a == '->|' and pos + len(l) != len(w):
            return {'ok': False, 'reason': 'step %d: right-end rule %d is not at the right end' % (n, idx), 'work': work.used}
        if a == '|->' and pos != 0:
            return {'ok': False, 'reason': 'step %d: left-end rule %d is not at the left end' % (n, idx), 'work': work.used}
        w = w[:pos] + rt + w[pos + len(l):]
        req(len(w) <= 4096, 'Word too long')
        used.add(idx)
    if w != c['start']:
        return {'ok': False, 'reason': 'the derivation does not return to the start word', 'work': work.used}
    return {'ok': True, 'cycle_length': len(steps), 'used_rules': sorted(used),
            'strict_rules': sorted(i for i in used if parsed[i][2] != '->='), 'work': max(1, work.used)}


CHECKERS = {'rank_gfp': check_rank_gfp, 'snf_z': check_snf_z, 'srs_matrix_natural': check_srs_matrix_natural,
            'srs_matrix_arctic': check_srs_matrix_arctic, 'srs_loop': check_srs_loop}


def check_certificate(cert, seed=None, work_limit=MAX_WORK):
    """Dispatch on cert['kind']. Malformed input raises Fault; a certificate that is well formed
    but wrong returns ok=False (rank, snf) or verdict 'refuted' (identity)."""
    req(type(cert) is dict and 'kind' in cert, 'Certificate must be an object with a kind')
    req(len(canonical(cert)) <= MAX_CERT_BYTES, 'Certificate too large', 'SIZE_LIMIT')
    kind = cert['kind']
    if kind == 'identity_gfp':
        res = check_identity_gfp(cert, seed, work_limit)
    elif kind in CHECKERS:
        res = CHECKERS[kind](cert, work_limit)
    elif kind in PH.CHECKERS:
        res = PH.CHECKERS[kind](cert, work_limit)
        res['cert_kind'], res['checker_version'] = kind, VERSION + '+' + PH.VERSION
        res['input_sha256'] = hashlib.sha256(canonical(cert).encode('ascii')).hexdigest()
        return res
    else:
        raise Fault('INVALID_INPUT', 'Unknown certificate kind')
    res['cert_kind'], res['checker_version'] = kind, VERSION
    res['input_sha256'] = hashlib.sha256(canonical(cert).encode('ascii')).hexdigest()
    return res
