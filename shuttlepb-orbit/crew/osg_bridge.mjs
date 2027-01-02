// SPDX-License-Identifier: Apache-2.0
// JSON-lines bridge from the Python crew to OSG Multi: one process, one store.
// Usage: node osg_bridge.mjs <osg-multi dir> <store dir>
import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createInterface } from 'node:readline';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const [multi, dir] = process.argv.slice(2).map((p) => resolve(p));
const load = (p) => import(pathToFileURL(join(multi, 'dist', p)).href);
const { openStore } = await load('storage-lance/src/index.js');
const { openAssets } = await load('storage-lance/src/assets.js');
const { WorldGraph } = await load('core/src/world.js');
const { Channel } = await load('core/src/agentmsg.js');
const { ParticipationGraph, remember, context, importRun, nearest, textDigest, commit, headView, buildIndex, encodeIndex, decodeIndex } = await load('core/src/index.js');
const { loadEmbedder } = await load('cli/src/embedder.js');

await mkdir(join(dir, 'assets'), { recursive: true });
const assets = {
  async put(bytes) { const h = createHash('sha256').update(bytes).digest('hex'); await writeFile(join(dir, 'assets', h), bytes); return h; },
  get: (h) => readFile(join(dir, 'assets', h)),
};
const store = await openStore(join(dir, 'graph'), true);
const computeAssets = openAssets(dir);   // OSG's own text assets: compute journals
const world = await WorldGraph.open(store, assets);
const peers = new ParticipationGraph(store);
const CONTEXT = 'shuttlepb/knowledge';

// Multi's optional embeddings: GraphRAG then finds by meaning as well as by words. The vectors are kept beside the graph.
const vectorFiles = [join(dir, 'vectors.json'), join(dir, 'vectors.bin')];
let embedder = null, index = null;
try {
  embedder = await loadEmbedder(process.env.OSG_MODELS || join(multi, 'models'), true);
  const [header, data] = await Promise.all([readFile(vectorFiles[0], 'utf8'), readFile(vectorFiles[1])]);
  index = decodeIndex(header, new Uint8Array(data));
} catch (e) { if (!embedder) console.error(`no embeddings: ${e.message}`); }
async function reindex() {
  if (!embedder) return 0;
  index = (await buildIndex((await headView(store)).state, embedder, index)).index;
  const out = encodeIndex(index);
  await writeFile(vectorFiles[0], out.header); await writeFile(vectorFiles[1], out.data);
  return index.keys.length;
}
const stable = (v) => JSON.stringify(v, (_, x) => x && typeof x === 'object' && !Array.isArray(x) ? Object.fromEntries(Object.entries(x).sort()) : x);
// Records of the task's own graph: written only when they differ, each linked to what it is about.
async function upsert(nodes) {
  const view = await headView(store), now = Date.now() * 1000, out = [];
  const row = (element_id, kind, extra) => ({ element_id, kind, op: 'assert', status: 'hypothesis', src: null, dst: null,
    predicate: null, extent: null, props: null, source_hash: null, valid_from: now, valid_to: null, observed_at: now, ...extra });
  const here = new Set(nodes.map((n) => n.id));
  for (const { id, about = [], ...props } of nodes) {
    const old = view.state.get(id);
    if (!old || stable(JSON.parse(old.props ?? '{}')) !== stable(props)) out.push(row(id, 'episode', { props }));
    for (const to of about) {
      const edge = `agent:edge:about|${id}|${to}`;
      if (to !== id && (view.state.has(to) || here.has(to)) && !view.state.has(edge)) out.push(row(edge, 'about', { src: id, dst: to, predicate: 'about' }));
    }
  }
  if (out.length) await commit(store, out, 'agent:crew', 'main', view.head, view);
  return out.length;
}

