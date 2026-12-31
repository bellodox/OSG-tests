// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
// Independent exact verification of serialized computation (OSG Compute MVP formats). No journal code is ever
// executed and no recorded confidence is trusted: every result is recomputed with BigInt arithmetic.
import { sha256 } from '@noble/hashes/sha2.js';
import { bytesToHex } from '@noble/hashes/utils.js';
import { OsgError } from '../../contracts/src/index.js';
import { verifyExactV5 } from './compute-exact-v5.js';
import { createPortableVerifier } from './compute-portable.js';
export const computeMessages = {
    format: 'Compute input is not a recognised journal or trace',
    record: 'Compute record verification failed',
    operators: 'Compute operator cache does not match recomputation',
    extension: 'Compute run is not an append-only extension of the stored run',
    missing: 'Compute run not found',
    asset: 'Compute asset is missing or altered',
    graph: 'Compute graph elements differ from the stored files',
    name: 'Invalid compute run name',
    file: 'Compute file is unreadable, too large or not ASCII',
    output: 'Export directory already exists',
    problem: 'Compute problem file is invalid',
    outputFile: 'Output file exists or cannot be written'
};
const AGENT_VERSION = 'agent-compute-v1';
const SCALE = 100n;
/** The MVP canonical form (matches its Python writer for these records): unlike OSG canon it keeps null members. */
export const mvpCanon = (v) => v === null || typeof v !== 'object' ? JSON.stringify(v)
    : Array.isArray(v) ? `[${v.map(mvpCanon).join(',')}]`
        : `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${mvpCanon(v[k])}`).join(',')}}`;
export const textSha = (text) => bytesToHex(sha256(new TextEncoder().encode(text)));
const digest = (v) => textSha(mvpCanon(v));
const fail = (message = computeMessages.record, detail = '') => { throw new OsgError('VERIFY_FAILED', message, { detail }); };
function check(condition, detail = '') { if (!condition)
    fail(computeMessages.record, detail); }
const same = (a, b) => check(mvpCanon(a) === mvpCanon(b), 'mismatch');
const isInt = (v) => Number.isInteger(v);
/** Short values stay readable in the graph; large exact numbers are referenced by digest (the bytes are in the asset). */
const exact = (value) => {
    const text = String(value);
    return text.length <= 64 ? text : { digits: text.length, sha256: textSha(text) };
};
function lines(text) {
    try {
        const body = text.trim();
        check(body, 'empty');
        return body.split('\n').map((line) => JSON.parse(line));
    }
    catch (error) {
        if (error instanceof OsgError)
            throw error;
        return fail(computeMessages.format);
    }
}
function validateGraph(t) {
    check(isInt(t.n) && t.n > 0 && t.n <= 10000, 'graph size');
    let prev = [-1, -1];
    for (const [a, b] of t.edges) {
        check(isInt(a) && isInt(b) && a >= 0 && a < b && b < t.n, 'edge');
        check(a > prev[0] || (a === prev[0] && b > prev[1]), 'edge order');
        prev = [a, b];
    }
    return t;
}
function topologyOf(p) {
    check(p.weights.every((w) => Number.isSafeInteger(w) && w > 0), 'weights');
    return validateGraph({ n: p.weights.length, edges: p.edges });
}
function checkPlan(t, plan) {
    check(plan.topology === digest(t) && plan.version === AGENT_VERSION, 'plan context');
    const adjacent = Array.from({ length: t.n }, () => new Set());
    for (const [x, y] of t.edges) {
        adjacent[x].add(y);
        adjacent[y].add(x);
    }
    const live = new Set(adjacent.keys());
    let width = 0, cells = 0;
    for (const [v, ns] of plan.steps) {
        check(live.delete(v), 'elimination order');
        same(ns, [...adjacent[v]].sort((a, b) => a - b));
        width = Math.max(width, ns.length);
        cells += 2 ** (ns.length + 1);
        check(width <= 12 && cells <= 2e6, 'budget');
        for (const x of ns)
            adjacent[x].delete(v);
        adjacent[v].clear();
        for (const x of ns)
            for (const y of ns)
                if (x !== y)
                    adjacent[x].add(y);
    }
    check(!live.size && width === plan.width && cells === plan.cells, 'plan totals');
}
const strings = (table) => table.map((x) => x === null ? null : String(x));
/** Exact bucket elimination. With a cache, every cached operator reached is compared with its recomputation. */
function resolve(p, plan, algebra, condition, cache) {
    const t = topologyOf(p);
    checkPlan(t, plan);
    check(algebra === 'max' || algebra === 'sum', 'algebra');
    const isSum = algebra === 'sum';
    const order = plan.steps.map((s) => s[0]);
    const position = new Map(order.map((v, i) => [v, i]));
    const buckets = order.map(() => []);
    const scalars = [];
    const put = (scope, table) => {
        if (scope.length)
            buckets[Math.min(...scope.map((v) => position.get(v)))].push({ scope, table, hash: cache ? digest(strings(table)) : '' });
        else
            scalars.push(table[0]);
    };
    for (let i = 0; i < t.n; i++) {
        const unary = isSum ? (p.sum_unary ? p.sum_unary[i].map(BigInt) : [SCALE, BigInt(p.activity[i])]) : [0n, BigInt(p.weights[i])];
        if (isSum && condition === i)
            unary[0] = 0n;
        put([i], unary);
    }
    for (const [a, b] of t.edges)
        put([a, b], isSum ? [1n, 1n, 1n, 0n] : [0n, 0n, 0n, null]);
    for (let i = 0; i < order.length; i++) {
        const [v, ns] = plan.steps[i];
        const index = new Map([v, ...ns].map((x, j) => [x, j]));
        const factors = buckets[i].map((f) => ({ indices: f.scope.map((x) => index.get(x)), table: f.table, hash: f.hash }));
        const out = [];
        const choice = [];
        for (let k = 0; k < 2 ** ns.length; k++) {
            const values = [];
            for (let bit = 0; bit < 2; bit++) {
                let z = isSum ? 1n : 0n;
                const bits = 2 * k + bit;
                for (const f of factors) {
                    let ix = 0;
                    for (let j = 0; j < f.indices.length; j++)
                        ix |= ((bits >> f.indices[j]) & 1) << j;
                    const x = f.table[ix];
                    if (x === null) {
                        z = null;
                        break;
                    }
                    z = isSum ? z * x : z + x;
                    if (isSum && z === 0n)
                        break;
                }
                values.push(z);
            }
            const [a, b] = values;
            if (isSum)
                out.push(a + b);
            else {
                // Ties and the infeasible case choose 0, as the Python executor does.
                const pick = b !== null && (a === null || b > a) ? 1 : 0;
                out.push(pick ? b : a);
                choice.push(pick);
            }
        }
        if (cache) {
            // Same operator identity as the Python executor: local scopes plus exact input table digests.
            const spec = { version: AGENT_VERSION, algebra, arity: ns.length + 1,
                factors: factors.map((f) => [f.indices, f.hash]).sort((x, y) => {
                    for (let j = 0; j < Math.min(x[0].length, y[0].length); j++)
                        if (x[0][j] !== y[0][j])
                            return x[0][j] - y[0][j];
                    return x[0].length - y[0].length || (x[1] < y[1] ? -1 : x[1] > y[1] ? 1 : 0);
                }) };
            const key = digest(spec);
            const entry = cache.entries.get(key);
            if (entry) {
                if (mvpCanon(entry.values) !== mvpCanon(strings(out)) || mvpCanon(entry.choice) !== mvpCanon(choice))
                    fail(computeMessages.operators);
                cache.used.add(key);
            }
        }
        put(ns, out);
    }
    return scalars.reduce((a, b) => isSum ? a * b : a + b, isSum ? 1n : 0n);
}
function checkWitness(p, selected, value) {
    const set = new Set(selected);
    check(set.size === selected.length && [...set].every((v) => isInt(v) && v >= 0 && v < p.weights.length), 'witness');
    check(p.edges.every(([a, b]) => !(set.has(a) && set.has(b))), 'witness conflict');
    check([...set].reduce((sum, i) => sum + BigInt(p.weights[i]), 0n) === BigInt(value), 'witness value');
}
function checkGroups(t, groups) {
    const who = new Map(), between = new Map(), inner = groups.map(() => 0);
    groups.forEach((g, i) => {
        check((g.kind === 'clique' || g.kind === 'independent') && g.vertices.length, 'group');
        for (const v of g.vertices) {
            check(isInt(v) && v >= 0 && v < t.n && !who.has(v), 'group vertex');
            who.set(v, i);
        }
    });
    check(who.size === t.n, 'partition');
    for (const [a, b] of t.edges) {
        let x = who.get(a), y = who.get(b);
        if (x === y)
            inner[x]++;
        else {
            if (x > y)
                [x, y] = [y, x];
            const key = `${x},${y}`;
            between.set(key, (between.get(key) ?? 0) + 1);
        }
    }
    groups.forEach((g, i) => check(inner[i] === (g.kind === 'clique' ? g.vertices.length * (g.vertices.length - 1) / 2 : 0), 'group interior'));
    const edges = [];
    for (const [key, count] of between) {
        const [a, b] = key.split(',').map(Number);
        check(count === groups[a].vertices.length * groups[b].vertices.length, 'group adjacency');
        edges.push([a, b]);
    }
    edges.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    return { n: groups.length, edges };
}
function quotient(p, groups, q, condition = null) {
    const weights = [], sum_unary = [];
    for (const g of groups) {
        const vs = g.vertices, independent = g.kind === 'independent', n = vs.length;
        weights.push(independent ? vs.reduce((s, v) => s + p.weights[v], 0) : Math.max(...vs.map((v) => p.weights[v])));
        let absent = SCALE ** BigInt(n);
        let active = independent ? vs.reduce((s, v) => s * (SCALE + BigInt(p.activity[v])), 1n) - absent
            : vs.reduce((s, v) => s + BigInt(p.activity[v]), 0n) * SCALE ** BigInt(n - 1);
        if (condition !== null && vs.includes(condition)) {
            absent = 0n;
            active = BigInt(p.activity[condition]) * (independent ? vs.filter((v) => v !== condition).reduce((s, v) => s * (SCALE + BigInt(p.activity[v])), 1n) : SCALE ** BigInt(n - 1));
        }
        sum_unary.push([String(absent), String(active)]);
    }
    return { weights, edges: q.edges, sum_unary };
}
function parseOperators(text) {
    const entries = new Map();
    for (const record of lines(text)) {
        const body = record.body;
        if (!body || digest(body) !== record.id || entries.has(body.key))
            fail(computeMessages.operators);
        entries.set(body.key, { values: body.values, choice: body.choice });
    }
    return { entries, used: new Set() };
}
export function verifyAgentJournal(journal, operators) {
    const cache = operators === undefined ? null : parseOperators(operators);
    const ids = new Map(), keys = new Set(), plans = new Map(), inputs = new Map(), executed = new Map();
    const records = [];
    const policies = [];
    const counts = { entries: 0, plans: 0, exact_results: 0, reductions: 0, operators: cache?.entries.size ?? 0 };
    let head = 'ROOT';
    for (const r of lines(journal)) {
        const b = r.body, d = b?.data;
        check(b && b.version === AGENT_VERSION && b.parent === head && digest(b) === r.id && !ids.has(r.id), 'lineage');
        const stageKey = `${b.stage}:${b.key}`;
        check(!keys.has(stageKey) && b.depends_on.every((x) => ids.has(x)), 'dependencies');
        keys.add(stageKey);
        const deps = b.depends_on.map((x) => ids.get(x).body);
        const props = { stage: b.stage, key: b.key };
        switch (b.stage) {
            case 'policy':
                check(digest(d) === b.key, 'policy');
                policies.push(d);
                break;
            case 'input':
                topologyOf(d);
                check(digest(d) === b.key, 'input');
                inputs.set(b.key, d);
                props.variables = d.weights.length;
                break;
            case 'capability':
                check(digest(d) === b.key && d.id === 'twin-collapse-v1' && d.implementation === 'checked-module-collapse-v1', 'capability');
                props.capability = d.id;
                break;
            case 'discovery':
                check(deps[0].stage === 'policy', 'discovery order');
                validateGraph(d.graph);
                check(digest(d.graph) === d.topology && (d.rejected || d.order.length === d.graph.n), 'discovery');
                if (d.recipe)
                    props.recipe = d.recipe;
                if (d.rejected)
                    props.rejected = true;
                break;
            case 'compiler':
                check(deps[0].stage === 'discovery' && deps[0].key === b.key, 'compiler order');
                checkPlan(deps[0].data.graph, d);
                same(d.steps.map((x) => x[0]), deps[0].data.order);
                plans.set(digest(d), d);
                counts.plans++;
                props.plan = digest(d);
                props.width = d.width;
                props.cells = d.cells;
                break;
            case 'verifier':
                check(deps[0].stage === 'compiler' && deps[0].key === b.key && digest(deps[0].data) === d.plan && d.width === deps[0].data.width && d.cells === deps[0].data.cells, 'certificate');
                props.plan = d.plan;
                break;
            case 'executor': {
                check(deps[0].stage === 'verifier' && deps[1].stage === 'input' && deps[0].data.plan === d.plan && deps[1].key === d.input, 'executor order');
                const p = inputs.get(d.input), plan = plans.get(d.plan);
                check(p && plan, 'executor inputs');
                const value = resolve(p, plan, d.algebra, d.condition, cache);
                check(String(value) === d.result, 'result');
                if (d.algebra === 'max')
                    checkWitness(p, d.selected, d.result);
                executed.set(`${d.input}:${d.algebra}:${d.condition}`, d);
                counts.exact_results++;
                Object.assign(props, { algebra: d.algebra, input: d.input, plan: d.plan, result: exact(d.result) });
                if (d.condition !== null)
                    props.condition = d.condition;
                break;
            }
            case 'reduction_discovery':
                check(deps[0].stage === 'capability' && deps[0].key === d.capability, 'reduction order');
                validateGraph(d.graph);
                if (d.external_proposal) {
                    check(d.external_proposal.version === AGENT_VERSION && d.external_proposal.topology === digest(d.graph), 'proposal');
                    same(d.external_proposal.groups, d.groups);
                    // A claimed author, never an authenticated identity.
                    props.claimed_agent_id = String(d.external_proposal.agent_id);
                }
                break;
            case 'reduction_verifier': {
                check(deps[0].stage === 'reduction_discovery', 'reduction certificate order');
                const x = deps[0].data;
                check(digest(x.graph) === d.graph && digest(x.groups) === d.groups && x.capability === d.capability, 'reduction certificate');
                same(checkGroups(x.graph, x.groups), d.quotient);
                props.quotient_variables = d.quotient.n;
                break;
            }
            case 'reduction_result': {
                check(deps[0].stage === 'reduction_verifier' && deps[1].stage === 'input' && b.depends_on[0] === d.reduction && deps[1].key === d.original_input, 'reduction result order');
                const certificate = deps[0].data, discovery = ids.get(deps[0].depends_on[0]).body.data, raw = inputs.get(d.original_input);
                check(digest(topologyOf(raw)) === certificate.graph, 'reduction graph');
                const p = quotient(raw, discovery.groups, certificate.quotient), conditioned = quotient(raw, discovery.groups, certificate.quotient, d.condition);
                check(digest(p) === d.reduced_input, 'reduced input');
                same(inputs.get(digest(p)), p);
                same(inputs.get(digest(conditioned)), conditioned);
                check(executed.get(`${digest(p)}:max:null`)?.result === String(d.objective), 'objective');
                check(executed.get(`${digest(p)}:sum:null`)?.result === d.normalizer, 'normalizer');
                check(executed.get(`${digest(conditioned)}:sum:null`)?.result === d.conditional_normalizer, 'conditional normalizer');
                checkWitness(raw, d.witness, d.objective);
                counts.reductions++;
                Object.assign(props, { objective: exact(d.objective), normalizer: exact(d.normalizer), condition: d.condition });
                break;
            }
            default: fail(computeMessages.record, 'unknown stage');
        }
        const links = [...new Set([...b.depends_on, ...(b.parent === 'ROOT' ? [] : [b.parent])])]
            .map((to) => ({ to, role: b.depends_on.includes(to) ? 'depends_on' : 'previous' }));
        records.push({ id: r.id, type: 'checkpoint', props, links });
        ids.set(r.id, r);
        head = r.id;
        counts.entries++;
    }
    // Fail closed: a cached operator that no recorded execution reproduces would be trusted on replay.
    if (cache && cache.used.size !== cache.entries.size)
        fail(computeMessages.operators, 'unreproduced entries');
    const replayFiles = {};
    if (policies.length === 1)
        replayFiles['policy.json'] = `${mvpCanon(policies[0])}\n`;
    if (inputs.size === 1)
        replayFiles['input.json'] = `${mvpCanon([...inputs.values()][0])}\n`;
    return { format: 'agent-journal', head, records, counts, replayFiles };
}
// ---------------------------------------------------------------- chain trace (first MVP)
function* bitsOf(mask) { for (let i = 0; mask; i++, mask >>>= 1)
    if (mask & 1)
        yield i; }
const popcount = (mask) => [...bitsOf(mask)].length;
function adjacency(m) {
    const k = m.weights.length;
    check(k >= 1 && k <= 22 && m.weights.every((w) => Number.isSafeInteger(w) && w > 0), 'module');
    const adj = Array(k).fill(0), all = (1 << k) - 1;
    check(Number.isSafeInteger(m.left) && Number.isSafeInteger(m.right) && m.left >= 0 && m.right >= 0 && !(m.left & ~all) && !(m.right & ~all), 'boundary');
    for (const [i, j] of m.edges) {
        check(isInt(i) && isInt(j) && i >= 0 && i < j && j < k, 'module edge');
        adj[i] |= 1 << j;
        adj[j] |= 1 << i;
    }
    return { adj, all };
}
function checkLeaf(r) {
    const s = r.spec, m = s.module, { adj, all } = adjacency(m), w = m.weights;
    const allowed = (a, b) => all & ~(a ? m.left : 0) & ~(b ? m.right : 0);
    if (s.version === 'mwis-chain-v1') {
        const memo = new Map([[0, 0]]);
        const best = (mask) => {
            const hit = memo.get(mask);
            if (hit !== undefined)
                return hit;
            const i = 31 - Math.clz32(mask & -mask), rest = mask & ~(1 << i);
            const value = Math.max(best(rest), w[i] + best(rest & ~adj[i]));
            memo.set(mask, value);
            return value;
        };
        for (let a = 0; a < 2; a++)
            for (let b = 0; b < 2; b++) {
                const [v, chosen] = r.value[a][b], free = allowed(a, b);
                check(Number.isSafeInteger(chosen) && chosen >= 0 && !(chosen & ~free) && [...bitsOf(chosen)].every((i) => !(adj[i] & chosen)), 'leaf witness');
                check(v === [...bitsOf(chosen)].reduce((sum, i) => sum + w[i], b * s.right_weight) && v === best(free) + b * s.right_weight, 'leaf value');
            }
    }
    else {
        check(s.version === 'joint-field-v1', 'leaf version');
        const scale = 100n, activity = s.activity.map(BigInt), right = BigInt(s.right_activity), memo = new Map([[0, 1n]]);
        check(activity.length === w.length && activity.every((x) => x > 0n) && right > 0n && isInt(s.condition) && s.condition >= -1 && s.condition < w.length, 'field leaf');
        const total = (mask) => {
            const hit = memo.get(mask);
            if (hit !== undefined)
                return hit;
            const i = 31 - Math.clz32(mask & -mask), rest = mask & ~(1 << i), forced = rest & adj[i];
            const value = scale * total(rest) + activity[i] * scale ** BigInt(popcount(forced)) * total(rest & ~forced);
            memo.set(mask, value);
            return value;
        };
        for (let a = 0; a < 2; a++)
            for (let b = 0; b < 2; b++) {
                let free = allowed(a, b), factor = scale ** BigInt(popcount(all & ~free)) * (b ? right : scale), value = 0n;
                if (s.condition < 0)
                    value = factor * total(free);
                else if (free & (1 << s.condition)) {
                    const i = s.condition, forced = free & adj[i];
                    factor *= activity[i] * scale ** BigInt(popcount(forced));
                    free &= ~((1 << i) | forced);
                    value = factor * total(free);
                }
                check(r.value[a][b] === String(value), 'field value');
            }
    }
}
function checkJoin(r, known) {
    const s = r.spec, left = known.get(s.left), right = known.get(s.right);
    check(left && right && left.spec.version === s.version && right.spec.version === s.version, 'join dependency');
    for (let a = 0; a < 2; a++)
        for (let b = 0; b < 2; b++) {
            if (s.version === 'mwis-chain-v1') {
                const [v, c] = r.value[a][b];
                check((c === 0 || c === 1) && v === left.value[a][c][0] + right.value[c][b][0] &&
                    v === Math.max(...[0, 1].map((d) => left.value[a][d][0] + right.value[d][b][0])), 'join value');
            }
            else {
                const v = [0, 1].reduce((sum, c) => sum + BigInt(left.value[a][c]) * BigInt(right.value[c][b]), 0n);
                check(r.value[a][b] === String(v), 'field join');
            }
        }
}
function checkQuery(q, known) {
    const root = known.get(q.root);
    check(root, 'query root');
    const leaves = [];
    const flatten = (r) => { if (r.spec.op === 'leaf')
        leaves.push(r);
    else {
        flatten(known.get(r.spec.left));
        flatten(known.get(r.spec.right));
    } };
    flatten(root);
    check(leaves.length === q.module_count, 'module count');
    if (root.spec.version === 'mwis-chain-v1') {
        const boundary = q.boundary_choices, picks = q.local_masks;
        check(boundary.length === leaves.length + 1 && boundary.every((x) => x === 0 || x === 1) && picks.length === leaves.length, 'query shape');
        let score = boundary[0] * q.left_weight;
        for (let i = 0; i < leaves.length; i++) {
            const s = leaves[i].spec, m = s.module, { adj, all } = adjacency(m), chosen = picks[i];
            const free = all & ~(boundary[i] ? m.left : 0) & ~(boundary[i + 1] ? m.right : 0);
            check(Number.isSafeInteger(chosen) && chosen >= 0 && !(chosen & ~free) && [...bitsOf(chosen)].every((j) => !(adj[j] & chosen)), 'query witness');
            score += [...bitsOf(chosen)].reduce((sum, j) => sum + m.weights[j], 0) + boundary[i + 1] * s.right_weight;
        }
        const optimum = Math.max(...[0, 1].flatMap((a) => [0, 1].map((b) => root.value[a][b][0] + a * q.left_weight)));
        check(score === q.objective && optimum === q.objective, 'objective');
        check(digest({ modules: leaves.map((r) => r.spec.module), boundary: [q.left_weight, ...leaves.map((r) => r.spec.right_weight)] }) === q.input_hash, 'query input');
    }
    else {
        let z = 0n;
        for (let a = 0; a < 2; a++)
            for (let b = 0; b < 2; b++)
                z += BigInt(root.value[a][b]) * (a ? BigInt(q.left_activity) : 100n);
        check(String(z) === q.normalizer, 'normalizer');
        const conditions = leaves.flatMap((r, i) => r.spec.condition < 0 ? [] : [[i, r.spec.condition]]);
        same(conditions, q.condition.length ? [q.condition] : []);
    }
}
export function verifyChainTrace(trace) {
    const known = new Map();
    const records = [];
    const counts = { entries: 0, leaves: 0, joins: 0 };
    let parent = 'ROOT';
    let model = null;
    for (const batch of lines(trace)) {
        const body = batch.body;
        check(body && body.parent === parent && digest(body) === batch.commit, 'lineage');
        if (body.model) {
            check(digest(body.model.data) === body.model.id, 'model');
            model = body.model.id;
            if (!records.some((record) => record.id === model))
                records.push({ id: model, type: 'model', props: {}, links: [] });
        }
        for (const r of body.artifacts) {
            check(digest(r.spec) === r.id && digest({ id: r.id, value: r.value }) === r.value_hash && !known.has(r.id), 'artifact');
            const links = [];
            if (r.spec.op === 'leaf') {
                checkLeaf(r);
                counts.leaves++;
            }
            else {
                check(r.spec.op === 'join', 'operation');
                checkJoin(r, known);
                counts.joins++;
                // Identical halves yield one link per role.
                links.push({ to: r.spec.left, role: 'left' }, { to: r.spec.right, role: 'right' });
            }
            known.set(r.id, r);
            records.push({ id: r.id, type: r.spec.op, props: { version: r.spec.version, value_hash: r.value_hash }, links });
        }
        checkQuery(body.query, known);
        const q = body.query;
        records.push({ id: batch.commit, type: 'query', props: { ...(q.label ? { label: String(q.label) } : {}),
                ...(q.objective !== undefined ? { objective: exact(q.objective) } : { normalizer: exact(q.normalizer) }) },
            links: [{ to: q.root, role: 'resolves' }, ...(model ? [{ to: model, role: 'uses_model' }] : []), ...(parent === 'ROOT' ? [] : [{ to: parent, role: 'previous' }])] });
        parent = batch.commit;
        counts.entries++;
    }
    check(model, 'missing model');
    return { format: 'chain-trace', head: parent, records, counts, replayFiles: {} };
}
// ---------------------------------------------------------------- optimality certificate
export const CERTIFICATE_VERSION = 'mwis-cert-v1';
/**
 * Proves in O(vertices + edges) that `selected` is a maximum-weight independent set, on any graph.
 * Weak duality: if on every vertex the incident flow is at most its weight, then every vertex cover weighs at least
 * the total flow, so every independent set weighs at most total weight minus total flow. An independent set that
 * reaches this bound is optimal. Neither the solver nor a bipartiteness claim is trusted.
 * With `problemOnly`, only the weights and edges are validated.
 */
export function checkCertificate(c, problemOnly = false) {
    check(c && c.version === CERTIFICATE_VERSION && mvpCanon(Object.keys(c).sort()) === mvpCanon(['edges', 'flow', 'selected', 'value', 'version', 'weights']), 'certificate shape');
    check(Array.isArray(c.weights) && Array.isArray(c.edges) && c.edges.every((e) => Array.isArray(e) && e.length === 2), 'certificate problem');
    topologyOf(c);
    const n = c.weights.length;
    const total = c.weights.reduce((sum, w) => sum + w, 0);
    check(total <= Number.MAX_SAFE_INTEGER, 'total weight');
    if (problemOnly)
        return;
    check(Array.isArray(c.selected) && Array.isArray(c.flow) && c.flow.length === c.edges.length, 'certificate lengths');
    const chosen = new Uint8Array(n);
    let value = 0, previous = -1;
    for (const v of c.selected) {
        check(isInt(v) && v > previous && v < n, 'selection');
        previous = v;
        chosen[v] = 1;
        value += c.weights[v];
    }
    const load = Array(n).fill(0);
    let flow = 0;
    for (let i = 0; i < c.edges.length; i++) {
        const [a, b] = c.edges[i], f = c.flow[i];
        check(!(chosen[a] && chosen[b]), 'conflicting selection');
        check(Number.isSafeInteger(f) && f >= 0, 'flow');
        load[a] += f;
        load[b] += f;
        check(load[a] <= c.weights[a] && load[b] <= c.weights[b], 'flow exceeds weight');
        flow += f;
    }
    check(c.value === value && value === total - flow, 'optimality bound');
}
/** One self-contained certificate per line; checked without re-running any solver. */
export function verifyCertificates(text) {
    const records = [];
    const seen = new Set();
    let head = 'ROOT';
    for (const line of text.trim().split('\n')) {
        const c = lines(line)[0];
        checkCertificate(c);
        const id = digest(c);
        check(!seen.has(id), 'duplicate certificate');
        seen.add(id);
        records.push({ id, type: 'certificate', props: { problem: digest({ weights: c.weights, edges: c.edges }), variables: c.weights.length,
                edges: c.edges.length, selected: c.selected.length, value: String(c.value) }, links: head === 'ROOT' ? [] : [{ to: head, role: 'previous' }] });
        head = id;
    }
    return { format: 'mwis-certificate', head, records, counts: { entries: records.length }, replayFiles: {} };
}
export function verifyCompute(journal, operators) {
    const first = lines(journal)[0];
    if (['compute-exact-v5', 'compute-exact-v6', 'osg-exact-compact-v1'].includes(first?.version)) {
        if (operators !== undefined)
            fail(computeMessages.format);
        try {
            return verifyExactV5(journal, (bytes) => bytesToHex(sha256(bytes)));
        }
        catch {
            return fail();
        }
    }
    if (first?.version === 'compute-capability-v2' || (first?.version === 1 && Array.isArray(first?.capabilities) && Array.isArray(first?.claims))) {
        if (operators !== undefined)
            fail(computeMessages.format);
        try {
            const verifier = createPortableVerifier((bytes) => bytesToHex(sha256(bytes)));
            return (first.version === 1 ? verifier.verifyProofJournal(journal) : verifier.verifyPortableJournal(journal));
        }
        catch (error) {
            if (error instanceof OsgError)
                throw error;
            return fail();
        }
    }
    const chain = typeof first?.commit === 'string', certificate = first?.version === CERTIFICATE_VERSION;
    if ((!chain && !certificate && typeof first?.id !== 'string') || ((chain || certificate) && operators !== undefined))
        fail(computeMessages.format);
    // Malformed structures surface as TypeError/RangeError; report them as verification failures, never as internal errors.
    try {
        return certificate ? verifyCertificates(journal) : chain ? verifyChainTrace(journal) : verifyAgentJournal(journal, operators);
    }
    catch (error) {
        if (error instanceof OsgError)
            throw error;
        return fail();
    }
}
