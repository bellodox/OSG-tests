// Record both cases in OSG Multi: exact states in a WorldGraph, the legs and their comparison in a
// ParticipationGraph, then reopen cold and compare every state with the Compute ledger.
// usage: node multi.mjs <osg-multi dir> <compute results dir> <leg results dir> <out dir>
// OSG Multi is not part of this repository.
import {createHash} from 'node:crypto';
import {mkdir, readFile, writeFile, rm} from 'node:fs/promises';
import {join, resolve} from 'node:path';
import {pathToFileURL} from 'node:url';

const [multi, compute, legs, out] = process.argv.slice(2);
const load = p => import(pathToFileURL(resolve(multi, 'dist', p)).href);
const {WorldGraph} = await load('core/src/world.js');
const {ParticipationGraph} = await load('core/src/participation.js');
const {verify} = await load('core/src/graph.js');
const {openStore} = await load('storage-lance/src/index.js');

const sha = b => createHash('sha256').update(b).digest('hex');
const json = async p => JSON.parse(await readFile(p, 'utf8'));
const micros = s => { const [n, d = 1n] = s.split('/').map(BigInt); return Number((n * 2000000n + d) / (2n * d)); };

await rm(out, {recursive: true, force: true});
await mkdir(join(out, 'assets'), {recursive: true});
const assets = {
  async put(b) { const id = sha(b); await writeFile(join(out, 'assets', id), b); return id; },
  async get(id) { return new Uint8Array(await readFile(join(out, 'assets', id))); },
};

// One record per entity per frame, taken from the Compute trajectory segments.
async function worldRecords(c) {
  const entries = (await readFile(join(compute, `${c}.ledger`), 'utf8')).trim().split('\n').map(JSON.parse);
  const segments = {DG: [], 'asteroid-face': []};
  const rejected = new Set();
  for (const e of entries) {
    if (e.kind === 'trajectory_segment') segments[e.body.content.entity].push(e.body.content);
    if (e.kind === 'cert_check' && e.body.cert_kind === 'plausibility_step' && !e.body.outcome.ok)
      rejected.add(e.body.outcome.bound[0]);
  }
  const marked = new Set(entries.filter(e => e.kind === 'trajectory_segment' && rejected.has(e.body.content_sha256))
    .map(e => e.body.content.t0));
  const records = [];
  const n = segments.DG.length;
  for (let i = 0; i <= n; i++) {
    for (const entityId of ['DG', 'asteroid-face']) {
      const s = segments[entityId][Math.min(i, n - 1)];
      const end = i === n;
      const t = end ? s.t1 : s.t0;
      records.push({sequence: records.length + 1, step: i, timeMicros: micros(t), entityId, frameId: 'asteroid-frame',
        operation: 'state', marked: entityId === 'DG' && !end && marked.has(t),
        payload: new TextEncoder().encode(JSON.stringify({t, p: end ? s.p1 : s.p0, v: end ? s.v1 : s.v0, m: end ? s.m1 : s.m0}))});
    }
  }
  return records;
}

const store = await openStore(join(out, 'graph'), true);
const world = await WorldGraph.open(store, assets);
const peers = new ParticipationGraph(store);
const written = {};

async function activity(actor, c, activityId, text, requires = []) {
  const base = {sessionId: `dg-asteroid-${c}`, contextId: `dg-asteroid/${c}`, activityId};
  const started = await peers.submit(actor, {...base, requestId: `${activityId}-start`, action: 'start',
    text: activityId, expectedVersion: null, requires});
  await peers.submit(actor, {...base, requestId: `${activityId}-finish`, action: 'finish', text,
    expectedVersion: started.version, requires});
  const done = await peers.operation(actor, base.sessionId, `${activityId}-finish`);
  return {elementId: done.elementId, version: done.version};
}

for (const c of ['v005', 'v050']) {
  const records = await worldRecords(c);
  const appended = await world.append(`dg-asteroid-${c}`, 0, records);
  const report = await json(join(compute, `${c}.report.json`));
  const results = [];
  const done = [];
  for (const leg of [1, 2]) {
    const r = await json(join(legs, `result-${c}-ubuntu-24.04-np1-rep${leg}`, 'result.json'));
    results.push(r);
    done.push(await activity(`leg${leg}`, c, `leg${leg}`, JSON.stringify({run: 52758749535, cpu: r.cpu,
      runner: r.runner, frames_sha256: r.frames_sha256, time_history_sha256: r.time_history_sha256})));
  }
  const identical = ['frames_sha256', 'time_history_sha256'].every(k => results[0][k] === results[1][k]);
  const compared = await activity('comparer', c, 'compare', JSON.stringify({identical}), done);
  await activity('compute', c, 'impact', JSON.stringify({compute_ledger_head: report.ledger_head,
    compute_verify: report.verify.ok, first_rejected_window_s: report.first_rejected_window_s,
    nose_reaches_face_window_s: report.first_not_clear_window_s, outcome: 'collided',
    world_asset: appended.assetHash}), [compared]);
  written[c] = {records, identical};
}

// Cold reopen: new store handle and graph objects, every byte read back.
store.close();
const again = await openStore(join(out, 'graph'), false);
const cold = await WorldGraph.open(again, assets);
const coldPeers = new ParticipationGraph(again);
const summary = {graph: verify(await again.rows()), head: cold.revision.head, cases: {}};
for (const [c, {records, identical}] of Object.entries(written)) {
  const read = [];
  let from = 1;
  while (from !== null) {
    const page = await cold.range({runId: `dg-asteroid-${c}`, epoch: 0, fromSequence: from, limit: 1000});
    read.push(...page.records);
    from = page.nextSequence;
  }
  const same = read.length === records.length && read.every((r, i) =>
    r.timeMicros === records[i].timeMicros && Buffer.from(r.payload).equals(Buffer.from(records[i].payload)));
  const marked = await cold.marked({runId: `dg-asteroid-${c}`, epoch: 0});
  const items = await coldPeers.list({contextId: `dg-asteroid/${c}`});
  summary.cases[c] = {world_records: read.length, identical_to_ledger_states: same, contact_marked: marked.records.length,
    legs_identical: identical, activities: items.items.length, finished: items.items.filter(a => JSON.stringify(a).includes('"finished"')).length};
}
again.close();
await writeFile(join(out, 'report.json'), JSON.stringify(summary, null, 1) + '\n');
console.log(JSON.stringify(summary, null, 1));
