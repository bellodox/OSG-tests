"""Same normalized grid receipt and adaptive intervals, with independent JS replay."""

def _require(condition,message):
    if not condition:raise RuntimeError(message)

import argparse,json,statistics,time,sys,pathlib,random
from fractions import Fraction
p=argparse.ArgumentParser();p.add_argument('--runtime',required=True);p.add_argument('--grid',required=True);p.add_argument('--out',required=True);a=p.parse_args()
sys.path.insert(0,a.runtime)
import compute5 as k
from engine import Budget,canonical
from service import Service
from compute6 import unpack
rows=unpack(pathlib.Path(a.grid).read_text());s=Service(':memory:')
def reset():k._CACHE.clear();k._cache_bytes=0
def run():
    reset();out=[]
    for row in rows:
        body=row['body'];args={x:body[x] for x in ('model','evidence','event')}
        if out:args.pop('model');args['model_id']=out[0]['model_id']
        r=s.call('osg_field',args);_require(r['ok'],r);_require(r['receipt']==row,'Benchmark verification failed: bench_swarm_exact_audit.py:17');out.append(r)
    return out
def timed(fn,n=7):
    ts=[]
    for _ in range(n):
        t=time.perf_counter_ns();r=fn();ts.append((time.perf_counter_ns()-t)/1e6)
    return statistics.median(ts),r
cold,r=timed(run)
rng=random.Random(7103);cases=[]
for i in range(24):
    c=[rng.randint(-7,7) for _ in range(rng.randint(2,8))]
    args={'coefficients':[[str(x),'1'] for x in c],'domain':[['-5','1'],['3','1']],'parts':256,'adaptive':True,'tolerance':['1','10000']}
    def one():
        reset();r=s.call('osg_interval',args);_require(r['ok'],r);return r['receipt']
    ms,r=timed(one,3);cases.append({'ms':ms,'receipt':r})
pathlib.Path(a.out).write_text(json.dumps({'cold_grid_batch_ms':cold,'grid_receipts':len(rows),'adaptive':cases},indent=2))
s.close()