const notes = [];
for (let after, head; ;) {
  const page = await peers.list({ contextId: CONTEXT, limit: 1000, after, head });
  for (const item of page.items) {
    try { notes.push({ ...JSON.parse(item.text), elementId: item.elementId, version: item.version }); } catch { /* not ours */ }
  }
  if (!page.truncated) break;
  after = page.nextAfter; head = page.head;
}
notes.sort((a, b) => a.at - b.at);
// Situations flown: each step of a flight as a point, so that OSG's nearest-vector search finds past situations that
// resemble the present one. State: height km, climb m/s, level orbital speed m/s, peak km, low side km, s to the peak.
const situations = { keys: [], hashes: [], data: [], rows: [] };
function vectorOf([h, v, w, ap, pe, apt]) {
  const u = [Math.sqrt(Math.max(0, h) / 400), v / 3000 + 0.5, w / 8000, Math.log1p(Math.max(0, ap) / 50) / 3.7, (pe + 6400) / 7000,
    Math.min(1, apt / 900)].map((x) => Math.min(1, Math.max(0, x)) * Math.PI);
  const k = 1 / Math.sqrt(u.length);                 // the cosine of two such vectors is the mean cosine of the differences
  return Float32Array.from(u.flatMap((x) => [Math.cos(x) * k, Math.sin(x) * k]));
}
function remembered(note) {
  if (note.kind !== 'flight4') return;
  const r = JSON.parse(note.text);
  r.steps.forEach(([cell, action, value, state], i) => {
    if (!state) return;
    const key = `${note.elementId}#${i}`;
    situations.keys.push(key); situations.hashes.push(textDigest(key)); situations.data.push(...vectorOf(state));
    situations.rows.push({ action, value, cell, goal: r.goal, run: r.run, flight: r.flight, end: r.end });
  });
}
notes.forEach(remembered);
// The crew's radio: Multi's agent messaging. Each system sends in its own name; every message is kept.
const RADIO = 'shuttlepb/radio', SYSTEMS = ['system0', 'system1', 'system2'];
const VERBS = [       // every field is a symbol; the first is always the time it was sent (ms)
  ['ask', 10, 'asks for a {1} burn ({2}). Moon {3} km away, coasting passes {4} km from it, braking there {5} m/s, fuel {6} kg. Best so far: {7} x {8} dv {9}'],
  ['answer', 5, 'answers with {2}, x {3}, dv {4}'],
  ['noanswer', 2, 'has no burn to offer'],
  ['order', 6, 'orders a {1} burn: {2}, x {3}, dv {4}, start at {5} s'],
  ['ack', 3, 'takes the {2} order'],
  ['result', 6, 'flew the {2} burn; aim reached: {3} (1 yes, 0 no); {4} / {5} km'],
  ['missed', 4, 'did not fly the {2} burn: found {3} s after its start'],
  ['unaimed', 4, 'did not fly the {2} burn: the nose stayed {3} degrees off its direction'],
  ['claim', 6, 'claims a {1} burn: {2}, x {3}, dv {4} ({5})'],
  ['verdict', 8, 'checked the {3} claim {4} x {5} dv {6}: {2}; score {7} (0 reaches the aim)']
];
let channels = null;
const heard = {};
async function radio(run) {
  if (channels) return channels;
  const options = (actor) => ({ actor, contextId: RADIO, codebookActor: 'crew', sessionId: run || 'crew' });
  const book = new Channel(peers, options('crew'));
  for (const [verb, n, template] of VERBS) await book.define(verb, Array(n).fill('s').join(','), template);
  const made = {};
  for (const actor of SYSTEMS) made[actor] = await new Channel(peers, options(actor)).open();
  const now = await made.system0.receive(undefined, {});          // earlier runs' messages stay for replay
  for (const actor of SYSTEMS) heard[actor] = { head: now.head, cursor: now.cursor };
  channels = made;
  return channels;
}
const message = (r) => ({ actor: r.actor, verb: r.verb, at: Number(r.fields[0]), fields: r.fields.slice(1), plain: r.plain,
  elementId: r.elementId, version: r.version });

const sequences = new Map();
const decode = (r) => JSON.parse(new TextDecoder().decode(r.payload));

