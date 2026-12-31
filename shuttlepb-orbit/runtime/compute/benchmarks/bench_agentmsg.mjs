// SPDX-License-Identifier: Apache-2.0
// Controlled 40x100 workload and incremental polling. Run against either build.
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join,resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';
import assert from 'node:assert/strict';
const root=resolve(process.argv[2]??'.');
const load=p=>import(pathToFileURL(join(root,'dist',p)).href);
const {openStore}=await load('storage-lance/src/index.js');
const {ParticipationGraph}=await load('core/src/participation.js');
const {Channel}=await load('core/src/agentmsg.js');
const {verify}=await load('core/src/graph.js');
const h=s=>createHash('sha256').update(s).digest('hex');
const dir=await mkdtemp(join(tmpdir(),'bench-msg-'));
const store=await openStore(dir,true);const g=new ParticipationGraph(store);
const a=new Channel(g,{actor:'A',contextId:'work'});const b=new Channel(g,{actor:'B',contextId:'work',codebookActor:'A'});
let calls={rows:0,delta:0,activityLists:0};
const raw=store.rows.bind(store);store.rows=async()=>{calls.rows++;return raw()};
const rows=store.rowsOfCommits.bind(store);store.rowsOfCommits=async (ids,kind)=>{calls.delta+=ids.length;return rows(ids,kind)};
const list=g.list.bind(g);g.list=async o=>{if(o.contextId==='work')calls.activityLists++;return list(o)};
const time=async f=>{let t=performance.now();let r=await f();return [performance.now()-t,r]};
const median=a=>a.sort((x,y)=>x-y)[Math.floor(a.length/2)];
try{
 await a.seed();await a.open();
 const line='m1|ack|'+h('x');
 const [send]=await time(async()=>{for(let i=0;i<40;i++)await a.send(Array(100).fill(line))});
 const [read,first]=await time(()=>b.receive());assert.equal(first.records.length,4000);
 const [pinned]=await time(()=>b.receive(first.head));
 const [resume]=await time(()=>a.open());
 let cur=first;let empty=[],added=[];let before={...calls};
 for(let i=0;i<10;i++){
  const [ms,n]=await time(()=>b.receive(undefined,cur.cursor,cur.head));empty.push(ms);assert.equal(n.records.length,0);
  await a.send([line]);
  const [ms2,next]=await time(()=>b.receive(undefined,cur.cursor,cur.head));added.push(ms2);assert.equal(next.records.length,1);cur=next;
 }
 const polling={rows:calls.rows-before.rows,delta_commits:calls.delta-before.delta,context_lists:calls.activityLists-before.activityLists};
 const coldStore=await openStore(dir);
 let coldMs;
 try { const cold=new Channel(new ParticipationGraph(coldStore),{actor:'B',contextId:'work',codebookActor:'A'}); [coldMs]=await time(()=>cold.receive(undefined,cur.cursor,cur.head)); } finally { coldStore.close(); }
 const verified=verify(await store.rows());
 console.log(JSON.stringify({version:JSON.parse(await (await import('node:fs/promises')).readFile(join(root,'package.json'),'utf8')).version,batches:40,records:4000,send_ms:send,receive_ms:read,pinned_ms:pinned,resume_ms:resume,poll_empty_median_ms:median(empty),poll_one_median_ms:median(added),cold_handle_empty_ms:coldMs,polling,verified},null,2));
}finally{store.close();await rm(dir,{recursive:true,force:true})}
