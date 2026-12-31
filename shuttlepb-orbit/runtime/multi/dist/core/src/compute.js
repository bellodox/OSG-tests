// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
// Persistent compute runs. The graph holds small, queryable records and the SHA-256 of each original file; the
// exact file bytes live in immutable content-addressed assets so the MVP processes can resume from an export.
import { OsgError } from '../../contracts/src/index.js';
import { commit, snapshot, verify } from './graph.js';
import { contentHash, hash } from './hash.js';
import { sha256 } from '@noble/hashes/sha2.js';
import { bytesToHex } from '@noble/hashes/utils.js';
import { createPortableVerifier } from './compute-portable.js';
import { computeMessages, textSha, verifyCompute } from './compute-verify.js';
export * from './compute-verify.js';
export * from './compute-bipartite.js';
const runName = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const actor = 'agent:compute';
const verifierName = 'osg-compute-verifier-v1';
const element = (element_id, kind, props, src = null, dst = null, predicate = null) => ({ element_id, kind, op: 'assert', status: 'observed', src, dst, predicate, extent: null, props, source_hash: null, valid_from: null, valid_to: null, observed_at: null });
const runId = (name) => `compute:run:${name}`;
const owns = (name, id) => id === runId(name) || id.startsWith(`compute:record:${name}:`) || id.startsWith(`compute:link:${name}:`);
const fileRef = (text) => ({ sha256: textSha(text), bytes: text.length });
function project(name, verified, journal, operators, journalManifest) {
    const recordId = (id) => `compute:record:${name}:${id}`;
    const link = (src, dst, role) => element(`compute:link:${name}:${hash({ src, dst, role })}`, 'compute_link', { role }, src, dst, role);
    const out = [element(runId(name), 'compute_run', { name, tags: ['compute', verified.format], format: verified.format, head: verified.head,
            counts: verified.counts, journal: fileRef(journal), ...(journalManifest ? { journalManifest } : {}), ...(operators === undefined ? {} : { operators: fileRef(operators) }), verifier: ['capability-journal', 'proof-journal'].includes(verified.format) ? 'osg-compute-portable-v2' : verified.format === 'exact-v5-journal' ? 'osg-compute-exact-v5' : verifierName })];
    for (const record of verified.records) {
        out.push(element(recordId(record.id), `compute_${record.type}`, { run: name, trace_id: record.id, ...record.props }));
        for (const { to, role } of record.links)
            out.push(link(recordId(record.id), recordId(to), role));
    }
    out.push(link(runId(name), recordId(verified.head), 'head'));
    return [...new Map(out.map((item) => [item.element_id, item])).values()];
}
async function current(store) {
    const rows = await store.rows();
    const head = rows.find(row => row.row_type === 'head' && row.branch === 'main')?.head;
    if (head == null)
        throw new OsgError('NOT_INITIALIZED', 'Graph is not initialized');
    return { head, state: snapshot(rows, head).state };
}
const runProps = (row) => JSON.parse(row.props);
function find(state, name) {
    if (!runName.test(name))
        throw new OsgError('INVALID_SCHEMA', computeMessages.name);
    const row = state.get(runId(name));
    if (!row)
        throw new OsgError('COMMIT_NOT_FOUND', computeMessages.missing);
    return runProps(row);
}
async function load(assets, ref) {
    const text = await assets.get(ref.sha256);
    if (textSha(text) !== ref.sha256 || text.length !== ref.bytes)
        throw new OsgError('VERIFY_FAILED', computeMessages.asset);
    return text;
}
const validRef = (ref) => !!ref && typeof ref === 'object' &&
    Object.keys(ref).sort().join(',') === 'bytes,sha256' &&
    typeof ref.sha256 === 'string' && /^[0-9a-f]{64}$/.test(ref.sha256) &&
    Number.isSafeInteger(ref.bytes) && ref.bytes > 0 && ref.bytes <= 64 * 1024 * 1024;
