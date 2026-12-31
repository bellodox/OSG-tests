
def _require(condition,message):
    if not condition:raise RuntimeError(message)

import sys, pathlib, json, time, statistics, tempfile, os, math, argparse
from fractions import Fraction
import numpy as np
parser=argparse.ArgumentParser();parser.add_argument('--grid',required=True);parser.add_argument('--out',required=True);args=parser.parse_args();P=pathlib.Path(args.out);P.mkdir(parents=True,exist_ok=False)
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
from engine import Budget,canonical
from service import Service
import compute5 as k
from compute6 import Checkpoint,pack,unpack,load_journal,Discovery
def reset():k._CACHE.clear();k._cache_bytes=0
def measure(fn,n=5):
    a=[]
    for _ in range(n):
        t=time.perf_counter_ns();r=fn();a.append((time.perf_counter_ns()-t)/1e6)
    return round(statistics.median(a),4),r
t=iter(pathlib.Path(args.grid).read_text().split());_require(next(t)=='MARKOV','Benchmark verification failed: bench_compute6.py:16');n=int(next(t));_require(all(int(next(t))==2 for _ in range(n)),'Benchmark verification failed: bench_compute6.py:16');m=int(next(t))
scope=[[f'x{next(t)}' for _ in range(int(next(t)))][::-1] for _ in range(m)];factors=[]
for sc in scope:
    w=[Fraction(next(t)) for _ in range(int(next(t)))];factors.append({'scope':sc,'weights':[[str(x.numerator),str(x.denominator)] for x in w]})
model={'variables':[f'x{i}' for i in range(n)],'factors':factors}
s=Service(':memory:')
def run(a):
    r=s.call('osg_field',a);_require(r['ok'],r);return r
def cold():
    reset();return [run({'model':model,'event':{f'x{i}':1}}) for i in range(n)]
def isolated():
    r=[]
    for i in range(n):reset();r.append(run({'model':model,'event':{f'x{i}':1}}))
    return r
def warm():return [run({'model':model,'event':{f'x{i}':1}}) for i in range(n)]
tc,rc=measure(isolated);tb,r=measure(cold);tw,rw=measure(warm)
mid=r[0]['model_id']
def refs():return [run({'model_id':mid,'event':{f'x{i}':1}}) for i in range(n)]
tr,rr=measure(refs)
def cold_ref():
    reset();first=run({'model':model,'event':{'x0':1}});return [first]+[run({'model_id':first['model_id'],'event':{f'x{i}':1}}) for i in range(1,n)]
tcr,rcr=measure(cold_ref)
_require([a['receipt'] for a in r]==[a['receipt'] for a in rr],'Benchmark verification failed: bench_compute6.py:38')
# Independent exact full-joint arithmetic over the original rational factors.
vs=model['variables'];states=np.arange(1<<len(vs));weights=np.ones(len(states),dtype=object)
for f in factors:
    values=[Fraction(int(x),int(y)) for x,y in f['weights']]
    scale=math.lcm(*(x.denominator for x in values));table=[int(x*scale) for x in values]
    idx=sum(((states>>vs.index(v))&1)<<j for j,v in enumerate(f['scope']))
    weights*=np.array(table,dtype=object)[idx]
z=sum(weights)
_require(all(Fraction(*map(int,q['receipt']['body']['probability']))==Fraction(sum(weights[((states>>i)&1)==1]),z) for i,q in enumerate(r)),'Benchmark verification failed: bench_compute6.py:47')
receipts=[x['receipt'] for x in r];raw=''.join(canonical(x)+'\n' for x in receipts);compact=pack(receipts)
_require(unpack(compact)==receipts,'Benchmark verification failed: bench_compute6.py:49')
(P/'grid-exact.jsonl').write_text(raw);(P/'grid-compact.jsonl').write_text(compact)
with tempfile.TemporaryDirectory() as d:
    key=pathlib.Path(d)/'key';key.write_bytes(os.urandom(32));key.chmod(0o600);cp=Checkpoint(pathlib.Path(d)/'checkpoint',key)
    ts,_=measure(lambda:cp.save(s.exact_index));size=cp.path.stat().st_size
    def restore():
        reset();return cp.restore(s.exact_index)
    tl,entries=measure(restore)
    def replay():
        reset();return load_journal(P/'grid-compact.jsonl',Budget({'max_ms':10000}),Discovery())
    tp,count=measure(replay)
    restore();ta,_=measure(refs)
intervals=[]
for c,d in [([-6,1,1],[-5,0]),([0,1,0,1],[0,2]),([0,24,0,60],[0,2])]:
    a={'coefficients':[[str(x),'1'] for x in c],'domain':[[str(x),'1'] for x in d],'parts':256}
    def interval(adaptive):
        reset();r=s.call('osg_interval',{**a,**({'adaptive':True,'tolerance':['1','100']} if adaptive else {})});_require(r['ok'],r);return r
    tu,u=measure(lambda:interval(False));tv,v=measure(lambda:interval(True));intervals.append({'coefficients':c,'uniform_ms':tu,'adaptive_ms':tv,'uniform_cells':256,'adaptive_cells':len(v['receipt']['body']['leaves']),'uniform_bounds':u['receipt']['body']['bounds'],'adaptive_bounds':v['receipt']['body']['bounds'],'uniform_work':u['telemetry']['work_units'],'adaptive_work':v['telemetry']['work_units']})
def work(r):return sum(x['telemetry']['work_units'] for x in r)
res={'grid':{'exact_marginals':n,'original_factors':m,'normalized_factors':len(receipts[0]['body']['model']['factors']),'cold_each_ms':tc,'cold_batch_ms':tb,'cold_first_then_refs_ms':tcr,'cold_first_then_refs_work':work(rcr),'warm_full_input_ms':tw,'warm_model_ref_ms':tr,'work_cold_each':work(rc),'work_cold_batch':work(r),'work_warm':work(rw),'work_ref':work(rr),'journal_bytes':len(raw),'compact_bytes':len(compact),'checkpoint_bytes':size,'checkpoint_write_ms':ts,'checkpoint_restore_ms':tl,'checkpoint_entries':entries,'journal_replay_ms':tp,'replayed':count,'after_checkpoint_warm_ref_ms':ta},'intervals':intervals}
(P/'compare-results.json').write_text(json.dumps(res,indent=2));print(json.dumps(res,indent=2));s.close()
