// SPDX-License-Identifier: Apache-2.0
// Portable capability journal. Numerical verification is deliberately sample-based,
// never an exact proof of all real parameter values. No caller executable code.
import { assert, canon, decodeBase64 } from './compute-checks.js';
import { createProofVerifier } from './compute-proof.js';
export function createPortableVerifier(hashBytes) {
    const verifyBundle = createProofVerifier(hashBytes);
    const VERSION = 'compute-capability-v2';
    const MAX = 64 * 1024 * 1024, ASSET = 8 * 1024 * 1024, TOL = 1e-9;
    const digest = x => hashBytes(x);
    const sha = x => digest(new TextEncoder().encode(canon(x)));
    const eq = (a, b) => assert.equal(canon(a), canon(b));
    const keys = (x, ks) => { assert(x && typeof x === 'object' && !Array.isArray(x)); eq(Object.keys(x).sort(), [...ks].sort()); };
    const int = (x, l, h) => { assert(Number.isSafeInteger(x) && l <= x && x <= h, 'integer bound'); return x; };
    const id = x => { assert(typeof x === 'string' && /^[a-f0-9]{64}$/.test(x), 'digest'); return x; };
    const prod = x => x.reduce((a, b) => a * b, 1);
    const arr = (x, l, h) => { assert(Array.isArray(x) && x.length >= l && x.length <= h, 'array bound'); return x; };
    const axis = x => { assert(typeof x === 'string' && /^[a-z][a-z0-9_]{0,31}$/.test(x), 'axis'); return x; };
    function context(r) { arr(r, 0, 8); for (const x of r) {
        keys(x, ['domain', 'graph_commit', 'element_id']);
        assert(/^[a-z0-9][a-z0-9._-]{0,63}$/.test(x.domain) && typeof x.domain === 'string');
        assert(typeof x.graph_commit === 'string' && /^(ROOT|c[0-9a-f]{64})$/.test(x.graph_commit));
        assert(typeof x.element_id === 'string' && /^[A-Za-z0-9:_.~-]{1,256}$/.test(x.element_id));
    } eq(r.map(canon), [...new Set(r.map(canon))].sort()); }
    function model(m) { keys(m, ['kind', 'qubits', 'axes', 'gates', 'masks']); assert.equal(m.kind, 'rotation_family'); int(m.qubits, 1, 12); arr(m.axes, 0, 12).forEach(axis); assert.equal(new Set(m.axes).size, m.axes.length); const used = new Set(); for (const g of arr(m.gates, 0, 256)) {
        assert(g && typeof g === 'object');
        if (g.op === 'ry') {
            const v = Object.hasOwn(g, 'axis');
            keys(g, v ? ['op', 'target', 'axis'] : ['op', 'target', 'angle_urad']);
            if (v) {
                assert(m.axes.includes(axis(g.axis)));
                used.add(g.axis);
            }
            else
                int(g.angle_urad, -100000000, 100000000);
        }
        else {
            assert(['cx', 'cz'].includes(g.op));
            keys(g, ['op', 'target', 'control']);
            int(g.control, 0, m.qubits - 1);
            assert.notEqual(g.target, g.control);
        }
        int(g.target, 0, m.qubits - 1);
    } assert.equal(used.size, m.axes.length); arr(m.masks, 1, 16).forEach(x => int(x, 0, (1 << m.qubits) - 1)); assert.equal(new Set(m.masks).size, m.masks.length); return m; }
    const degrees = (m, step = m.gates.length) => m.axes.map(a => m.gates.slice(0, step).filter(g => g.axis === a).length);
    function cone(m, mask) { const qs = new Set(); for (let i = 0; i < m.qubits; i++)
        if (mask & (1 << i))
            qs.add(i); const gs = []; for (let i = m.gates.length - 1; i >= 0; i--) {
        const g = m.gates[i];
        if (qs.has(g.target) || (g.op !== 'ry' && qs.has(g.control))) {
            qs.add(g.target);
            if (g.op !== 'ry')
                qs.add(g.control);
            gs.push(g);
        }
    } gs.reverse(); const ix = [...qs].sort((a, b) => a - b), remap = x => ix.indexOf(x); return { kind: 'rotation_family', qubits: Math.max(1, ix.length), axes: m.axes.filter(a => gs.some(g => g.axis === a)), gates: gs.map(g => ({ ...g, target: remap(g.target), ...(g.op === 'ry' ? {} : { control: remap(g.control) }) })), masks: [ix.reduce((v, q, j) => v + ((mask >> q & 1) << j), 0)] }; }
    const prefix = (m, step) => sha({ qubits: m.qubits, gates: m.gates.slice(0, step) });
    function budget() { let used = 0; return n => { used += n; assert(used <= 100000000, 'numeric verification work limit'); }; }
    function descriptor(d, shape, assets, referenced, charge) { keys(d, ['digest', 'shape', 'bytes']); id(d.digest); eq(d.shape, shape); arr(shape, 1, 13).forEach(x => int(x, 1, 4096)); assert.equal(d.bytes, 8 * prod(shape)); int(d.bytes, 8, ASSET); const buf = assets.get(d.digest); assert(buf && buf.byteLength === d.bytes, 'missing asset'); referenced.add(d.digest); charge(buf.byteLength / 8); return { shape, buf }; }
    function evalTensor(asset, point, charge) { const { shape, buf } = asset, D = shape.at(-1), ds = shape.slice(0, -1).map(s => s - 1), out = new Float64Array(D), terms = prod(shape.slice(0, -1)); charge(terms * (D + ds.length)); const w = ds.map((d, i) => Array.from({ length: d + 1 }, (_, k) => Math.cos(point[i] / 2e6) ** (d - k) * Math.sin(point[i] / 2e6) ** k)); for (let j = 0; j < terms; j++) {
        let i = j, f = 1;
        for (let k = ds.length - 1; k >= 0; k--) {
            const n = ds[k] + 1;
            f *= w[k][i % n];
            i = Math.floor(i / n);
        }
        for (let k = 0; k < D; k++)
            out[k] += f * buf.getFloat64(8 * (j * D + k), true);
    } return out; }
    function close(a, b, charge) { assert.equal(a.length, b.length); charge(a.length); for (let i = 0; i < a.length; i++)
        assert(Number.isFinite(a[i]) && Number.isFinite(b[i]) && Math.abs(a[i] - b[i]) <= TOL, 'numeric sample mismatch'); }
    function start(m) { const z = new Float64Array(1 << m.qubits); z[0] = 1; return z; }
    function step(z, g, m, point, charge) { charge(z.length); const t = 1 << g.target; if (g.op === 'ry') {
        const a = Object.hasOwn(g, 'axis') ? point[m.axes.indexOf(g.axis)] : g.angle_urad, c = Math.cos(a / 2e6), s = Math.sin(a / 2e6);
        for (let i = 0; i < z.length; i++)
            if (!(i & t)) {
                const x = z[i], y = z[i | t];
                z[i] = c * x - s * y;
                z[i | t] = s * x + c * y;
            }
    }
    else {
        const c = 1 << g.control;
        for (let i = 0; i < z.length; i++)
            if ((i & c) && !(i & t)) {
                if (g.op === 'cx') {
                    const x = z[i];
                    z[i] = z[i | t];
                    z[i | t] = x;
                }
                else
                    z[i | t] = -z[i | t];
            }
    } }
    function obs(z, m, charge) { charge(z.length * m.masks.length); return m.masks.map(mask => { let total = 0; for (let i = 0; i < z.length; i++) {
        let x = i & mask, p = 0;
        while (x) {
            p ^= 1;
            x &= x - 1;
        }
        total += (p ? -1 : 1) * z[i] * z[i];
    } return total; }); }
    function checkFamily(rec, seen, assets, refs, charge) {
        const b = rec.body, d = b.data;
        keys(d, ['model', 'kernel', 'representation', 'degrees', 'supports', 'basis', 'response', 'components', 'checkpoints', 'reused_prefix_gates', 'sample_checks']);
        const m = model(d.model), ds = degrees(m), D = 1 << m.qubits;
        assert.equal(d.kernel, 'rotation-family-1');
        assert(['symbolic', 'factorized', 'direct'].includes(d.representation));
        eq(d.degrees, ds);
        const cones = m.masks.map(x => cone(m, x));
        eq(d.supports, cones.map(c => c.axes));
        int(d.sample_checks, 1, 8);
        const cp = new Map();
        let total = 0, last = -1;
        for (const c of arr(d.checkpoints, 1, 32)) {
            keys(c, ['step', 'prefix_hash', 'asset']);
            int(c.step, last + 1, m.gates.length);
            last = c.step;
            assert.equal(c.prefix_hash, prefix(m, c.step));
            const a = descriptor(c.asset, [...degrees(m, c.step).map(x => x + 1), D], assets, refs, charge);
            cp.set(c.step, a);
            total += c.asset.bytes;
        }
        assert(total <= ASSET);
        const first = m.gates.findIndex(g => Object.hasOwn(g, 'axis')), fixed = first < 0 ? m.gates.length : first;
        assert(cp.has(fixed));
        int(d.reused_prefix_gates, 0, m.gates.length);
        assert(b.depends_on.length <= 1);
        if (b.depends_on.length) {
            const prior = seen.get(b.depends_on[0]);
            assert(prior.body.kind === 'rotation_family' && d.reused_prefix_gates > 0);
            assert(prior.body.data.checkpoints.some(x => x.step === d.reused_prefix_gates && x.prefix_hash === prefix(m, x.step)));
        }
        else
            assert.equal(d.reused_prefix_gates, 0);
        let basis = null, response = null;
        const comp = [];
        if (d.representation === 'symbolic') {
            basis = descriptor(d.basis, [...ds.map(x => x + 1), D], assets, refs, charge);
            response = descriptor(d.response, [...ds.map(x => 2 * x + 1), m.masks.length], assets, refs, charge);
        }
        else {
            assert.equal(d.basis, null);
            assert.equal(d.response, null);
        }
        if (d.representation === 'factorized') {
            eq(arr(d.components, m.masks.length, m.masks.length).map(x => x.mask), m.masks);
            for (let i = 0; i < cones.length; i++) {
                const c = d.components[i], cm = cones[i];
                keys(c, ['mask', 'model_hash', 'response']);
                assert.equal(c.model_hash, sha(cm));
                comp.push(descriptor(c.response, [...degrees(cm).map(x => 2 * x + 1), 1], assets, refs, charge));
            }
        }
        else
            eq(d.components, []);
        // Four reproducible probes, including every retained checkpoint and basis.
        // This catches many corrupt or forged numerical assets, not every possible one.
        for (let s = 0; s < 4; s++) {
            const point = m.axes.map((a, i) => s === 0 ? 0 : ((parseInt(sha([rec.id, s, i]).slice(0, 8), 16) % 6000001) - 3000000));
            const z = start(m);
            if (cp.has(0))
                close(evalTensor(cp.get(0), point, charge), z, charge);
            for (let i = 0; i < m.gates.length; i++) {
                step(z, m.gates[i], m, point, charge);
                if (cp.has(i + 1))
                    close(evalTensor(cp.get(i + 1), point, charge), z, charge);
            }
            const expected = obs(z, m, charge);
            if (basis)
                close(evalTensor(basis, point, charge), z, charge);
            if (response) {
                close(evalTensor(response, point, charge), expected, charge);
                for (let j = 0; j < m.masks.length; j++) {
                    const p = point.map((x, i) => d.supports[j].includes(m.axes[i]) ? x : 0);
                    close([evalTensor(response, p, charge)[j]], [expected[j]], charge);
                }
            }
            for (let j = 0; j < comp.length; j++)
                close(evalTensor(comp[j], cones[j].axes.map(a => point[m.axes.indexOf(a)]), charge), [expected[j]], charge);
        }
    }
    function createJournalVerifier() {
        const seen = new Map(), assets = new Map(), refs = new Set(), records = [];
        const charge = budget(), checkExact = verifyBundle.createJournalChecker();
        let numeric = 0, bytes = 0, exact = 0, characters = 0, failed = false;
        function append(text) {
            assert(!failed, 'verifier previously failed');
            try {
                assert(typeof text === 'string' && characters + text.length <= MAX && text.endsWith('\n') && !/[^\x00-\x7f]/.test(text), 'journal size/encoding');
                const lines = text.slice(0, -1).split('\n');
                arr(lines, 1, 512);
                assert(records.length + lines.length <= 512, 'journal record limit');
                characters += text.length;
                for (const line of lines) {
                    const row = JSON.parse(line);
                    eq(canon(row), line);
                    keys(row, ['version', 'record', 'assets']);
                    assert.equal(row.version, VERSION);
                    const r = row.record;
                    keys(r, ['id', 'body']);
                    id(r.id);
                    assert(!seen.has(r.id) && sha(r.body) === r.id, 'capability identity');
                    const b = r.body;
                    keys(b, ['version', 'kind', 'data', 'depends_on', 'context_refs']);
                    assert(canon(b).length <= 65536, 'capability manifest size');
                    assert.equal(b.version, 1);
                    context(b.context_refs);
                    arr(b.depends_on, 0, 2);
                    for (const dep of b.depends_on) {
                        id(dep);
                        assert(seen.has(dep), 'missing dependency');
                    }
                    const introduced = [];
                    for (const a of arr(row.assets, 0, 50)) {
                        keys(a, ['digest', 'base64']);
                        id(a.digest);
                        assert(!assets.has(a.digest) && typeof a.base64 === 'string' && a.base64.length <= Math.ceil(ASSET / 3) * 4);
                        const v = decodeBase64(a.base64, ASSET);
                        assert(v.length % 8 === 0 && digest(v) === a.digest, 'asset digest/encoding');
                        charge(v.length / 8);
                        const view = new DataView(v.buffer, v.byteOffset, v.byteLength);
                        for (let k = 0; k < v.length; k += 8)
                            assert(Number.isFinite(view.getFloat64(k, true)), 'nonfinite coefficient');
                        bytes += v.length;
                        assert(bytes <= MAX);
                        assets.set(a.digest, view);
                        introduced.push(a.digest);
                    }
                    if (b.kind === 'rotation_family') {
                        checkFamily(r, seen, assets, refs, charge);
                        numeric++;
                    }
                    else {
                        eq(row.assets, []);
                        checkExact(r);
                        exact++;
                    }
                    assert(introduced.every(h => refs.has(h)), 'unreferenced assets in record');
                    seen.set(r.id, r);
                    records.push({ id: r.id, type: 'capability', props: { artifact_hash: r.id, capability_kind: b.kind, verification: b.kind === 'rotation_family' ? 'numeric_sample_checked' : 'exact_verified', ...(b.kind === 'rotation_family' ? { qubits: b.data.model.qubits, axes: b.data.model.axes, representation: b.data.representation } : {}), context_refs: b.context_refs }, links: b.depends_on.map((to, i) => ({ to, role: `dependency_${i}` })) });
                }
                assert.equal(refs.size, assets.size, 'unreferenced assets');
                return { format: 'capability-journal', head: records.at(-1).id, records: structuredClone(records), counts: { entries: records.length, exact_capabilities: exact, numeric_families: numeric, numeric_sample_checks: 4 * numeric, assets: assets.size, asset_bytes: bytes }, replayFiles: {} };
            }
            catch (error) {
                failed = true;
                throw error;
            }
        }
        return { append };
    }
    function verifyPortableJournal(text) { return createJournalVerifier().append(text); }
    function verifyProofJournal(text) {
        assert(typeof text === 'string' && text.length <= MAX && text.endsWith('\n') && !/[^\x00-\x7f]/.test(text), 'proof journal size/encoding');
        const lines = text.slice(0, -1).split('\n');
        arr(lines, 1, 16);
        const records = [], seen = new Set();
        let head = 'ROOT', claims = 0, work = 0;
        for (const line of lines) {
            const proof = JSON.parse(line);
            eq(canon(proof), line);
            assert(!seen.has(proof.id), 'duplicate proof bundle');
            const verified = verifyBundle(proof);
            work += verified.estimated_checker_work;
            assert(work <= 100000000, 'proof journal work limit');
            seen.add(proof.id);
            const local = x => sha([proof.id, x]);
            for (const r of proof.capabilities)
                records.push({ id: local(r.id), type: 'capability', props: { artifact_hash: r.id, capability_kind: r.body.kind, verification: 'exact_verified', context_refs: r.body.context_refs }, links: r.body.depends_on.map((to, i) => ({ to: local(to), role: `dependency_${i}` })) });
            records.push({ id: proof.id, type: 'receipt', props: { proof_id: proof.id, verification: 'exact_verified', claims: verified.claims, capabilities: verified.capabilities }, links: [...proof.capabilities.map(r => ({ to: local(r.id), role: 'references' })), ...(head === 'ROOT' ? [] : [{ to: head, role: 'previous' }])] });
            head = proof.id;
            claims += verified.claims;
        }
        return { format: 'proof-journal', head, records, counts: { bundles: seen.size, exact_claims: claims }, replayFiles: {} };
    }
    return { verifyPortableJournal, verifyProofJournal, createJournalVerifier };
}
