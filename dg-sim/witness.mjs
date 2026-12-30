// Second witness: OSGSim world service receives the OSGSim bridge; every websocket message is kept.
// usage: node witness.mjs <OSGSim dir> <out dir>   (runs until the file <out>/stop appears)
import { appendFileSync, existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const [source, out] = process.argv.slice(2).map(p => resolve(p));
mkdirSync(out, { recursive: true });
const { createWorldServer } = await import(pathToFileURL(join(source, 'apps/world-service/server.mjs')));
const app = await createWorldServer({ dataDir: join(out, 'journal') });
const socket = new WebSocket(`ws://127.0.0.1:${app.httpPort}/ws`);
socket.onmessage = m => appendFileSync(join(out, 'samples.ndjson'), m.data + '\n');
await new Promise((ok, fail) => { socket.onopen = ok; socket.onerror = fail; });
writeFileSync(join(out, 'ready'), '');
while (!existsSync(join(out, 'stop'))) await new Promise(r => setTimeout(r, 200));
const get = async path => (await fetch(`http://127.0.0.1:${app.httpPort}${path}`)).json();
writeFileSync(join(out, 'status.json'), JSON.stringify(await get('/api/status'), null, 1));
writeFileSync(join(out, 'events.json'), JSON.stringify(await get('/api/journal')));
socket.close();
await app.close();
process.exit(0);
