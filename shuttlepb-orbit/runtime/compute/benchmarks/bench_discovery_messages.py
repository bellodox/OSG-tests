#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Independent process discovery, verified journal publication, agent replacement and message retry."""

def _require(condition,message):
    if not condition:raise RuntimeError(message)

import argparse, concurrent.futures, hashlib, json, os, random, subprocess, sys, tempfile, time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from swarm import run_batch
from native_bridge import export_journal, checkout
from native_session import NativeSession
from contextlib import ExitStack
from service import Service

OPS={'xor1':lambda x:x^1,'xor5':lambda x:x^5,'add2':lambda x:(x+2)%32,'sub2':lambda x:(x-2)%32,
     'rol':lambda x:((x<<1)|(x>>4))&31,'ror':lambda x:(x>>1)|((x&1)<<4),
     'tof':lambda x:x^(4 if (x&3)==3 else 0),'swap':lambda x:(x&~3)|((x&1)<<1)|((x&2)>>1)}
def evaluate(word):
    out=list(range(32))
    for op in word: out=[OPS[op](x) for x in out]
    return out
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def cli(workspace,*args,allow_fail=False):
    p=subprocess.run(['node',str(ROOT.parents[1]/'dist/cli/src/public.js'),*args,'--workspace',str(workspace),'--json'],capture_output=True,text=True,timeout=130)
    out=json.loads(p.stdout)
    if not allow_fail:_require(p.returncode==0 and out['ok'],out)
    return out

