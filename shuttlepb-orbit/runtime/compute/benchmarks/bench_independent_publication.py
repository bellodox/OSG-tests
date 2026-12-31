#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Match independently launched publication workers with reviewed-CAS and explicit latest-head policies."""
import argparse, concurrent.futures, json, pathlib, sys, tempfile, time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from service import Service,Registry
from engine import Budget,Fault,ID,evaluate
from swarm import publish_batch,publish_latest

def worker(args):
    db,word,policy=args
    s=Service(db,True)
    try:
        target=evaluate(list(word),Budget())
        r=s.call('osg_discover',{'problem':{'kind':'program','left':list(ID),'right':list(target)}})
        if r.get('status')!='verified':raise RuntimeError('Discovery failed')
        retry=0;begin=time.perf_counter()
        if policy=='latest':
            publish_latest(s.registry,r)
        else:
            while True:
                head=s.registry.head()
                try:publish_batch(s.registry,[r],head);break
                except Fault as e:
                    if e.code!='STALE_HEAD' or retry>=512:raise
                    retry+=1
        return {'retries':retry,'publication_seconds':time.perf_counter()-begin,'capability_id':r['capability_id']}
    finally:s.close()

def main():
    p=argparse.ArgumentParser();p.add_argument('--out',required=True);a=p.parse_args()
    words=[];seen=set()
    import itertools
    for word in itertools.product(['rol','tof','xor5','add2','swap'],repeat=3):
        target=evaluate(list(word),Budget())
        if target not in seen:seen.add(target);words.append(list(word))
        if len(words)==48:break
    results=[]
    for workers in [1,4,16]:
        for policy in ['reviewed-retry','latest']:
            with tempfile.TemporaryDirectory() as td:
                db=str(pathlib.Path(td)/'r.sqlite');Registry(db).close();t=time.perf_counter()
                with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
                    rows=list(pool.map(worker,[(db,w,policy) for w in words]))
                elapsed=time.perf_counter()-t;r=Registry(db)
                try:
                    audit=r.audit(Budget({'max_work':1000000,'max_ms':3000}))
                    if audit['capabilities']!=len(words) or len({x['capability_id'] for x in rows})!=len(words):raise RuntimeError('Publication lost or duplicated')
                finally:r.close()
                result={'workers':workers,'policy':policy,'verified':len(words),'seconds':elapsed,'retries':sum(x['retries'] for x in rows),'publication_seconds':sum(x['publication_seconds'] for x in rows)}
                results.append(result);print(json.dumps(result),flush=True)
    pathlib.Path(a.out).write_text(json.dumps(results,indent=2)+'\n')
if __name__=='__main__':main()
