"""Deterministic duplicate workload, publication and append transport evidence."""

def _require(condition,message):
    if not condition:raise RuntimeError(message)

import json
import random
import sys
import tempfile
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from engine import Budget,ID,OPS,evaluate
from service import Service
from swarm import run_batch
from native_bridge import export_journal
from journal_delta import create_delta,apply_delta

def elapsed(fn):
    t=time.perf_counter();r=fn();return time.perf_counter()-t,r

def main():
    rng=random.Random(7120)
    jobs=[]
    while len(jobs)<32:
        word=rng.choices(list(OPS),k=5)
        job={'name':'osg_discover','arguments':{'problem':{'kind':'program','left':list(ID),'right':list(evaluate(word,Budget())),'proposal_word':word}}}
        if job not in jobs:jobs.append(job)
    repeated=jobs[:16]*8
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);store=root/'store.sqlite';s=Service(store)
        serial_time,serial=elapsed(lambda:[s.call(j['name'],j['arguments']) for j in repeated]);s.close()
        batch_time,batch=elapsed(lambda:run_batch(store,repeated))
        _require(all(a['bundle']==b['result']['bundle'] for a,b in zip(serial,batch['results'])),'Benchmark verification failed: bench_compute7.py:30')
        parallel_time,parallel=elapsed(lambda:run_batch(store,repeated,4))
        _require(all(a['bundle']==b['result']['bundle'] for a,b in zip(serial,parallel['results'])),'Benchmark verification failed: bench_compute7.py:32')
        pub_time,pub=elapsed(lambda:run_batch(store,jobs[:31],4,expected_head='ROOT'))
        _require(all(p['ok'] for p in pub['publications'].values()),'Benchmark verification failed: bench_compute7.py:34')
        a=root/'base.jsonl';b=root/'target.jsonl';d=root/'delta';c=root/'copy.jsonl'
        export_journal(store,a);run_batch(store,jobs[31:],expected_head=pub['end_head']);export_journal(store,b)
        create_time,delta=elapsed(lambda:create_delta(a,b,d));apply_time,_=elapsed(lambda:apply_delta(a,d,c));_require(b.read_bytes()==c.read_bytes(),'Benchmark verification failed: bench_compute7.py:37')
        print(json.dumps({'seed':7120,'requested':128,'executed':batch['executed'],'receipt_bundles_identical':128,
            'serial_seconds':serial_time,'deduplicated_seconds':batch_time,'deduplicated_four_workers_seconds':parallel_time,
            'publication_seconds':pub_time,'published_capabilities':len(pub['publications']),
            'delta_create_seconds':create_time,'delta_apply_seconds':apply_time,**delta},indent=2))
if __name__=='__main__':main()
