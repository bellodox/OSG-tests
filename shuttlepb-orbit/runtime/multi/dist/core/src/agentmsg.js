// Copyright 2026 Vlad Bellomorski
// SPDX-License-Identifier: Apache-2.0
// Agent messaging (Compute.11): compact canonical records exchanged over ParticipationGraph.
// One batch = one activity = one commit. Batches of one actor are chained by `requires` and numbered by seq.
// A codebook (one activity per verb, versioned by `note`) defines verbs; old messages decode against the
// codebook at their own pinned head. All content stays an untrusted hypothesis; nothing here approves anything.
import { sha256 } from '@noble/hashes/sha2.js';
import { bytesToHex } from '@noble/hashes/utils.js';
import { OsgError } from '../../contracts/src/index.js';
export const agentMsgProtocol = 'osg-agentmsg-1';
export const agentMsgMessages = {
    verb: 'Invalid verb', types: 'Invalid field types', template: 'Invalid template',
    record: 'Invalid message record', unknownVerb: 'Unknown verb', fields: 'Fields do not match the verb',
    author: 'Only the codebook actor may define verbs', long: 'Record longer than one batch',
    translation: 'Invalid translation metadata', dependency: 'Invalid answer dependency', answers: 'Too many answer dependencies', cursor: 'Invalid cursor', empty: 'No records', identity: 'Invalid message identity', key: 'Invalid send key', retry: 'Send key reused with different content', interleaved: 'Cannot resume interrupted send after another batch'
};
const SYM = /^[A-Za-z0-9:._-]{1,96}$/;
const HEX = /^[0-9a-f]{64}$/;
const INT = /^(0|[1-9][0-9]{0,15})$/;
const CHECK = {
    h: (v) => HEX.test(v), i: (v) => INT.test(v) && Number.isSafeInteger(Number(v)), s: (v) => SYM.test(v)
};
const MAXTEXT = 8000; // ParticipationGraph limit is 8192 characters per activity
const sha = (text) => bytesToHex(sha256(new TextEncoder().encode(text)));
const fail = (message, code = 'USAGE') => { throw new OsgError(code, message); };
/** Seed codebook: [verb, field types (h hash, i integer, s symbol), plain-word template]. */
export const seedVerbs = [
    ['publish', 'h,i,i', 'published journal {0}: {1} bytes, {2} capabilities'],
    ['request', 'h,s', 'requests the result for {0} ({1})'],
    ['result', 'h,h', 'result for {0} is {1}'],
    ['ack', 'h', 'acknowledges {0}'],
    ['error', 's,h', 'error {0} about {1}']
];
export function parseTypes(text) {
    const types = text === 'none' || text === '' ? [] : text.split(',');
    if (types.length > 16 || !types.every((t) => Object.hasOwn(CHECK, t)))
        fail(agentMsgMessages.types);
    return types;
}
const fieldsOk = (types, fields) => fields.length === types.length && fields.every((f, i) => CHECK[types[i]](f));
export function encode(book, verb, fields) {
    const def = book.get(verb);
    if (!def)
        fail(agentMsgMessages.unknownVerb);
    const values = fields.map(String);
    if (!fieldsOk(def.types, values))
        fail(agentMsgMessages.fields);
    return ['m1', verb, ...values].join('|');
}
export function decode(book, line) {
    const parts = line.split('|');
    if (parts[0] !== 'm1' || parts.length < 2 || !SYM.test(parts[1]))
        fail(agentMsgMessages.record);
    const verb = parts[1], fields = parts.slice(2), def = book.get(verb);
    if (!def)
        return { verb, fields, known: false, plain: null };
    if (!fieldsOk(def.types, fields))
        fail(agentMsgMessages.fields);
    return { verb, fields, known: true, plain: def.template.replace(/\{(\d+)\}/g, (_, n) => fields[Number(n)] ?? '') };
}
const entryText = (verb, types, template) => {
    if (!SYM.test(verb))
        fail(agentMsgMessages.verb);
    parseTypes(types);
    if (/[|\n]/.test(template) || template.length > 200 || template.length === 0)
        fail(agentMsgMessages.template);
    return `cb1|${verb}|${types === '' ? 'none' : types}|${template}`;
};
function batch(text) {
    if (typeof text !== 'string')
        return null;
    const nl = text.indexOf('\n');
    if (nl < 0)
        return null;
    const header = text.slice(0, nl), lines = text.slice(nl + 1).split('\n');
    const match = /^b([12])\|([1-9]\d{0,14})(?:\|(.*))?$/.exec(header);
    if (!match)
        return null;
    const seq = Number(match[2]);
    if (match[1] === '1')
        return match[3] === undefined ? { seq, lines } : null;
    try {
        const m = JSON.parse(match[3]);
        if (!Array.isArray(m) || m.length !== 5 || typeof m[0] !== 'string' || !SYM.test(m[0]) || typeof m[1] !== 'string' || !/^(ROOT|c[0-9a-f]{64})$/.test(m[1]) ||
            !(m[2] === null || typeof m[2] === 'string' && HEX.test(m[2])) || !Number.isSafeInteger(m[3]) || m[3] < 0 ||
            !Array.isArray(m[4]) || !m[4].every((d) => Array.isArray(d) && d.length === 2 && typeof d[0] === 'string' && SYM.test(d[0]) && typeof d[1] === 'string' && /^shared:activity:[0-9a-f]{64}@c[0-9a-f]{64}$/.test(d[1])) ||
            new Set(m[4].map((d) => d[0])).size !== m[4].length)
            return null;
        return { seq, lines, meta: m };
    }
    catch {
        return null;
    }
}
const ownSeq = (cursor, actor) => Object.hasOwn(cursor, actor) ? cursor[actor] : 0;
const definition = (text, verb, version) => {
    const p = text.split('|');
    if (p[0] !== 'cb1' || p.length !== 4 || p[1] !== verb)
        return;
    try {
        return { types: parseTypes(p[2]), template: p[3], version };
    }
    catch {
        return;
    }
};
export class Channel {
    graph;
    actor;
    ctx;
    sid;
    cbActor;
    seq = 0;
    tail = null;
    pageSize;
    constructor(graph, options) {
        this.graph = graph;
        if (typeof options.actor !== 'string' || !SYM.test(options.actor) || !SYM.test(options.codebookActor ?? options.actor) || typeof options.contextId !== 'string' || !options.contextId || options.contextId.length > 243)
            fail(agentMsgMessages.identity);
        this.actor = options.actor;
        this.ctx = options.contextId;
        this.sid = options.sessionId ?? 'agent-msg';
        this.cbActor = options.codebookActor ?? options.actor;
        this.pageSize = options.pageSize ?? 1000;
    }
    async all(contextId, head, filter = {}) {
        const first = await this.graph.list({ contextId, head, limit: this.pageSize, ...filter });
        let items = first.items, page = first;
        while (page.truncated) {
            page = await this.graph.list({ contextId, head: first.head, limit: this.pageSize, after: page.nextAfter, ...filter });
            items = items.concat(page.items);
        }
        return { head: first.head, items };
    }
    /** Resume this actor's chain (seq and tail) from the graph. */
    async open() {
        const { items } = await this.all(this.ctx, undefined, { actor: this.actor });
        let best = null, bestSeq = 0;
        for (const item of items) {
            const m = batch(item.text);
            if (m && item.activityId === `b-${m.seq}` && m.seq > bestSeq) {
                bestSeq = m.seq;
                best = item;
            }
        }
        this.seq = bestSeq;
        this.tail = best ? { elementId: best.elementId, version: best.version } : null;
        return this;
    }
    /** The codebook at a pinned head (default current). Only the codebook actor's entries are trusted. */
    async loadBook(head) {
        const r = await this.all(`${this.ctx}/codebook`, head, { actor: this.cbActor });
        const book = new Map();
        for (const item of r.items) {
            if (typeof item.text !== 'string')
                continue;
            const p = item.text.split('|');
            if (p[0] !== 'cb1' || p.length !== 4 || !SYM.test(p[1]) || item.activityId !== `cb-${p[1]}`)
                continue;
            try {
                book.set(p[1], { types: parseTypes(p[2]), template: p[3], version: item.version });
            }
            catch { /* ignore malformed entry */ }
        }
        return { book, head: r.head };
    }
    async define(verb, types, template) {
        if (this.actor !== this.cbActor)
            fail(agentMsgMessages.author);
        const text = entryText(verb, types, template), id = `cb-${verb}`;
        const { items } = await this.all(`${this.ctx}/codebook`, undefined, { actor: this.actor, activityId: id });
        const current = items[0] ?? null;
        if (current && current.text === text)
            return { noop: true, version: current.version, head: null };
        const r = await this.graph.submit(this.actor, { sessionId: this.sid, requestId: `cb-${sha(JSON.stringify([this.ctx, text, current?.version ?? null]))}`,
            contextId: `${this.ctx}/codebook`, activityId: id, action: current ? 'note' : 'start', text, expectedVersion: current?.version ?? null, requires: [] });
        return { noop: false, version: r.version, head: r.head };
    }
    async seed() { for (const [verb, types, template] of seedVerbs)
        await this.define(verb, types, template); }
    /** Send records. `answers` are the exact element versions this message depends on; a stale version is refused, never refreshed. */
    async send(lines, answers = [], sendKey) {
        if (!lines.length)
            fail(agentMsgMessages.empty);
        if (sendKey !== undefined && (typeof sendKey !== 'string' || !SYM.test(sendKey)))
            fail(agentMsgMessages.key);
        for (const a of answers)
            if (!a.elementId || typeof a.version !== 'string' || !a.version)
                fail(agentMsgMessages.dependency);
        const seen = new Map();
        for (const a of answers) {
            if (seen.has(a.elementId) && seen.get(a.elementId) !== a.version)
                fail(agentMsgMessages.dependency);
            seen.set(a.elementId, a.version);
        }
        const unique = [...seen].sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0).map(([elementId, version]) => ({ elementId, version }));
        if (unique.length > 31)
            fail(agentMsgMessages.answers);
        const fingerprint = sendKey === undefined ? null : sha(JSON.stringify([this.ctx, this.cbActor, lines, unique]));
        const rid = (part) => `send-${sha(JSON.stringify([this.ctx, sendKey, part]))}`;
        if (sendKey !== undefined)
            await this.open();
        const first = sendKey === undefined ? null : await this.graph.operation(this.actor, this.sid, rid(0));
        const original = first ? batch(first.activity.text) : null;
        if (first && (!original?.meta || original.meta[2] !== fingerprint || original.meta[3] !== 0))
            fail(agentMsgMessages.retry, 'ACTIVITY_CONFLICT');
        const { book, head: bookHead } = await this.loadBook(original?.meta?.[1]);
        const verbs = lines.map(line => {
            const r = decode(book, line);
            if (!r.known)
                fail(agentMsgMessages.unknownVerb);
            return r.verb;
        });
        const plans = [];
        let i = 0, seq = original ? original.seq : this.seq + 1;
        while (i < lines.length) {
            const defs = new Map(), body = [];
            let len = 0, header = '';
            while (i < lines.length) {
                const verb = verbs[i];
                let h = header;
                if (!defs.has(verb)) {
                    const meta = [this.cbActor, bookHead, fingerprint, plans.length, [...defs, [verb, book.get(verb).version]]];
                    h = `b2|${seq}|${JSON.stringify(meta)}`;
                }
                if (h.length + len + 1 + lines[i].length > MAXTEXT)
                    break;
                defs.set(verb, book.get(verb).version);
                header = h;
                body.push(lines[i]);
                len += 1 + lines[i++].length;
            }
            if (!body.length)
                fail(agentMsgMessages.long);
            plans.push({ seq: seq++, text: [header, ...body].join('\n'), records: body.length });
        }
        const out = [];
        for (const [part, plan] of plans.entries()) {
            try {
                const previous = sendKey === undefined ? null : part === 0 ? first : await this.graph.operation(this.actor, this.sid, rid(part));
                if (previous) {
                    if (previous.activity.text !== plan.text)
                        fail(agentMsgMessages.retry, 'ACTIVITY_CONFLICT');
                    out.push({ seq: plan.seq, elementId: previous.elementId, version: previous.version, head: previous.head, idempotent: true, records: plan.records });
                    continue;
                }
                // Check the caller-supplied version before collapsing its duplicate tail requirement.
                if (part === 0 && this.tail && unique.some(a => a.elementId === this.tail.elementId && a.version !== this.tail.version))
                    fail('Activity dependency changed', 'ACTIVITY_CONFLICT');
                if (plan.seq !== this.seq + 1 || (part > 0 && this.tail?.version !== out.at(-1)?.version))
                    fail(agentMsgMessages.interleaved, 'ACTIVITY_CONFLICT');
                const requires = [...(this.tail ? [this.tail] : []), ...(part ? [] : unique.filter(a => a.elementId !== this.tail?.elementId))];
                const requestId = sendKey === undefined ? `m-${sha(JSON.stringify([this.ctx, plan.text, requires]))}` : rid(part);
                const r = await this.graph.submit(this.actor, { sessionId: this.sid, requestId, contextId: this.ctx, activityId: `b-${plan.seq}`, action: 'start', text: plan.text, expectedVersion: null, requires });
                this.seq = plan.seq;
                this.tail = { elementId: r.activityId, version: r.version };
                out.push({ seq: plan.seq, elementId: r.activityId, version: r.version, head: r.appliedHead, idempotent: r.idempotent, records: plan.records });
            }
            catch (error) {
                if (out.length)
                    throw new OsgError(error instanceof OsgError ? error.code : 'STORAGE_UNAVAILABLE', error instanceof OsgError ? error.message : 'Storage unavailable', { ...(error instanceof OsgError ? error.details : {}), sentThroughSeq: out.at(-1).seq, sentRecords: out.reduce((n, b) => n + b.records, 0) });
                throw error;
            }
        }
        return out;
    }
    /** With sinceHead, inspect only activities changed since the caller's previous pinned read. */
    async receive(head, cursor = {}, sinceHead) {
        for (const [actor, seq] of Object.entries(cursor))
            if (!SYM.test(actor) || !Number.isSafeInteger(seq) || seq < 0)
                fail(agentMsgMessages.cursor);
        const m = sinceHead === undefined ? await this.all(this.ctx, head) : await this.graph.changes(this.ctx, sinceHead, head);
        const { book } = await this.loadBook(m.head);
        const next = Object.fromEntries(Object.entries(cursor)), records = [];
        const batches = m.items.flatMap(item => {
            const b = batch(item.text);
            return b && item.activityId === `b-${b.seq}` && SYM.test(item.actor) && b.seq > ownSeq(cursor, item.actor) ? [{ item, ...b }] : [];
        }).sort((a, b) => a.item.actor < b.item.actor ? -1 : a.item.actor > b.item.actor ? 1 : a.seq - b.seq);
        const versions = [...new Set(batches.flatMap(b => b.meta?.[4].map(d => d[1]) ?? []))];
        const definitions = new Map((versions.length ? await this.graph.activityVersions(versions, m.head) : []).map(d => [d.version, d]));
        const oldHeads = batches.filter(b => !b.meta).map(b => b.item.version.slice(b.item.version.lastIndexOf('@') + 1));
        const legacy = new Map();
        if (oldHeads.length) {
            const histories = await this.graph.historicalContext(`${this.ctx}/codebook`, this.cbActor, oldHeads, m.head);
            for (const [at, entries] of histories) {
                const defs = new Map();
                for (const d of entries) {
                    if (typeof d.text !== 'string')
                        continue;
                    const verb = d.text.split('|')[1];
                    if (typeof verb !== 'string' || !SYM.test(verb) || d.activityId !== `cb-${verb}`)
                        continue;
                    const def = definition(d.text, verb, d.version);
                    if (def)
                        defs.set(verb, def);
                }
                legacy.set(at, defs);
            }
        }
        for (const { item, seq, lines, meta } of batches) {
            const gap = seq > ownSeq(next, item.actor) + 1;
            let pinned;
            if (meta) {
                pinned = new Map();
                for (const [verb, version] of meta[4]) {
                    const d = definitions.get(version);
                    if (!d || typeof d.text !== 'string' || d.actor !== meta[0] || d.contextId !== `${this.ctx}/codebook` || d.activityId !== `cb-${verb}`)
                        continue;
                    const def = definition(d.text, verb, version);
                    if (def)
                        pinned.set(verb, def);
                }
                if (meta[0] !== this.cbActor)
                    pinned.clear();
            }
            else {
                const at = item.version.slice(item.version.lastIndexOf('@') + 1);
                pinned = legacy.get(at) ?? new Map();
            }
            for (const line of lines) {
                let decoded;
                try {
                    const d = decode(pinned, line);
                    decoded = { ...d, definitionVersion: pinned.get(d.verb)?.version };
                }
                catch (error) {
                    decoded = { error: error.message };
                }
                records.push({ actor: item.actor, seq, gap, elementId: item.elementId, version: item.version, line, ...decoded });
            }
            Object.defineProperty(next, item.actor, { value: Math.max(ownSeq(next, item.actor), seq), enumerable: true, writable: true, configurable: true });
        }
        return { head: m.head, codebook: Object.fromEntries([...book].map(([verb, d]) => [verb, { types: d.types.join(',') || 'none', template: d.template }])), records, cursor: next };
    }
    /** A translation stored beside a message (never replacing it), with model, prompt hash and input commit. */
    async translate(message, text, meta) {
        if (!SYM.test(meta.model) || !HEX.test(meta.promptHash) || !/^(ROOT|c[0-9a-f]{64})$/.test(meta.inputCommit) || /\n/.test(text) || !text)
            fail(agentMsgMessages.translation);
        const body = `t1|${meta.model}|${meta.promptHash}|${meta.inputCommit}|${text}`;
        if (body.length > MAXTEXT)
            fail(agentMsgMessages.translation);
        const activityId = `t-${sha([message.elementId, message.version, meta.model, meta.promptHash].join('\n')).slice(0, 48)}`;
        const existing = (await this.all(`${this.ctx}/translations`, undefined, { actor: this.actor, activityId })).items[0];
        if (existing?.text === body && existing.requires?.length === 1 && existing.requires[0].elementId === message.elementId && existing.requires[0].version === message.version)
            return { head: existing.version.slice(existing.version.lastIndexOf('@') + 1), version: existing.version, elementId: existing.elementId };
        const r = await this.graph.submit(this.actor, { sessionId: this.sid, requestId: `t-${sha(JSON.stringify([this.ctx, message.elementId, message.version, meta.model, meta.promptHash, meta.inputCommit, text]))}`,
            contextId: `${this.ctx}/translations`, activityId, action: 'start', text: body,
            expectedVersion: null, requires: [{ elementId: message.elementId, version: message.version }] });
        return { head: r.head, version: r.version, elementId: r.activityId };
    }
}
export function parseCursor(text) {
    if (!text)
        return {};
    const cursor = {};
    for (const part of text.split(',')) {
        const m = /^([A-Za-z0-9:._-]{1,96}):(\d{1,15})$/.exec(part);
        if (!m)
            fail(agentMsgMessages.cursor);
        if (Object.hasOwn(cursor, m[1]))
            fail(agentMsgMessages.cursor);
        Object.defineProperty(cursor, m[1], { value: Number(m[2]), enumerable: true, writable: true, configurable: true });
    }
    return cursor;
}
export function parseAnswers(text) {
    if (!text)
        return [];
    return text.split(',').map((part) => {
        const at = part.indexOf('='); // versions already contain '@', so '=' separates element ID and version
        if (at < 1 || at === part.length - 1)
            return fail(agentMsgMessages.dependency);
        return { elementId: part.slice(0, at), version: part.slice(at + 1) };
    });
}