def ack_worker(workspace,journal,actor,wave,ctx):
    # A fresh process receives at the latest verified head; checks native run and bytes independently.
    r=cli(workspace,'msg','receive','--context',ctx,'--codebook-actor','coordinator')['data']
    msg=next(v for v in r['records'] if v['actor']=='coordinator' and v['seq']==wave+1)
    _require(msg['known'] and msg['verb']=='publish' and msg['fields'][0]==digest(journal),'Benchmark verification failed: bench_discovery_messages.py:32')
    _require(int(msg['fields'][1])==journal.stat().st_size,'Benchmark verification failed: bench_discovery_messages.py:33')
    cli(workspace,'compute','verify','--name','discovery')
    f=journal.parent/f'{actor}-{wave}.txt';f.write_text('m1|ack|'+msg['fields'][0]+'\n')
    args=('msg','send','--context',ctx,'--actor',actor,'--codebook-actor','coordinator','--file',str(f),'--send-key',f'ack-{wave}','--answers',msg['elementId']+'='+msg['version'])
    errors=[]
    for i in range(12):
        out=cli(workspace,*args,allow_fail=True)
        if out['ok']:break
        errors.append(out['error']['code'])
        if out['error']['code'] not in ('ACTIVITY_BUSY','ACTIVITY_CONFLICT','STALE_HEAD','STORAGE_UNAVAILABLE','INVALID_DELTA'):raise AssertionError(out)
        time.sleep(.05*(i+1))
    else:raise AssertionError(errors)
    # The second CLI process loses all memory of the first call.
    again=cli(workspace,*args)['data']['batches']
    _require(all(v['idempotent'] for v in again),'Benchmark verification failed: bench_discovery_messages.py:47')
    _require([v['version'] for v in again]==[v['version'] for v in out['data']['batches']],'Benchmark verification failed: bench_discovery_messages.py:48')
    return {'actor':actor,'retries':errors,'version':again[0]['version']}

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--retained-native',action='store_true');args=parser.parse_args()
    out=[];rng=random.Random(7103)
    with tempfile.TemporaryDirectory(prefix='discovery-msg-') as td, ExitStack() as stack:
        root=Path(td);graph=root/'workspace';graph.mkdir();db=root/'registry.sqlite'
        cli(graph,'init')
        for verb,types,template in [('publish','h,i,i','published journal {0} ({1} bytes, {2} capabilities)'),('ack','h','ack {0}')]:
            cli(graph,'msg','define','--context','swarm','--actor','coordinator','--verb',verb,'--types',types,'--template',template)
        session=stack.enter_context(NativeSession(graph,'discovery')) if args.retained_native else None
        head='ROOT';cursor={};since=None
        base=[rng.choices(list(OPS),k=5) for _ in range(8)]
        pairs=[base[i]+base[(i+1)%8] for i in range(8)]
        waves=[base,pairs,[pairs[i]+base[(i+2)%8] for i in range(8)]]
        for n,words in enumerate(waves):
            t=time.perf_counter()
            targets=[evaluate(w) for w in words]
            jobs=[{'name':'osg_discover','arguments':{'problem':{'kind':'program','left':list(range(32)),'right':v},'budget':{'max_work':5000000,'max_ms':10000}}} for v in targets]
            batch=(session.run_batch(db,jobs,4,expected_head=head) if session else run_batch(db,jobs,4,expected_head=head))
            _require(all(p['ok'] for p in batch['publications'].values()) and not batch['publication_conflict'],'Benchmark verification failed: bench_discovery_messages.py:69')
            for target,item in zip(targets,batch['results']):
                r=item['result'];_require(r['ok'] and r['status']=='verified',r)
                word=next(c['body']['data']['word'] for c in r['bundle']['capabilities'] if c['id']==r['capability_id'])
                _require(evaluate(word)==target,'Benchmark verification failed: bench_discovery_messages.py:73')
            print(f'wave {n}: {len(words)} verified',file=sys.stderr,flush=True)
            compute_ms=(time.perf_counter()-t)*1000;head=batch['end_head'];journal=root/f'wave-{n}.jsonl'
            meta=export_journal(db,journal)
            if session:
                receipt=batch['native_sync']
                _require(receipt and receipt['journal_sha256']==digest(journal) and receipt['bytes']==journal.stat().st_size,'Benchmark verification failed: bench_discovery_messages.py:79')
                reexport=journal
            else:
                cli(graph,'compute','import','--name','discovery','--file',str(journal))
                checkout_dir=root/f'checkout-{n}';checkout(graph,'discovery',checkout_dir);db=checkout_dir/'registry.sqlite'
                reexport=root/f'verified-{n}.jsonl';export_journal(db,reexport)
                _require(journal.read_bytes()==reexport.read_bytes(),'Benchmark verification failed: bench_discovery_messages.py:85')
            # Count canonical capability records (journal metadata reports count under versions).
            count=meta['capabilities']
            f=root/f'publish-{n}.txt';f.write_text(f'm1|publish|{digest(journal)}|{journal.stat().st_size}|{count}\n')
            cli(graph,'msg','send','--context','swarm','--actor','coordinator','--file',str(f),'--send-key',f'wave-{n}')
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                receipts=list(pool.map(lambda i:ack_worker(graph,reexport,f'worker-{i}',n,'swarm'),range(4)))
            extra=['--since-head',since,'--cursor',','.join(f'{a}:{s}' for a,s in cursor.items())] if since else []
            read=cli(graph,'msg','receive','--context','swarm','--codebook-actor','coordinator',*extra)['data']
            _require(len(read['records'])==5 and all(v['known'] and not v['gap'] for v in read['records']),read)
            cursor=read['cursor'];since=read['head'];cli(graph,'verify')
            out.append({'wave':n,'verified_discoveries':len(words),'compute_and_local_publish_ms':compute_ms,'journal_bytes':journal.stat().st_size,'journal_sha256':digest(journal),'native_receipt_verified':True,'exact_native_roundtrip':not bool(session),**({'sync_receipt':receipt} if session else {}),'fresh_worker_receipts':receipts,'new_messages':len(read['records']),'cursor':cursor,'total_ms':(time.perf_counter()-t)*1000})
        if session:
            _require(session.verify()['verified'],'Benchmark verification failed: bench_discovery_messages.py:98')
            final=checkout(graph,'discovery',root/'cold-final')
            export_journal(final['store'],root/'cold-final.jsonl')
            _require((root/'cold-final.jsonl').read_bytes()==journal.read_bytes(),'Benchmark verification failed: bench_discovery_messages.py:101')
    print(json.dumps({'retained_native':args.retained_native,'final_cold_roundtrip':True,'seed':7103,'workers':4,'max_work_per_job':5000000,'waves':out,'verified_discoveries':sum(w['verified_discoveries'] for w in out),'verified_messages':sum(w['new_messages'] for w in out)},indent=2))
if __name__=='__main__':main()
