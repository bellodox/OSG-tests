// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
// Independent exact replay. No solver output or cached witness is trusted.
const canon = x => x === null || typeof x !== 'object' ? JSON.stringify(x) :
    Array.isArray(x) ? '[' + x.map(canon).join(',') + ']' :
        '{' + Object.keys(x).sort().map(k => JSON.stringify(k) + ':' + canon(x[k])).join(',') + '}';
const need = (x, msg = 'Invalid exact receipt') => { if (!x)
    throw new Error(msg); };
const keys = (x, k) => need(x && !Array.isArray(x) && typeof x === 'object' && Object.keys(x).sort().join(',') === k.split(',').sort().join(','));
const int = (n, a, b) => need(Number.isSafeInteger(n) && n >= a && n <= b);
const list = (x, a, b) => need(Array.isArray(x) && x.length >= a && x.length <= b);
const gcd = (a, b) => { a = a < 0n ? -a : a; while (b !== 0n) {
    [a, b] = [b, a % b];
} return a; };
const rat = (a, b) => { need(b > 0n); let g = gcd(a, b); return [a / g, b / g]; };
const parse = x => { list(x, 2, 2); need(x.every(s => typeof s === 'string' && /^-?(0|[1-9][0-9]{0,59})$/.test(s))); let p = rat(BigInt(x[0]), BigInt(x[1])); need(canon(p.map(String)) === canon(x)); return p; };
const add = (x, y) => rat(x[0] * y[1] + y[0] * x[1], x[1] * y[1]);
const mul = (x, y) => rat(x[0] * y[0], x[1] * y[1]);
const cmp = (x, y) => x[0] * y[1] < y[0] * x[1] ? -1 : x[0] * y[1] > y[0] * x[1] ? 1 : 0;
const neg = x => [-x[0], x[1]];
function interval(b, charge, adaptive = false) {
    keys(b, adaptive ? 'kind,coefficients,domain,leaves,bounds' : 'kind,coefficients,domain,parts,bounds');
    list(b.coefficients, 1, 33);
    list(b.domain, 2, 2);
    if (!adaptive)
        int(b.parts, 1, 256);
    const c = b.coefficients.map(parse), [a, z] = b.domain.map(parse);
    need(cmp(a, z) <= 0);
    const delta = add(z, neg(a)), at = (i, n) => add(a, mul(delta, rat(BigInt(i), BigInt(n))));
    let cells;
    if (adaptive) {
        const p = b.leaves;
        list(p, 1, 256);
        need(p.every(x => typeof x === 'string' && /^[01]{0,32}$/.test(x)));
        need(canon([...new Set(p)].sort()) === canon(p) && p.every((x, i) => i === 0 || !x.startsWith(p[i - 1])) && p.reduce((n, x) => n + 2 ** (32 - x.length), 0) === 2 ** 32, 'Invalid adaptive partition');
        cells = p.map(x => { const i = parseInt(x || '0', 2), n = 2 ** x.length; return [at(i, n), at(i + 1, n)]; });
    }
    else
        cells = Array.from({ length: b.parts }, (_, i) => [at(i, b.parts), at(i + 1, b.parts)]);
    let low, high;
    for (const [l, h] of cells) {
        let lo = c.at(-1), hi = lo;
        for (let j = c.length - 2; j >= 0; j--) {
            charge(4);
            const p = [mul(lo, l), mul(lo, h), mul(hi, l), mul(hi, h)].sort(cmp);
            lo = add(p[0], c[j]);
            hi = add(p[3], c[j]);
        }
        if (low === undefined || cmp(lo, low) < 0)
            low = lo;
        if (high === undefined || cmp(hi, high) > 0)
            high = hi;
    }
    need(canon(b.bounds) === canon([low.map(String), high.map(String)]), 'Interval arithmetic mismatch');
}
function field(b, charge, wide = false, partitions, modelId) {
    keys(b, 'kind,model,evidence,event,normalizer,event_weight,probability');
    const m = b.model;
    keys(m, 'variables,factors');
    list(m.variables, 1, 64);
    list(m.factors, 1, 64);
    const vs = m.variables;
    need(vs.every(v => typeof v === 'string' && /^[A-Za-z][A-Za-z0-9_]{0,31}$/.test(v)) && canon([...new Set(vs)].sort()) === canon(vs));
    for (const f of m.factors) {
        keys(f, 'scope,weights');
        list(f.scope, 0, 12);
        need(f.scope.every(v => vs.includes(v)) && canon([...new Set(f.scope)].sort()) === canon(f.scope));
        list(f.weights, 2 ** f.scope.length, 2 ** f.scope.length);
        f.weights.forEach(w => int(w, 0, wide ? Number.MAX_SAFE_INTEGER : 1000000));
    }
    need(canon(m.factors.map(canon).sort()) === canon(m.factors.map(canon)));
    for (const e of [b.evidence, b.event]) {
        need(e && typeof e === 'object' && !Array.isArray(e));
        for (const [k, v] of Object.entries(e)) {
            need(vs.includes(k));
            int(v, 0, 1);
        }
    }
    function evaluate(e) {
        const key = canon({ modelId, e });
        if (partitions.has(key)) {
            charge(1);
            return partitions.get(key);
        }
        let f = m.factors.map(x => ({ s: x.scope, w: x.weights.map(BigInt) }));
        for (const v of vs)
            f.push({ s: [v], w: !Object.hasOwn(e, v) ? [1n, 1n] : e[v] === 0 ? [1n, 0n] : [0n, 1n] });
        const pending = new Set(vs);
        while (pending.size) {
            const plans = [...pending].map(v => { const group = f.filter(x => x.s.includes(v)); return { v, group, u: [...new Set(group.flatMap(x => x.s))].sort() }; });
            plans.sort((x, y) => x.u.length - y.u.length || (x.v < y.v ? -1 : 1));
            const { v, group, u } = plans[0];
            need(u.length <= 12, 'Field width limit');
            charge((2 ** u.length) * group.length);
            const s = u.filter(x => x !== v), w = Array(2 ** s.length).fill(0n);
            const pos = group.map(x => x.s.map(k => u.indexOf(k))), outpos = s.map(k => u.indexOf(k));
            const index = (i, p) => p.reduce((n, k, j) => n + (((i >> k) & 1) << j), 0);
            for (let i = 0; i < 2 ** u.length; i++) {
                let t = 1n;
                for (let j = 0; j < group.length; j++)
                    t *= group[j].w[index(i, pos[j])];
                w[index(i, outpos)] += t;
            }
            f = f.filter(x => !x.s.includes(v));
            f.push({ s, w });
            pending.delete(v);
        }
        const result = f.reduce((z, x) => z * x.w[0], 1n);
        partitions.set(key, result);
        return result;
    }
    const z = evaluate(b.evidence), n = Object.entries(b.event).some(([k, v]) => Object.hasOwn(b.evidence, k) && b.evidence[k] !== v) ? 0n : evaluate({ ...b.evidence, ...b.event });
    need(b.normalizer === String(z) && b.event_weight === String(n) && canon(b.probability) === canon(z === 0n ? null : rat(n, z).map(String)), 'Field arithmetic mismatch');
}
function expandCompact(text, hash) {
    const lines = text.split('\n');
    need(lines.pop() === '', 'Compact journal requires final newline');
    list(lines, 1, 256);
    const models = new Map(), used = new Set(), out = [];
    let bytes = 0;
    for (const line of lines) {
        const r = JSON.parse(line);
        need(line === canon(r) && r.version === 'osg-exact-compact-v1');
        if (r.type === 'model') {
            keys(r, 'version,type,id,kind,model');
            need(['field', 'polynomial_interval', 'adaptive_interval'].includes(r.kind));
            need(!models.has(r.id) && r.id === hash(new TextEncoder().encode(canon({ kind: r.kind, model: r.model }))), 'Invalid model definition');
            if (r.kind !== 'field')
                keys(r.model, 'coefficients');
            models.set(r.id, r);
        }
        else {
            keys(r, 'version,type,id,receipt_version,model_id,body');
            need(r.type === 'receipt' && models.has(r.model_id), 'Missing model');
            const m = models.get(r.model_id), key = m.kind === 'field' ? 'model' : 'coefficients';
            need(r.body && typeof r.body === 'object' && !Array.isArray(r.body) && r.body.kind === m.kind && !Object.hasOwn(r.body, key));
            const body = { ...r.body, [key]: key === 'model' ? m.model : m.model.coefficients };
            const row = canon({ id: r.id, version: r.receipt_version, body });
            bytes += row.length + 1;
            need(bytes <= 16 * 1024 * 1024, 'Expanded journal size limit');
            out.push(row);
            used.add(r.model_id);
        }
    }
    need(used.size === models.size, 'Unused model definition');
    list(out, 1, 128);
    return out.join('\n') + '\n';
}
export function verifyExactV5(text, hash) {
    need(typeof text === 'string' && text.length <= 16 * 1024 * 1024 && /^[\x00-\x7f]+$/.test(text));
    if (JSON.parse(text.split('\n', 1)[0]).version === 'osg-exact-compact-v1')
        text = expandCompact(text, hash);
    const ls = text.trim().split('\n');
    list(ls, 1, 128);
    let budget = 30_000_000, head = 'ROOT';
    const seen = new Set(), models = new Set(), records = [], partitions = new Map();
    const charge = n => { budget -= n; need(budget >= 0, 'Exact replay budget exceeded'); };
    for (const line of ls) {
        const r = JSON.parse(line);
        keys(r, 'id,version,body');
        need(line === canon(r) && ['compute-exact-v5', 'compute-exact-v6'].includes(r.version));
        const id = hash(new TextEncoder().encode(canon({ version: r.version, body: r.body })));
        need(r.id === id && !seen.has(id));
        seen.add(id);
        const b = r.body, model = b.kind === 'field' ? b.model : { coefficients: b.coefficients };
        const modelId = hash(new TextEncoder().encode(canon({ kind: b.kind, model })));
        if (b.kind === 'field')
            field(b, charge, r.version === 'compute-exact-v6', partitions, modelId);
        else if (b.kind === 'polynomial_interval' && r.version === 'compute-exact-v5')
            interval(b, charge);
        else if (b.kind === 'adaptive_interval' && r.version === 'compute-exact-v6')
            interval(b, charge, true);
        else
            need(false, 'Unknown exact receipt');
        if (!models.has(modelId)) {
            models.add(modelId);
            records.push({ id: modelId, type: 'model', props: { kind: b.kind, ...(b.kind === 'field' ? { variables: model.variables.length, factors: model.factors.length } : { degree: model.coefficients.length - 1 }) }, links: [] });
        }
        const small = value => value.length <= 64 ? value : { digits: value.length, sha256: hash(new TextEncoder().encode(value)) };
        const result = b.kind === 'field' ? { evidence: b.evidence, event: b.event, normalizer: small(b.normalizer), event_weight: small(b.event_weight), probability: b.probability?.map(small) ?? null } : { domain: b.domain, ...(b.kind === 'adaptive_interval' ? { parts: b.leaves.length } : { parts: b.parts }), bounds: b.bounds.map(x => x.map(small)) };
        records.push({ id, type: 'certificate', props: { kind: b.kind, problem: modelId, verification: 'independent_exact_replay', ...result }, links: [{ to: modelId, role: 'uses_model' }, ...(head === 'ROOT' ? [] : [{ to: head, role: 'previous' }])] });
        head = id;
    }
    return { format: 'exact-v5-journal', head, records, counts: { entries: records.length }, replayFiles: {} };
}