async function loadJournal(assets, run) {
    if (!run.journalManifest)
        return load(assets, run.journal);
    const chunks = [];
    let ref = run.journal, manifest = run.journalManifest;
    const seen = new Set();
    let total = 0;
    while (manifest) {
        if (!validRef(ref) || !validRef(manifest) || manifest.bytes > 1024 || seen.has(manifest.sha256) || seen.size >= 512)
            throw new OsgError('VERIFY_FAILED', computeMessages.asset);
        seen.add(manifest.sha256);
        let m;
        try {
            m = JSON.parse(await load(assets, manifest));
        }
        catch {
            throw new OsgError('VERIFY_FAILED', computeMessages.asset);
        }
        if (!m || Object.keys(m).sort().join(',') !== 'prefix,previousManifest,suffix,version' || m.version !== 1 ||
            !validRef(m.suffix) || (m.prefix !== null && !validRef(m.prefix)) ||
            (m.previousManifest !== null && (!validRef(m.previousManifest) || m.prefix === null)) ||
            (m.prefix?.bytes ?? 0) + m.suffix.bytes !== ref.bytes)
            throw new OsgError('VERIFY_FAILED', computeMessages.asset);
        total += m.suffix.bytes;
        if (total > run.journal.bytes)
            throw new OsgError('VERIFY_FAILED', computeMessages.asset);
        chunks.push({ text: await load(assets, m.suffix), target: ref });
        if (!m.prefix) {
            ref = { sha256: textSha(''), bytes: 0 };
            manifest = null;
        }
        else {
            ref = m.prefix;
            manifest = m.previousManifest;
        }
    }
    const prefix = ref.bytes ? await load(assets, ref) : '';
    const digest = sha256.create().update(new TextEncoder().encode(prefix));
    let length = prefix.length;
    const parts = [prefix];
    // Each manifest binds the exact previous byte prefix. Hash the final stream;
    // individual suffix hashes are independently checked by load().
    for (const chunk of chunks.reverse()) {
        parts.push(chunk.text);
        length += chunk.text.length;
        digest.update(new TextEncoder().encode(chunk.text));
        if (length !== chunk.target.bytes || bytesToHex(digest.clone().digest()) !== chunk.target.sha256)
            throw new OsgError('VERIFY_FAILED', computeMessages.asset);
    }
    const text = parts.join('');
    if (text.length !== run.journal.bytes || textSha(text) !== run.journal.sha256)
        throw new OsgError('VERIFY_FAILED', computeMessages.asset);
    return text;
}
async function storeExtension(assets, prior, suffix) {
    if (!suffix)
        return prior?.journalManifest;
    await assets.put(suffix);
    const text = JSON.stringify({ version: 1, prefix: prior?.journal ?? null, previousManifest: prior?.journalManifest ?? null, suffix: fileRef(suffix) });
    await assets.put(text);
    return fileRef(text);
}
function checkProjection(state, run, verified, journal, operators) {
    const expected = project(run.name, verified, journal, operators, run.journalManifest);
    const stored = [...state.values()].filter(row => owns(run.name, row.element_id));
    if (stored.length !== expected.length || expected.some(item => state.get(item.element_id)?.content_hash !== contentHash(item)))
        throw new OsgError('VERIFY_FAILED', computeMessages.graph);
    return expected.length;
}
async function commitProjection(store, name, head, state, verified, journal, operators, manifest) {
    const proposals = project(name, verified, journal, operators, manifest);
    const wanted = new Set(proposals.map(item => item.element_id));
    for (const row of state.values())
        if (owns(name, row.element_id) && !wanted.has(row.element_id))
            proposals.push({ ...element(row.element_id, row.kind, JSON.parse(row.props), row.src, row.dst, row.predicate), op: 'retract' });
    const result = await commit(store, proposals, actor, 'main', head);
    return { name, format: verified.format, commitId: result.commitId, noop: result.noop, changes: result.count, counts: verified.counts };
}
/** Verify and store a run in one commit. Importing again is a no-op, or an update if the files only grew. */
export async function importRun(store, assets, name, journal, operators, expectedHead, expectedFormat) {
    if (!runName.test(name))
        throw new OsgError('INVALID_SCHEMA', computeMessages.name);
    if ([journal, operators ?? ''].some((text) => /[^\x00-\x7f]/.test(text)))
        throw new OsgError('INVALID_SCHEMA', computeMessages.file);
    const verified = verifyCompute(journal, operators);
    if (expectedFormat !== undefined && verified.format !== expectedFormat)
        throw new OsgError('INVALID_SCHEMA', computeMessages.file);
    const { head, state } = await current(store);
    if (expectedHead !== undefined && head !== expectedHead)
        throw new OsgError('STALE_HEAD', 'Head changed');
    const prior = state.has(runId(name)) ? find(state, name) : undefined;
    let prefix = '';
    if (prior) {
        prefix = await loadJournal(assets, prior);
        if (prior.format !== verified.format || !journal.startsWith(prefix) || (prior.operators &&
            (operators === undefined || !operators.startsWith(await load(assets, prior.operators)))))
            throw new OsgError('INVALID_DELTA', computeMessages.extension);
    }
    // Existing cold-format runs remain readable. New capability appends use
    // immutable suffixes, including public import after a segmented sync.
    const manifest = verified.format === 'capability-journal' && prior && (journal.length > prefix.length || prior.journalManifest)
        ? await storeExtension(assets, prior, journal.slice(prefix.length)) : undefined;
    if (!manifest)
        await assets.put(journal);
    if (operators !== undefined)
        await assets.put(operators);
    return commitProjection(store, name, head, state, verified, journal, operators, manifest);
}
const warmRuns = new WeakMap();
const newChecker = () => createPortableVerifier((bytes) => bytesToHex(sha256(bytes))).createJournalVerifier();
function checkedAppend(checker, text) {
    try {
        return checker.append(text);
    }
    catch {
        throw new OsgError('VERIFY_FAILED', computeMessages.asset);
    }
}
const runQueues = new WeakMap();
export async function syncCapabilityRun(store, assets, name, base, suffix, target) {
    const queues = runQueues.get(store) ?? new Map();
    runQueues.set(store, queues);
    const previous = queues.get(name) ?? Promise.resolve();
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    const tail = previous.then(() => gate);
    queues.set(name, tail);
    await previous;
    try {
        return await syncCapabilityRunLocked(store, assets, name, base, suffix, target);
    }
    finally {
        release();
        if (queues.get(name) === tail)
            queues.delete(name);
    }
}
async function syncCapabilityRunLocked(store, assets, name, base, suffix, target) {
    if (!runName.test(name) || !validRef(target) || (base !== null && !validRef(base)) || /[^\x00-\x7f]/.test(suffix))
        throw new OsgError('INVALID_SCHEMA', computeMessages.file);
    const cache = warmRuns.get(store) ?? new Map();
    warmRuns.set(store, cache);
    // Only retry unrelated graph HEAD changes. The run's exact digest remains
    // the authorization boundary on every attempt.
    for (let attempt = 0;; attempt++) {
        try {
            const rows = await store.rows();
            verify(rows);
            const head = rows.find(row => row.row_type === 'head' && row.branch === 'main')?.head;
            if (!head)
                throw new OsgError('NOT_INITIALIZED', 'Graph is not initialized');
            const state = snapshot(rows, head).state;
            const prior = state.has(runId(name)) ? find(state, name) : undefined;
            let prefix = '', checker, verified, waves = 0;
            if (prior) {
                if (!base || prior.format !== 'capability-journal' || prior.journal.sha256 !== base.sha256 || prior.journal.bytes !== base.bytes)
                    throw new OsgError('STALE_HEAD', 'Committed capability prefix changed');
                prefix = await loadJournal(assets, prior);
                const warm = cache.get(name);
                if (warm && warm.ref.sha256 === base.sha256 && warm.ref.bytes === base.bytes && warm.waves < 16) {
                    checker = warm.checker;
                    verified = warm.verified;
                    waves = warm.waves;
                }
                else {
                    checker = newChecker();
                    verified = checkedAppend(checker, prefix);
                }
                checkProjection(state, prior, verified, prefix);
            }
            else {
                if (base !== null)
                    throw new OsgError('STALE_HEAD', 'Committed capability prefix missing');
                checker = newChecker();
            }
            const journal = prefix + suffix;
            if (journal.length !== target.bytes || textSha(journal) !== target.sha256)
                throw new OsgError('VERIFY_FAILED', computeMessages.asset);
            if (suffix)
                verified = checkedAppend(checker, suffix);
            if (!verified)
                throw new OsgError('VERIFY_FAILED', computeMessages.asset);
            const manifest = await storeExtension(assets, prior, suffix);
            let result;
            try {
                result = await commitProjection(store, name, head, state, verified, journal, undefined, manifest);
            }
            catch (error) {
                cache.delete(name);
                if (error instanceof OsgError && error.code === 'STALE_HEAD' && attempt < 3)
                    continue;
                throw error;
            }
            cache.set(name, { ref: target, checker, verified, waves: waves + 1 });
            return { ...result, counts: { ...result.counts }, journal: fileRef(journal) };
        }
        catch (error) {
            cache.delete(name);
            throw error;
        }
    }
}
export async function listRuns(store) {
    const { state } = await current(store);
    return [...state.values()].filter((row) => row.kind === 'compute_run').map(runProps).sort((a, b) => a.name < b.name ? -1 : 1);
}
/** Pin verification and export to a single storage snapshot, not multiple live HEAD reads. */
async function verifiedState(store) {
    const rows = await store.rows();
    verify(rows);
    const head = rows.find((row) => row.row_type === 'head' && row.branch === 'main')?.head;
    if (!head)
        throw new OsgError('NOT_INITIALIZED', 'Graph is not initialized');
    return { head, state: snapshot(rows, head).state };
}
async function checkRun(state, assets, run) {
    const journal = await loadJournal(assets, run);
    const operators = run.operators ? await load(assets, run.operators) : undefined;
    const verified = verifyCompute(journal, operators);
    const elements = checkProjection(state, run, verified, journal, operators);
    return { journal, operators, verified, elements };
}
/** Graph integrity, immutable assets, mathematical re-check, and graph projection. */
export async function verifyRuns(store, assets, name) {
    const { head, state } = await verifiedState(store);
    const runs = name === undefined ? [...state.values()].filter((row) => row.kind === 'compute_run').map(runProps) : [find(state, name)];
    const results = [];
    for (const run of runs) {
        const { verified, elements } = await checkRun(state, assets, run);
        results.push({ name: run.name, format: verified.format, journal: { ...run.journal }, counts: verified.counts, elements,
            ...(verified.format === 'capability-journal' ? { verification: 'exact_capabilities_and_finite_numeric_samples', exact_numeric_proof: false } :
                verified.format === 'proof-journal' || verified.format === 'exact-v5-journal' ? { verification: 'exact_claims' } : {}) });
    }
    return { verified: true, graphCommitId: head, runs: results };
}
/** Byte-identical replay files from the same verified snapshot; no repeated proof execution. */
export async function exportRunSnapshot(store, assets, name) {
    const { head, state } = await verifiedState(store);
    const run = find(state, name);
    const { journal, operators, verified } = await checkRun(state, assets, run);
    return { graphCommitId: head, files: { [{ 'chain-trace': 'trace.jsonl', 'mwis-certificate': 'certificates.jsonl', 'capability-journal': 'capabilities.jsonl', 'proof-journal': 'proofs.jsonl', 'exact-v5-journal': 'exact.jsonl' }[run.format] ?? 'agents.jsonl']: journal,
            ...(operators === undefined ? {} : { 'operators.jsonl': operators }), ...verified.replayFiles } };
}
export async function exportRun(store, assets, name) {
    return (await exportRunSnapshot(store, assets, name)).files;
}
/** Discover exact receipts across stored runs on one verified graph snapshot.
 * Match by content identity, not by an unverified semantic similarity score.
 * Verify the full source journal of every returned run before exposing a match.
 */
