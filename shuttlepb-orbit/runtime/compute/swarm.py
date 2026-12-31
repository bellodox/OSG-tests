#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Bounded local batch execution with exact request deduplication and one publisher."""
import argparse
import copy
import json
import multiprocessing
import os
import sys
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from engine import canonical, req, Fault, sha, Budget, check_bundle, capid
from service import Service, head_value

MAX_JOBS=128
MAX_INPUT=1024*1024
TOOLS={'osg_discover','osg_compute','osg_field','osg_interval','osg_cert_check','osg_lean_graph','osg_proof_ledger'}
_WORKER=None

def _init(store):
    global _WORKER
    _WORKER=Service(store,allow_publish=False)

def _execute(job):
    return _WORKER.call(job['name'],job['arguments'])

def publish_batch(registry, results, expected_head, *, budget=None, _pending=None):
    """Atomically publish exact precomputed capabilities at a reviewed HEAD.
    The expensive bundle checks run before the writer transaction. The original
    publication path rechecks resident dependencies under the same CAS transaction.
    Any rejected result rolls back the entire batch.
    """
    head_value(expected_head)
    req(type(results) is list and len(results)<=MAX_JOBS,'Invalid publication batch')
    req(registry.head()==expected_head,'Registry HEAD changed; review and retry','STALE_HEAD')
    prepared={}
    for result in results:
        req(type(result) is dict and 'capability_id' in result and 'bundle' in result and result.get('ok') and result.get('status')=='verified','Only verified discoveries may be published')
        cid=capid(result['capability_id'])
        b=Budget(budget)
        checked=check_bundle(result['bundle'],b)
        target=checked.get(cid)
        req(target is not None and target['body']['kind']!='rotation_family','Only exact capabilities may be batch published')
        if cid not in prepared:prepared[cid]=(target,checked,b,time.perf_counter()-b.start)
    if not prepared:return {}
    publications={};head=expected_head
    try:
        registry.db.execute('BEGIN IMMEDIATE')
        req(registry.head()==head,'Registry HEAD changed; review and retry','STALE_HEAD')
        req(registry.pending() is None,'Native publication pending; reconcile first','PENDING_PUBLICATION')
        for cid,(target,checked,b,active) in prepared.items():
            b.start=time.perf_counter()-active
            p=registry.publish(target,head,b,_restore_transaction=True,_checked=checked)
            head=p['head']
            publications[cid]={'ok':True,'status':'verified','capability_id':cid,'publication':p,'telemetry':b.telemetry()}
        if _pending is not None:
            req(_pending['base_head']==expected_head,'Native authorization base mismatch','STALE_HEAD')
            # Only exact capability records are added by this coordinator.
            # Preflight the native byte limit before committing the local intent.
            seq=0 if expected_head=='ROOT' else registry.db.execute('SELECT seq FROM capability WHERE revision=?',(expected_head,)).fetchone()[0]
            size=_pending['base']['bytes'] if _pending['base'] else 0
            for cid,body in registry.db.execute('SELECT id,body FROM capability WHERE seq>? ORDER BY seq',(seq,)):
                size+=len(canonical({'version':'compute-capability-v2','record':{'id':cid,'body':json.loads(body)},'assets':[]}))+1
            req(size<=64*1024*1024,'Native journal byte limit','SIZE_LIMIT')
            registry.set_pending({**_pending,'target_head':head})
        registry.db.commit()
        return publications
    except BaseException:
        registry.db.rollback()
        raise

def publish_latest(registry, result, *, budget=None):
    """Explicitly permit publication to the latest local revision. The caller
    chooses this policy; the normal reviewed-HEAD CAS API remains unchanged."""
    req(type(result) is dict and 'capability_id' in result and 'bundle' in result and result.get('ok') and result.get('status')=='verified','Only verified discoveries may be published')
    cid=capid(result['capability_id']);b=Budget(budget)
    checked=check_bundle(result['bundle'],b);target=checked.get(cid)
    req(target is not None and target['body']['kind']!='rotation_family','Only exact capabilities may be published')
    active=time.perf_counter()-b.start
    try:
        registry.db.execute('BEGIN IMMEDIATE')
        b.start=time.perf_counter()-active
        p=registry.publish(target,registry.head(),b,_restore_transaction=True,_checked=checked)
        registry.db.commit()
        return {'ok':True,'publication':p,'telemetry':b.telemetry()}
    except BaseException:
        registry.db.rollback();raise