async function handle(m) {
  if (m.op === 'note') {
    const note = { at: Date.now(), run: m.run, actor: m.actor, kind: m.kind, text: String(m.text).slice(0, 6000) };
    const id = `${m.run}-${note.at}-${notes.length}`;
    // requires binds this record to the exact versions it depends on; OSG refuses a stale one.
    await peers.submit(m.actor, { sessionId: m.run, requestId: id, contextId: CONTEXT, activityId: id,
      action: 'start', text: JSON.stringify(note), expectedVersion: null, requires: m.requires || [] });
    const [item] = (await peers.list({ contextId: CONTEXT, actor: m.actor, activityId: id })).items;
    const stored = { ...note, elementId: item.elementId, version: item.version };
    notes.push(stored);
    remembered(stored);
    if (m.kind === 'lesson') {
      await remember(store, m.task || 'ShuttlePB ground to 200 km orbit', note.text, m.outcome || 'open', m.about || ['ShuttlePB']);
      await reindex();
    }
    return { elementId: stored.elementId, version: stored.version };
  }
  if (m.op === 'say') {
    const channel = (await radio(m.run))[m.from];
    const [sent] = await channel.send([['m1', m.verb, Date.now(), ...m.fields].join('|')], m.answers || []);
    return { elementId: sent.elementId, version: sent.version };
  }
  if (m.op === 'hear') {               // what the others have said since this system last listened
    const channel = (await radio(m.run))[m.as], from = heard[m.as];
    const got = await channel.receive(undefined, from.cursor, from.head);
    heard[m.as] = { head: got.head, cursor: got.cursor };
    return { items: got.records.filter((r) => r.actor !== m.as && r.known).map(message).sort((a, b) => a.at - b.at) };
  }
  if (m.op === 'replay') {             // the last messages of the crew, earlier runs included
    const got = await (await radio(m.run)).system0.receive(undefined, {});
    return { items: got.records.filter((r) => r.known).map(message).sort((a, b) => a.at - b.at).slice(-Math.min(100, m.n || 20))
      .map(({ actor, at, plain }) => ({ actor, at, plain })) };
  }
  if (m.op === 'notes') {
    const pick = m.kind ? notes.filter((n) => n.kind === m.kind) : notes;
    return { total: notes.length, items: pick.slice(-m.limit).map(({ actor, kind, text, elementId, version }) => ({ actor, kind, text, elementId, version })) };
  }
  if (m.op === 'search') {
    // Plain word search over the stored records of one kind; words in the heading count more.
    const words = [...new Set(String(m.query).toLowerCase().match(/[a-z]{4,}/g) || [])];
    const hits = notes.filter((n) => n.kind === m.kind).map((n) => {
      const text = n.text.toLowerCase(), head = text.split('\n', 1)[0];
      return { n, score: words.reduce((a, w) => a + (head.includes(w) ? 4 : 0) + Math.min(3, text.split(w).length - 1), 0) };
    }).filter((h) => h.score > 0).sort((a, b) => b.score - a.score).slice(0, m.n);
    return { items: hits.map(({ n }) => ({ text: n.text, elementId: n.elementId })) };
  }
  if (m.op === 'similar') {
    if (!situations.keys.length) return { items: [] };
    const index = { model: 'flight-state-1', dimension: 12, keys: situations.keys, hashes: situations.hashes, data: Float32Array.from(situations.data) };
    const at = new Map(situations.keys.map((k, i) => [k, i]));
    return { items: nearest(index, vectorOf(m.state), m.n).filter((h) => h.similarity >= m.least)
      .map((h) => ({ similarity: Math.round(h.similarity * 1e4) / 1e4, ...situations.rows[at.get(h.key)] })) };
  }
  if (m.op === 'nearest') {   // rehearsed burns of one kind in the most similar situations: OSG's nearest-vector search
    const rows = [], latest = new Map();   // the same burn in the same situation counts once, by its newest result
    for (const n of notes) {
      if (n.kind !== 'cases') continue;
      try {
        const r = JSON.parse(n.text);
        if (r.burn !== m.burn || r.sit.length !== m.sit.length) continue;   // measured the same way
        for (const c of r.cases) {
          const row = { ...c, sit: r.sit, run: r.run };
          if (c.direction === undefined) rows.push(row); else latest.set(JSON.stringify([r.sit, c.direction, c.x, c.dv]), row);
        }
      } catch { /* cut off */ }
    }
    rows.push(...latest.values());
    if (!rows.length) return { items: [] };
    // turns: parts that are a share of a full circle, so that 359 and 1 degrees are near
    const vec = (s) => Float32Array.from(s.flatMap((x, i) => { const a = m.turns?.includes(i) ? x * 2 * Math.PI : Math.min(1, Math.max(0, x)) * Math.PI; return [Math.cos(a), Math.sin(a)]; }).map((y) => y / Math.sqrt(s.length)));
    const keys = rows.map((_, i) => String(i));
    const index = { model: 'burn-case-1', dimension: 2 * m.sit.length, keys, hashes: keys.map((k) => textDigest(k)), data: Float32Array.from(rows.flatMap((r) => Array.from(vec(r.sit)))) };
    return { items: nearest(index, vec(m.sit), m.n).map((h) => ({ similarity: Math.round(h.similarity * 1e4) / 1e4, ...rows[Number(h.key)] })) };
  }
  if (m.op === 'compute') {
    const run = await importRun(store, computeAssets, m.name, m.journal);
    return { run: m.name, format: run?.format };
  }
  if (m.op === 'graph') return { written: await upsert(m.nodes), vectors: await reindex() };
  if (m.op === 'rules') {
    const rules = {};
    for (const [id, row] of (await headView(store)).state) {
      if (!id.startsWith('agent:rule:') || row.src) continue;
      const p = JSON.parse(row.props);
      rules[p.key] = { v: p.v, value: JSON.parse(p.value) };
    }
    return { rules };
  }
  if (m.op === 'graphrag') {           // words and meaning find the first records, then two steps along the links
    const vectors = embedder && index ? { index, embedQuery: async (t) => (await embedder.embed([t]))[0] } : undefined;
    const found = await context(store, m.query, m.tokens, async () => false, undefined, { vectors });
    return { items: found.items.filter((i) => !i.elementId.startsWith('agent:rule:')).map((i) => ({ id: i.elementId,
      task: i.data.value.task, decision: String(i.data.value.decision || '').slice(0, 600), outcome: i.data.value.outcome,
      via: i.reason.via, found_by: i.reason.seed })) };
  }
  if (m.op === 'context') {
    const found = await context(store, m.query, m.tokens, async () => false);
    return { lessons: found.items.map((i) => String(i.data?.value?.decision || '').slice(0, 300)).filter(Boolean).slice(0, 3) };
  }
  if (m.op === 'telemetry') {
    const key = `${m.run}/${m.attempt}`;
    let sequence = sequences.get(key) || 0;
    const records = m.samples.map((s) => ({ sequence: ++sequence, step: sequence, timeMicros: Math.round(s.t * 1e6),
      entityId: 'PB-01', frameId: 'earth-local-horizon', operation: 'state', marked: Boolean(s.event),
      payload: new TextEncoder().encode(JSON.stringify(s)) }));
    const out = await world.append(m.run, m.attempt, records);
    sequences.set(key, sequence);
    return { head: out.head, samples: sequence };
  }
  if (m.op === 'recent') {
    const last = sequences.get(`${m.run}/${m.attempt}`) || 0;
    if (!last) return { samples: [] };
    const page = await world.range({ runId: m.run, epoch: m.attempt, fromSequence: Math.max(1, last - m.n + 1), limit: m.n });
    return { samples: page.records.map(decode) };
  }
  if (m.op === 'range') {      // a stretch of any stored flight, also of earlier runs
    const page = await world.range({ runId: m.run, epoch: m.attempt, fromSequence: m.from, limit: m.n });
    return { samples: page.records.map(decode) };
  }
  if (m.op === 'events') {
    const out = [];
    for (const { runId, epoch } of world.streams().streams.slice(-6)) {
      out.push(...(await world.marked({ runId, epoch })).records.map(decode));
    }
    return { events: out.slice(-m.n) };
  }
  if (m.op === 'streams') return { streams: world.streams().streams.map(({ runId, epoch, samples }) => ({ runId, epoch, samples })) };
  throw new Error(`unknown op ${m.op}`);
}

console.log(JSON.stringify({ ready: true, notes: notes.length }));
for await (const line of createInterface({ input: process.stdin })) {
  try { console.log(JSON.stringify({ ok: true, ...(await handle(JSON.parse(line))) })); }
  catch (e) { console.log(JSON.stringify({ ok: false, error: `${e.code || ''} ${e.message}` })); }
}
