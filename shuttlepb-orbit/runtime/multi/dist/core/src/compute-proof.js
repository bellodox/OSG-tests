// SPDX-License-Identifier: Apache-2.0
// Independent checker shared with the v0.2 worker; no registry or process access.
// Independent mathematical checker for portable OSG Compute proof bundles.
// BigInt arithmetic; polynomial reduction rather than the engine's Bostan-Mori.
import { assert, canon } from './compute-checks.js';
export function createProofVerifier(hashBytes) {
    const VERSION = 1, I = Array.from({ length: 32 }, (_, i) => i), MAX_MOD = 2147483647;
    const P = Object.fromEntries(Object.entries({ xor1: x => x ^ 1, xor5: x => x ^ 5, add2: x => (x + 2) & 31, sub2: x => (x + 30) & 31, rol: x => ((x * 2) & 31) + (x >= 16 ? 1 : 0), ror: x => Math.floor(x / 2) + 16 * (x % 2), tof: x => x % 4 === 3 ? x ^ 4 : x, swap: x => x - x % 4 + 2 * (x % 2) + Math.floor((x % 4) / 2) }).map(([k, f]) => [k, I.map(f)]));
    const sha = x => hashBytes(new TextEncoder().encode(canon(x)));
    const eq = (a, b) => assert.deepEqual(a, b);
    function keys(x, required) { assert(x && typeof x === 'object' && !Array.isArray(x)); eq(Object.keys(x).sort(), [...required].sort()); }
    function integer(x, lo, hi) { assert(Number.isSafeInteger(x) && lo <= x && x <= hi, 'integer bound'); return x; }
    function id(x) { assert(typeof x === 'string' && /^[0-9a-f]{64}$/.test(x), 'bad ID'); return x; }
    function idx(x) { assert(typeof x === 'string' && /^(0|[1-9][0-9]{0,59})$/.test(x), 'bad index'); return BigInt(x); }
    function vec(a, n, p) { assert(Array.isArray(a) && a.length === n, 'bad vector'); return a.map(x => BigInt(integer(x, 0, p - 1))); }
    function prime(p) { integer(p, 2, MAX_MOD); for (let q = 2; q * q <= p; q++)
        assert(p % q !== 0, 'not prime'); return BigInt(p); }
    function mod(x, p) { return ((x % p) + p) % p; }
    function table(a) { assert(Array.isArray(a) && a.length === 32); eq([...a].sort((a, b) => a - b), I); return a; }
    function permcompose(a, b) { return a.map(x => b[x]); }
    function inverse(a) { const b = []; a.forEach((v, i) => b[v] = i); return b; }
    function odd(a) { const seen = new Set(); let c = 0; for (let i = 0; i < 32; i++) {
        if (seen.has(i))
            continue;
        c++;
        for (let j = i; !seen.has(j); j = a[j])
            seen.add(j);
    } return (32 - c) % 2; }
    function evaluate(w) { assert(Array.isArray(w) && w.length <= 256); let a = I; for (const op of w) {
        assert(typeof op === 'string' && Object.hasOwn(P, op), 'unknown op');
        a = permcompose(a, P[op]);
    } return a; }
    function contextRefs(r) { assert(Array.isArray(r) && r.length <= 8); const seen = new Set(); for (const x of r) {
        keys(x, ['domain', 'graph_commit', 'element_id']);
        assert(typeof x.domain === 'string' && /^[a-z0-9][a-z0-9._-]{0,63}$/.test(x.domain));
        assert(typeof x.graph_commit === 'string' && /^(ROOT|c[0-9a-f]{64})$/.test(x.graph_commit));
        assert(typeof x.element_id === 'string' && /^[A-Za-z0-9:_.~-]{1,256}$/.test(x.element_id));
        seen.add(canon(x));
    } eq(r.map(canon), [...seen].sort()); }
    // Independently construct dense transitions. Prefix filtering also handles patterns
    // containing other forbidden patterns and duplicate targets canonicalized by engine.
    function model(m) {
        assert(m && typeof m === 'object');
        const p = prime(m.modulus);
        let A, v, r;
        if (m.kind === 'linear_observable') {
            keys(m, ['kind', 'matrix', 'left', 'right', 'modulus']);
            assert(Array.isArray(m.matrix) && m.matrix.length >= 1 && m.matrix.length <= 32);
            const n = m.matrix.length;
            A = m.matrix.map(row => vec(row, n, m.modulus));
            v = vec(m.left, n, m.modulus);
            r = vec(m.right, n, m.modulus);
        }
        else {
            keys(m, ['kind', 'patterns', 'modulus']);
            assert(m.kind === 'binary_avoidance');
            const w = m.patterns;
            assert(Array.isArray(w) && w.length >= 1 && w.length <= 16 && w.every(s => typeof s === 'string' && /^[01]{1,16}$/.test(s)));
            eq(w, [...new Set(w)].sort());
            const s = new Set(['']);
            for (const pat of w)
                for (let k = 1; k < pat.length; k++) {
                    const x = pat.slice(0, k);
                    if (!w.some(z => x.includes(z)))
                        s.add(x);
                }
            const states = [...s].sort((a, b) => a.length - b.length || (a < b ? -1 : a > b ? 1 : 0));
            const n = states.length;
            assert(n <= 128);
            A = Array.from({ length: n }, () => Array(n).fill(0n));
            v = Array(n).fill(0n);
            v[0] = 1n;
            r = Array(n).fill(1n);
            for (let i = 0; i < n; i++)
                for (const bit of ['0', '1']) {
                    const text = states[i] + bit;
                    if (w.some(z => text.endsWith(z)))
                        continue;
                    let j = 0;
                    for (let k = text.length; k >= 0; k--) {
                        const tail = text.slice(text.length - k);
                        if (s.has(tail)) {
                            j = states.indexOf(tail);
                            break;
                        }
                    }
                    A[i][j] = (A[i][j] + 1n) % p;
                }
        }
        return { A, v, r, p, n: A.length };
    }
    function rowmul(v, A, p) { return A[0].map((_, j) => v.reduce((z, x, i) => (z + x * A[i][j]) % p, 0n)); }
    function dot(v, r, p) { return v.reduce((z, x, i) => (z + x * r[i]) % p, 0n); }
    function matmul(A, B, p) { return A.map(row => rowmul(row, B, p)); }
    function fullNth(m, t) { let { A, v, r, p } = m; while (t > 0n) {
        if (t & 1n)
            v = rowmul(v, A, p);
        t >>= 1n;
        if (t)
            A = matmul(A, A, p);
    } return dot(v, r, p); }
    // Polynomial remainder x^t mod (x^d + c1*x^(d-1)+...+cd).
    function recurrenceNth(initial, c, t, p) {
        const d = initial.length;
        function multiply(a, b) { const z = Array(2 * d - 1).fill(0n); for (let i = 0; i < d; i++)
            for (let j = 0; j < d; j++)
                z[i + j] = mod(z[i + j] + a[i] * b[j], p); for (let k = z.length - 1; k >= d; k--) {
            for (let j = 1; j <= d; j++)
                z[k - j] = mod(z[k - j] - z[k] * c[j], p);
        } return z.slice(0, d); }
        let y = Array(d).fill(0n), x = Array(d).fill(0n);
        y[0] = 1n;
        if (d === 1)
            x[0] = mod(-c[1], p);
        else
            x[1] = 1n;
        while (t > 0n) {
            if (t & 1n)
                y = multiply(y, x);
            t >>= 1n;
            if (t)
                x = multiply(x, x);
        }
        return dot(y, initial, p);
    }
    // Independent batch check in the polynomial quotient, not the Python dense matrix ladder.
    function recurrenceBatch(initial, c, indices, p, limit) {
        const d = initial.length;
        const sorted = [...new Set(indices)].map(idx).sort((a, b) => a < b ? -1 : a > b ? 1 : 0);
        const powers = [];
        const one = Array(d).fill(0n);
        one[0] = 1n;
        const x = Array(d).fill(0n);
        if (d === 1)
            x[0] = mod(-c[1], p);
        else
            x[1] = 1n;
        powers.push(x);
        function multiply(a, b) { limit.charge(2 * d * d); const z = Array(2 * d - 1).fill(0n); for (let i = 0; i < d; i++)
            for (let j = 0; j < d; j++)
                z[i + j] += a[i] * b[j]; for (let k = z.length - 1; k >= d; k--) {
            const a = mod(z[k], p);
            for (let j = 1; j <= d; j++)
                z[k - j] -= a * c[j];
        } return z.slice(0, d).map(t => mod(t, p)); }
        function power(t) { let z = one; let i = 0; while (t > 0n) {
            if (i === powers.length)
                powers.push(multiply(powers[i - 1], powers[i - 1]));
            if (t & 1n)
                z = multiply(z, powers[i]);
            t >>= 1n;
            i++;
        } return z; }
        const values = new Map();
        let prev = null, z = null;
        for (const t of sorted) {
            if (prev !== null && t - prev <= 4096n && (t - prev) * BigInt(d) <= BigInt(Math.max(1, t.toString(2).replaceAll('0', '').length) * 2 * d * d)) {
                while (prev < t) {
                    limit.charge(d);
                    const tail = z[d - 1];
                    z = [0n, ...z.slice(0, d - 1)].map((a, i) => mod(a - tail * c[d - i], p));
                    prev++;
                }
            }
            else
                z = power(t);
            limit.charge(d);
            values.set(t.toString(), dot(z, initial, p));
            prev = t;
        }
        return values;
    }
    // Audit work limit for untrusted bundles. Node subprocess should also have a host timeout.
    class Limit {
        constructor(max = 30_000_000) { this.max = max; this.used = 0; }
        charge(n) { this.used += n; assert(this.used <= this.max, 'verification work limit exceeded'); }
    }
    function verifyRecords(records, byId, compiled, limit) {
        let dependencies = 0;
        for (const rec of records) {
            keys(rec, ['id', 'body']);
            id(rec.id);
            const b = rec.body;
            keys(b, ['version', 'kind', 'data', 'depends_on', 'context_refs']);
            assert.equal(b.version, VERSION);
            assert.equal(sha(b), rec.id, 'capability digest');
            assert(!byId.has(rec.id));
            contextRefs(b.context_refs);
            assert(Array.isArray(b.depends_on) && b.depends_on.length <= 2);
            for (const d of b.depends_on) {
                id(d);
                assert(byId.has(d), 'missing dependency');
            }
            dependencies += b.depends_on.length;
            const data = b.data;
            if (b.kind === 'program') {
                keys(data, ['word', 'table']);
                limit.charge(32 * (data.word.length + 1));
                eq(evaluate(data.word), table(data.table));
                if (b.depends_on.length) {
                    assert.equal(b.depends_on.length, 2);
                    const [a, c] = b.depends_on.map(x => byId.get(x).body);
                    assert.equal(a.kind, 'program');
                    assert.equal(c.kind, 'program');
                    eq(data.word, [...a.data.word, ...c.data.word]);
                    eq(data.table, permcompose(a.data.table, c.data.table));
                }
            }
            else {
                assert(['transition', 'recurrence'].includes(b.kind));
                keys(data, b.kind === 'transition' ? ['model', 'state_count'] : ['model', 'state_count', 'coefficients', 'initial']);
                const m = model(data.model);
                assert.equal(data.state_count, m.n);
                compiled.set(rec.id, m);
                if (b.kind === 'transition')
                    assert.equal(b.depends_on.length, 0);
                else {
                    assert(b.depends_on.length <= 1);
                    if (b.depends_on.length) {
                        const a = byId.get(b.depends_on[0]).body;
                        assert.equal(a.kind, 'transition');
                        eq(a.data.model, data.model);
                    }
                    assert(Array.isArray(data.initial) && data.initial.length >= 1 && data.initial.length <= m.n);
                    const d = data.initial.length;
                    const init = vec(data.initial, d, data.model.modulus), c = vec(data.coefficients, d + 1, data.model.modulus);
                    assert.equal(c[0], 1n);
                    // Instead of using Berlekamp-Massey, generate the D+d exact dense scalar values.
                    let v = m.v;
                    const sample = [];
                    limit.charge((m.n + d) * (m.n * m.n + m.n + d));
                    for (let i = 0; i < m.n + d; i++) {
                        sample.push(dot(v, m.r, m.p));
                        v = rowmul(v, m.A, m.p);
                    }
                    eq(init, sample.slice(0, d));
                    for (let t = d; t < m.n + d; t++)
                        assert.equal(mod(c.reduce((z, x, j) => z + x * sample[t - j], 0n), m.p), 0n, 'recurrence residual');
                }
            }
            byId.set(rec.id, rec);
        }
        return dependencies;
    }
    function verifyBundle(proof, limit = new Limit()) {
        keys(proof, ['id', 'version', 'capabilities', 'claims']);
        id(proof.id);
        assert.equal(proof.version, VERSION);
        const { id: h, ...body } = proof;
        assert.equal(sha(body), h, 'bundle digest');
        assert(Array.isArray(proof.capabilities) && proof.capabilities.length <= 128 && Array.isArray(proof.claims) && proof.claims.length <= 2048);
        assert(proof.capabilities.length + proof.claims.length > 0, 'empty proof bundle');
        const byId = new Map(), compiled = new Map();
        let dependencies = 0;
        dependencies = verifyRecords(proof.capabilities, byId, compiled, limit);
        const batches = new Map(), answers = new Map();
        for (const c of proof.claims)
            if (c && c.kind === 'scalar' && byId.get(c.capability_id)?.body.kind === 'recurrence') {
                const a = batches.get(c.capability_id) || [];
                a.push(c.index);
                batches.set(c.capability_id, a);
            }
        for (const [id, indices] of batches)
            if (indices.length >= 4) {
                const d = byId.get(id).body.data;
                answers.set(id, recurrenceBatch(d.initial.map(BigInt), d.coefficients.map(BigInt), indices, BigInt(d.model.modulus), limit));
            }
        for (const c of proof.claims) {
            assert(c && typeof c === 'object');
            if (c.kind === 'impossible') {
                keys(c, ['kind', 'left', 'right']);
                assert(Object.values(P).every(a => odd(a) === 0));
                assert.equal(odd(permcompose(inverse(table(c.left)), table(c.right))), 1);
                continue;
            }
            assert(byId.has(id(c.capability_id)), 'unknown claim capability');
            const b = byId.get(c.capability_id).body, d = b.data;
            if (c.kind === 'relation') {
                keys(c, ['kind', 'capability_id', 'left', 'right']);
                assert.equal(b.kind, 'program');
                eq(permcompose(table(c.left), d.table), table(c.right));
            }
            else if (c.kind === 'program_eval') {
                keys(c, ['kind', 'capability_id', 'input', 'value']);
                assert.equal(b.kind, 'program');
                assert.equal(d.table[integer(c.input, 0, 31)], integer(c.value, 0, 31));
            }
            else {
                assert.equal(c.kind, 'scalar');
                keys(c, ['kind', 'capability_id', 'index', 'value']);
                assert(['transition', 'recurrence'].includes(b.kind));
                const m = compiled.get(c.capability_id), t = idx(c.index);
                let expected;
                if (b.kind === 'recurrence' && answers.has(c.capability_id)) {
                    expected = answers.get(c.capability_id).get(c.index);
                }
                else if (b.kind === 'recurrence') {
                    const order = d.initial.length;
                    limit.charge(Math.max(1, t.toString(2).length) * 4 * order * order);
                    expected = recurrenceNth(d.initial.map(BigInt), d.coefficients.map(BigInt), t, m.p);
                }
                else {
                    limit.charge(Math.max(1, t.toString(2).length) * m.n ** 3);
                    expected = fullNth(m, t);
                }
                assert.equal(BigInt(integer(c.value, 0, d.model.modulus - 1)), expected, 'scalar answer mismatch');
            }
        }
        return { verified: true, bundle_id: proof.id, capabilities: byId.size, dependencies, claims: proof.claims.length, checker: 'independent-js-bigint-polynomial-reduction', context_refs_verified: false, estimated_checker_work: limit.used };
    }
    // Only the returned closure owns already checked dependencies and cumulative work.
    verifyBundle.createJournalChecker = () => {
        const byId = new Map(), compiled = new Map(), limit = new Limit();
        return rec => { verifyRecords([rec], byId, compiled, limit); compiled.clear(); };
    };
    return verifyBundle;
}