def run_batch(store,jobs,workers=1,*,expected_head=None,_pending=None,publication_budget=None):
    req(type(workers) is int and 1<=workers<=16,'Workers must be 1..16')
    req(type(jobs) is list and 1<=len(jobs)<=MAX_JOBS,'Batch must contain 1..128 jobs')
    req(len(canonical(jobs))<=MAX_INPUT,'Batch input too big','SIZE_LIMIT')
    req(not any(os.environ.get(k) for k in ('OSG_EXACT_CHECKPOINT','OSG_EXACT_CHECKPOINT_KEY','OSG_EXACT_REPLAY_JOURNAL')),
        'Shared checkpoint/replay configuration is not supported in batch workers')
    unique={}; keys=[]
    for job in jobs:
        req(type(job) is dict and set(job)=={'name','arguments'},'Invalid job envelope')
        req(job['name'] in TOOLS and type(job['arguments']) is dict,'Unsupported batch tool')
        a=job['arguments']
        req(not (job['name']=='osg_proof_ledger' and a.get('action')=='append'),'Ledger appends are not allowed in batch workers')
        req(not {'publish','expected_head','model_id'} & a.keys(),'Worker publication and process-local model IDs are not allowed')
        key=canonical(job);unique.setdefault(key,job);keys.append(key)
    if expected_head is not None:head_value(expected_head)
    req(str(store)!=':memory:','Batch requires a local file registry')
    coordinator=Service(store,allow_publish=expected_head is not None)
    try:
        start=coordinator.registry.head()
        if expected_head is not None:req(coordinator.registry.pending() is None,'Native publication pending; reconcile first','PENDING_PUBLICATION')
        req(expected_head is None or start==expected_head,'Registry HEAD changed; review and retry','STALE_HEAD')
        if workers==1:
            computed=[coordinator.call(j['name'],j['arguments']) for j in unique.values()]
        else:
            with ProcessPoolExecutor(max_workers=min(workers,len(unique)),mp_context=multiprocessing.get_context('spawn'),initializer=_init,initargs=(str(store),)) as pool:
                computed=list(pool.map(_execute,unique.values()))
        req(coordinator.registry.head()==start,'Registry changed during batch; review and retry','STALE_HEAD')
        results=dict(zip(unique,computed));publications={};head=start;conflict=False
        if expected_head is not None:
            candidates=[result for key,result in results.items()
                        if unique[key]['name']=='osg_discover' and result.get('ok')
                        and result.get('status')=='verified' and 'bundle' in result]
            try:
                publications=publish_batch(coordinator.registry,candidates,start,budget=publication_budget,_pending=_pending)
                if publications:head=list(publications.values())[-1]['publication']['head']
            except (Fault,sqlite3.Error) as e:
                if isinstance(e,sqlite3.Error):e=Fault('STORE_ERROR','Registry publication transaction failed')
                conflict=e.code=='STALE_HEAD'
                publications={r['capability_id']:{'ok':False,'error':{'code':e.code,'message':e.message}}
                              for r in candidates}
        return {'ok':all(r.get('ok') for r in results.values()) and all(p['ok'] for p in publications.values()),
                'start_head':start,'end_head':head,'observed_head':coordinator.registry.head(),
                'execution_ok':all(r.get('ok') for r in results.values()),
                'verified_jobs':sum(results[k].get('status')=='verified' for k in keys),
                'published_capabilities':sum(p['ok'] for p in publications.values()),
                'requested':len(keys),'executed':len(unique),'duplicates':len(keys)-len(unique),
                'publication_requested':expected_head is not None,'publication_conflict':conflict,'publication_ok':all(p['ok'] for p in publications.values()),'publications':publications,
                'results':[{'request_id':sha(unique[k]),'reused':k in keys[:i],'result':copy.deepcopy(results[k])} for i,k in enumerate(keys)]}
    finally:coordinator.close()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--store',required=True);p.add_argument('--file',required=True)
    p.add_argument('--workers',type=int,default=1);p.add_argument('--expected-head',help='Explicitly authorize exact discovery publication at this HEAD')
    a=p.parse_args()
    try:
        with Path(a.file).open('rb') as f:raw=f.read(MAX_INPUT+1)
        req(len(raw)<=MAX_INPUT,'Batch input too big','SIZE_LIMIT')
        result=run_batch(a.store,json.loads(raw),a.workers,expected_head=a.expected_head)
        print(json.dumps(result,sort_keys=True))
        if not result['ok']:return 1
    except (Fault,ValueError,TypeError,OSError) as e:
        print(json.dumps({'ok':False,'error':str(e)}),file=sys.stderr);return 1
    return 0

if __name__=='__main__':sys.exit(main())