export async function findExactReceipts(store, assets, query) {
    const id = /^[0-9a-f]{64}$/;
    const limit = query.limit ?? 10;
    if ((!query.modelId && !query.receiptId && !query.kind) || (query.modelId !== undefined && !id.test(query.modelId)) ||
        (query.receiptId !== undefined && !id.test(query.receiptId)) || (query.kind !== undefined && !['field', 'polynomial_interval', 'adaptive_interval'].includes(query.kind)) ||
        !Number.isSafeInteger(limit) || limit < 1 || limit > 20)
        throw new OsgError('INVALID_SCHEMA', 'Invalid exact receipt query');
    const rows = await store.rows();
    verify(rows);
    const head = rows.find(row => row.row_type === 'head' && row.branch === 'main')?.head;
    if (!head)
        throw new OsgError('NOT_INITIALIZED', 'Graph is not initialized');
    const state = snapshot(rows, head).state;
    const runs = new Map([...state.values()].filter(row => row.kind === 'compute_run').map(row => [runProps(row).name, runProps(row)]));
    const matches = [], checked = new Set();
    for (const row of [...state.values()].filter(row => row.kind === 'compute_certificate').sort((a, b) => a.element_id < b.element_id ? -1 : a.element_id > b.element_id ? 1 : 0)) {
        const p = JSON.parse(row.props);
        if (p.verification !== 'independent_exact_replay' || typeof p.run !== 'string')
            continue;
        if ((query.modelId && p.problem !== query.modelId) || (query.receiptId && p.trace_id !== query.receiptId) || (query.kind && p.kind !== query.kind))
            continue;
        const run = runs.get(p.run);
        if (!run || run.format !== 'exact-v5-journal')
            throw new OsgError('VERIFY_FAILED', computeMessages.graph);
        if (!checked.has(run.name)) {
            await checkRun(state, assets, run);
            checked.add(run.name);
        }
        matches.push({ run: run.name, receiptId: p.trace_id, modelId: p.problem, kind: p.kind, journal: run.journal, elementId: row.element_id });
        if (matches.length >= limit)
            break;
    }
    return { head, matches, verification: 'independent_exact_replay' };
}
