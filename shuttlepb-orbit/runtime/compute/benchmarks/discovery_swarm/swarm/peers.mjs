import {openStore} from '../dist/storage-lance/src/index.js';
import {ParticipationGraph} from '../dist/core/src/participation.js';
import {verify} from '../dist/core/src/graph.js';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
for(const n of [1,4,16,64]){
 const dir=await mkdtemp(join(tmpdir(),'swarm-peer-'));const base=await openStore(dir,true);
 const handles=[];const receipts=[];const start=performance.now();
 try{
  // Separate storage handles exercise the actual native CAS. Bounded waves avoid open-store stampede.
  for(let i=0;i<n;i++) handles.push(await openStore(dir));
  await Promise.all(handles.map(async (store,i)=>{
   const g=new ParticipationGraph(store);
   for(let attempt=0;attempt<8;attempt++){
    try{const z=await g.submit('worker-'+i,{sessionId:'swarm',requestId:'r-'+i,contextId:'math/swarm',activityId:'a-'+i,action:'start',text:'Independent mathematical exploration',expectedVersion:null});receipts.push({worker:i,attempt,ok:true,head:z.appliedHead});return;}
    catch(e){if(attempt===7){receipts.push({worker:i,attempt,ok:false,code:e.code,message:e.message});return;}await new Promise(r=>setTimeout(r,10*(attempt+1)));}
   }
  }));
  const final=await new ParticipationGraph(base).list({contextId:'math/swarm',limit:1000});
  const integrity=verify(await base.rows());
  console.log(JSON.stringify({workers:n,success:receipts.filter(r=>r.ok).length,visible:final.items.length,ms:performance.now()-start,integrity,receipts}));
 }finally{for(const h of handles)h.close();base.close();await rm(dir,{recursive:true,force:true});}
}
