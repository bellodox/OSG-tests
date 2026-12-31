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
const { WorldGraph } = await load('core/src/world.js');
const { ParticipationGraph, remember } = await load('core/src/index.js');

await mkdir(join(dir, 'assets'), { recursive: true });
const assets = {
  async put(bytes) { const h = createHash('sha256').update(bytes).digest('hex'); await writeFile(join(dir, 'assets', h), bytes); return h; },
  get: (h) => readFile(join(dir, 'assets', h)),
};
const store = await openStore(join(dir, 'graph'), true);
const world = await WorldGraph.open(store, assets);
const peers = new ParticipationGraph(store);
const CONTEXT = 'shuttlepb/knowledge';

const notes = [];
for (let after, head; ;) {
  const page = await peers.list({ contextId: CONTEXT, limit: 1000, after, head });
  for (const item of page.items) { try { notes.push(JSON.parse(item.text)); } catch { /* not ours */ } }
  if (!page.truncated) break;
  after = page.nextAfter; head = page.head;
}
notes.sort((a, b) => a.at - b.at);
const sequences = new Map();

async function handle(m) {
  if (m.op === 'note') {
    const note = { at: Date.now(), run: m.run, actor: m.actor, kind: m.kind, text: String(m.text).slice(0, 1500) };
    const id = `${m.run}-${note.at}-${notes.length}`;
    await peers.submit(m.actor, { sessionId: m.run, requestId: id, contextId: CONTEXT, activityId: id,
      action: 'start', text: JSON.stringify(note), expectedVersion: null });
    notes.push(note);
    if (m.kind === 'lesson') await remember(store, 'ShuttlePB ground to 200 km orbit', note.text, m.outcome || 'open', ['ShuttlePB']);
    return { count: notes.length };
  }
  if (m.op === 'notes') {
    const pick = m.kind ? notes.filter((n) => n.kind === m.kind) : notes;
    return { total: notes.length, items: pick.slice(-m.limit).map(({ actor, kind, text }) => ({ actor, kind, text })) };
  }
  if (m.op === 'telemetry') {
    const key = `${m.run}/${m.attempt}`;
    let sequence = sequences.get(key) || 0;
    const records = m.samples.map((s) => ({ sequence: ++sequence, step: sequence, timeMicros: Math.round(s.t * 1e6),
      entityId: 'PB-01', frameId: 'earth-local-horizon', operation: 'state', marked: Boolean(s.restart),
      payload: new TextEncoder().encode(JSON.stringify(s)) }));
    const out = await world.append(m.run, m.attempt, records);
    sequences.set(key, sequence);
    return { head: out.head, samples: sequence };
  }
  if (m.op === 'streams') return { streams: world.streams().streams.map(({ runId, epoch, samples }) => ({ runId, epoch, samples })) };
  throw new Error(`unknown op ${m.op}`);
}

console.log(JSON.stringify({ ready: true, notes: notes.length }));
for await (const line of createInterface({ input: process.stdin })) {
  try { console.log(JSON.stringify({ ok: true, ...(await handle(JSON.parse(line))) })); }
  catch (e) { console.log(JSON.stringify({ ok: false, error: `${e.code || ''} ${e.message}` })); }
}
