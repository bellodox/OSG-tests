#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Matched production API workloads with identical cold, local-warm and retained-native modes."""
import argparse, inspect, json, os, random, sys, time
from pathlib import Path
from collections import Counter
from contextlib import nullcontext

def require(condition,message):
    if not condition:raise RuntimeError(message)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',required=True);parser.add_argument('--out',required=True)
    parser.add_argument('--seeds',type=int,nargs='+',default=[7103,7104,7105])
    parser.add_argument('--workers',type=int,nargs='+',default=[1,4,16])
    parser.add_argument('--modes',nargs='+',choices=['cold','warm','retained'],default=['cold','warm','retained'])
    parser.add_argument('--workloads',nargs='+',choices=['distinct','repeat'],default=['distinct','repeat'])
    args=parser.parse_args();root=Path(args.root).resolve();out=Path(args.out).resolve();out.mkdir(parents=True,exist_ok=True)
    sys.path[:0]=[str(root/'tools/compute-runtime'),str(root/'tools/compute-runtime/benchmarks/discovery_swarm/discovery')]
    from run import ID,OPS,evaluate,search,tasks,native
    from swarm import run_batch
    from native_bridge import export_journal,checkout,native_call
    from native_session import NativeSession
    from service import Registry
    rows=[];budget={'max_work':128000,'max_ms':3000}
    for seed in args.seeds:
      for workload in args.workloads:
        rng=random.Random(seed);words=tasks(seed,20)
        if workload=='distinct':
            used=set();base=[];pairs=[];triples=[]
            while len(base)<32:
                w=rng.choices(list(OPS),k=7);v=evaluate(w)
                if v not in used and search(v,{})[0] is not None and search(v,{},limit=100)[0] is None:base.append(w);used.add(v)
            while len(pairs)<64:
                w=rng.choice(base)+rng.choice(base);v=evaluate(w)
                if v not in used:pairs.append(w);used.add(v)
            while len(triples)<32:
                w=rng.choice(pairs)+rng.choice(base);v=evaluate(w)
                if v not in used:triples.append(w);used.add(v)
            waves=[[evaluate(w) for w in segment] for segment in [base,pairs,triples]]
        else:
            waves=[]
            for segment in [words[:5],words[5:15],words[15:]]:
                wave=[evaluate(segment[i%len(segment)]) for i in range(64)];rng.shuffle(wave);waves.append(wave)
        for mode in args.modes:
          for workers in args.workers:
            d=out/f'{seed}-{workload}-{mode}-{workers}';d.mkdir()
            db=d/'registry.sqlite';Registry(db).close();graph=d/'graph'
            if mode!='warm':
                graph.mkdir();native(['node',str(root/'dist/cli/src/public.js'),'init','--workspace',str(graph),'--json'])
            context=NativeSession(graph,'swarm') if mode=='retained' else nullcontext()
            begin=time.perf_counter();head='ROOT';solved=work=retries=sent=0;unknown=Counter();details=[]
            with context as session:
              for i,wave in enumerate(waves):
                jobs=[{'name':'osg_discover','arguments':{'problem':{'kind':'program','left':list(ID),'right':list(target)},'budget':budget}} for target in wave]
                execute=session.run_batch if session else run_batch
                extra={'publication_budget':budget} if 'publication_budget' in inspect.signature(execute).parameters else {}
                start=time.perf_counter();result=execute(db,jobs,workers,expected_head=head,**extra)
                require(not result['publication_conflict'] and all(p['ok'] for p in result['publications'].values()),'Publication failed')
                head=result['end_head'];wave_solved=0
                for target,item in zip(wave,result['results']):
                    r=item['result']
                    if not item['reused']:work+=r.get('telemetry',{}).get('counts',{}).get('permutation_entries',0)/32
                    if r.get('status')=='verified':
                        rec=next(v for v in r['bundle']['capabilities'] if v['id']==r['capability_id'])
                        require(evaluate(rec['body']['data']['word'])==target,'Independent result evaluation failed')
                        wave_solved+=1
                    else:unknown[r.get('reason') or r.get('error',{}).get('code') or r.get('status','unknown')]+=1
                work+=sum(p['telemetry']['counts'].get('permutation_entries',0)/32 for p in result['publications'].values())
                solved+=wave_solved;native_receipt=result.get('native_sync')
                if mode=='retained' and result['publications']:
                    require(native_receipt and native_receipt['head']==head,'Native acknowledgement mismatch');sent+=native_receipt['transferred_bytes']
                if mode=='cold' and result['publications']:
                    journal=d/f'wave-{i}.jsonl';meta=export_journal(db,journal);sent+=meta['bytes']
                    native_call(graph,'import','swarm','--file',str(journal))
                    check=checkout(graph,'swarm',d/f'checkout-{i}');require(check['head']==head,'Cold checkout mismatch');db=check['store']
                details.append({'wave':i,'verified':wave_solved,'tasks':len(wave),'unique_jobs':result['executed'],'seconds':time.perf_counter()-start,'head':head,'native_receipt':native_receipt})
              if session:require(session.verify()['verified'],'Native final verification failed')
              elif mode=='cold':require(native_call(graph,'verify','swarm')['data']['verified'],'Cold final verification failed')
              else:
                r=Registry(db)
                try:require(r.audit(__import__('native_bridge').budget())['head']==head,'Local final verification failed')
                finally:r.close()
            rec={'seed':seed,'workload':workload,'mode':mode,'workers':workers,'solved':solved,'tasks':sum(map(len,waves)),'seconds':time.perf_counter()-begin,'work':int(work),'sent_bytes':sent,'unresolved':dict(unknown),'waves':details}
            rows.append(rec);(out/'results.json').write_text(json.dumps(rows,indent=2));print(json.dumps({k:v for k,v in rec.items() if k!='waves'}),flush=True)
if __name__=='__main__':main()
