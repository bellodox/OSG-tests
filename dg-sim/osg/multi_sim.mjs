// Append the simulator's run to the same Multi graph as the solver record (epoch 0 = solver,
// epoch 1 = Metaverse Simulator), reopen cold and compare the two inside the graph.
// usage: node multi_sim.mjs <osg-multi dir> <solver multi graph.tar.gz> <sim ledger dir> <sim result dir> <out dir>
import {createHash} from 'node:crypto';
import {execFileSync} from 'node:child_process';
import {mkdir, readFile, writeFile, rm} from 'node:fs/promises';
import {join, resolve} from 'node:path';
import {pathToFileURL} from 'node:url';

const [multi, tarball, ledgers, sim, out] = process.argv.slice(2);
const load = p => import(pathToFileURL(resolve(multi, 'dist', p)).href);
const {WorldGraph} = await load('core/src/world.js');
const {ParticipationGraph} = await load('core/src/participation.js');
const {verify} = await load('core/src/graph.js');
const {openStore} = await load('storage-lance/src/index.js');
const sha = b => createHash('sha256').update(b).digest('hex');
const json = async p => JSON.parse(await readFile(p, 'utf8'));
const num = s => { const [n, d = '1'] = s.split('/'); return Number(n) / Number(d); };

await rm(out, {recursive: true, force: true});
await mkdir(out, {recursive: true});
execFileSync('tar', ['xzf', resolve(tarball), '-C', resolve(out)]);
const assets = {
  async put(b) { const id = sha(b); await writeFile(join(out, 'assets', id), b); return id; },
  async get(id) { return new Uint8Array(await readFile(join(out, 'assets', id))); },
};

async function simRecords(c) {
  const entries = (await readFile(join(ledgers, `${c}.ledger`), 'utf8')).trim().split('\n').map(JSON.parse);
  const segments = {DG: [], 'asteroid-face': []};
  const rejected = new Set();
  for (const e of entries) {
    if (e.kind === 'trajectory_segment') segments[e.body.content.entity].push(e.body.content);
    if (e.kind === 'cert_check' && e.body.cert_kind === 'plausibility_step' && !e.body.outcome.ok)
      rejected.add(e.body.outcome.bound[0]);
  }
  const marked = new Set(entries.filter(e => e.kind === 'trajectory_segment' && rejected.has(e.body.content_sha256))
    .map(e => e.body.content.t0));
  const records = [], n = segments.DG.length;
  for (let i = 0; i <= n; i++) {
    for (const entityId of ['DG', 'asteroid-face']) {
      const s = segments[entityId][Math.min(i, n - 1)], end = i === n, t = end ? s.t1 : s.t0;
      records.push({sequence: records.length + 1, step: i, timeMicros: Math.round(num(t) * 1e6), entityId,
        frameId: 'asteroid-frame', operation: 'state', marked: entityId === 'DG' && !end && marked.has(t),
        payload: new TextEncoder().encode(JSON.stringify({t, p: end ? s.p1 : s.p0, v: end ? s.v1 : s.v0, m: end ? s.m1 : s.m0}))});
    }
  }
  return records;
}

async function all(world, runId, epoch) {
  const read = [];
  for (let from = 1; from !== null;) {
    const page = await world.range({runId, epoch, fromSequence: from, limit: 1000});
    read.push(...page.records);
    from = page.nextSequence;
  }
  return read;
}

let store = await openStore(join(out, 'graph'), false);
const world = await WorldGraph.open(store, assets);
const peers = new ParticipationGraph(store);
const written = {};
for (const c of ['v005', 'v050']) {
  const records = await simRecords(c);
  const appended = await world.append(`dg-asteroid-${c}`, 1, records);
  const check = await json(join(sim, c, 'check.json'));
  const report = await json(join(ledgers, `${c}.report.json`));
  const base = {sessionId: `dg-asteroid-${c}`, contextId: `dg-asteroid/${c}`, activityId: 'simulator'};
  const solverImpact = await peers.operation('compute', base.sessionId, 'impact-finish');
  const requires = [{elementId: solverImpact.elementId, version: solverImpact.version}];
  const started = await peers.submit('metaverse', {...base, requestId: 'simulator-start', action: 'start',
    text: 'simulator', expectedVersion: null, requires});
  await peers.submit('metaverse', {...base, requestId: 'simulator-finish', action: 'finish',
    text: JSON.stringify({github_run: 52770577195, checks: check.checks, thrusters_disabled: check.thrusters_disabled,
      docks_left: check.docks_left, sim_ledger_head: report.ledger_head, world_asset: appended.assetHash}),
    expectedVersion: started.version, requires});
  written[c] = records;
}
store.close();

store = await openStore(join(out, 'graph'), false);
const cold = await WorldGraph.open(store, assets);
const coldPeers = new ParticipationGraph(store);
const summary = {graph: verify(await store.rows()), head: cold.revision.head, cases: {}};
for (const [c, records] of Object.entries(written)) {
  const solver = await all(cold, `dg-asteroid-${c}`, 0), sims = await all(cold, `dg-asteroid-${c}`, 1);
  const same = sims.length === records.length && sims.every((r, i) =>
    r.timeMicros === records[i].timeMicros && Buffer.from(r.payload).equals(Buffer.from(records[i].payload)));
  // match by frame: solver step k is simulator step 100 + k (100 approach windows come first)
  const at = new Map(solver.map(r => [`${r.entityId}@${r.step}`, JSON.parse(new TextDecoder().decode(r.payload))]));
  let paired = 0, worst = 0;
  for (const r of sims) {
    const other = at.get(`${r.entityId}@${r.step - 100}`);
    if (!other) continue;
    const mine = JSON.parse(new TextDecoder().decode(r.payload));
    paired++;
    worst = Math.max(worst, Math.hypot(...mine.p.map((x, k) => num(x) - num(other.p[k]))));
  }
  const items = await coldPeers.list({contextId: `dg-asteroid/${c}`});
  summary.cases[c] = {sim_records: sims.length, identical_to_sim_ledger: same,
    contact_marked: (await cold.marked({runId: `dg-asteroid-${c}`, epoch: 1})).records.length,
    states_compared_with_solver: paired, max_position_difference_m: worst, activities: items.items.length};
}
store.close();
await writeFile(join(out, 'report.json'), JSON.stringify(summary, null, 1) + '\n');
console.log(JSON.stringify(summary, null, 1));
