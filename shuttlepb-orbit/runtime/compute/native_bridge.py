#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Explicit, offline exchange between the active runtime and native OSG runs.
OSG owns committed snapshots; a SQLite registry is an execution checkout.
No network calls, implicit publication, or modification of an existing checkout.
"""
import argparse
import base64
import hashlib
import json
import os
import shutil
import sys
import subprocess
import tempfile
from pathlib import Path
from engine import Budget, canonical, sha, req, Fault, capid
from service import Registry

VERSION='compute-capability-v2'
MAX_FILE=64*1024*1024
MAX_RECORDS=512

ROOT=Path(__file__).resolve().parent

def verify_portable(file,mode='capabilities'):
    result=subprocess.run(['node',str(ROOT/'verify-portable.mjs'),mode,str(file)],capture_output=True,text=True,timeout=120)
    req(result.returncode==0,'Independent portable verifier rejected journal','VERIFY_FAILED')
    value=json.loads(result.stdout);req(value.get('ok') is True,'Invalid verifier response','VERIFY_FAILED');return value

def budget():return Budget({'max_work':30_000_000,'max_ms':10000})
def descriptors(rec):
    if rec['body']['kind']!='rotation_family':return []
    d=rec['body']['data']
    return [x for x in (d['basis'],d['response']) if x is not None]+[x['asset'] for x in d['checkpoints']]+[x['response'] for x in d['components']]

def export_journal(store,out):
    store=Path(store);out=Path(out)
    req(store.is_file() and not store.is_symlink(),'Existing registry required','STORE_ERROR')
    req(not out.exists(),'Output already exists','STORE_ERROR')
    r=Registry(store)
    try:
        r.db.execute('BEGIN')
        audit=r.audit(budget(),_in_transaction=True)
        req(1<=r.count()<=MAX_RECORDS,'Portable journal supports 1..512 capabilities','SIZE_LIMIT')
        emitted=set();size=0;rows=0
        # Stage a complete file before exclusive publication. Keep the final
        # name absent until the complete snapshot has been written and synced.
        fd,tmp=tempfile.mkstemp(prefix='.compute-export-',dir=out.parent)
        try:
            with os.fdopen(fd,'wb') as f:
                for cap,body in r.db.execute('SELECT id,body FROM capability ORDER BY seq'):
                    rec={'id':cap,'body':json.loads(body)};assets=[]
                    for d in sorted(descriptors(rec),key=lambda d:d['digest']):
                        h=d['digest']
                        if h in emitted:continue
                        raw=r.assets.read(d).tobytes();assets.append({'digest':h,'base64':base64.b64encode(raw).decode('ascii')});emitted.add(h)
                    line=(canonical({'version':VERSION,'record':rec,'assets':assets})+'\n').encode('ascii')
                    size+=len(line);req(size<=MAX_FILE,'Portable journal exceeds native 64 MiB limit','SIZE_LIMIT');f.write(line);rows+=1
                f.flush();os.fsync(f.fileno())
            verify_portable(tmp)
            # Hard link is an atomic, exclusive publication on local filesystems.
            os.link(tmp,out)
        finally:os.unlink(tmp)
        r.db.commit();return {'capabilities':rows,'assets':len(emitted),'bytes':size,'head':audit['head']}
    finally:r.close()

def restore_journal(file,out):
    file=Path(file);out=Path(out)
    req(file.is_file() and file.stat().st_size<=MAX_FILE,'Unreadable or oversized journal','SIZE_LIMIT')
    req(not out.exists(),'Restore destination must not exist','STORE_ERROR')
    stage=Path(tempfile.mkdtemp(prefix='.compute-restore-',dir=out.parent));r=None
    try:
        # Copy a bounded immutable snapshot; the verified bytes are the parsed bytes.
        with file.open('rb') as source:raw_bytes=source.read(MAX_FILE+1)
        req(len(raw_bytes)<=MAX_FILE,'Portable journal exceeds native size limit','SIZE_LIMIT')
        checked=stage/'input.jsonl';checked.write_bytes(raw_bytes);verify_portable(checked)
        r=Registry(stage/'registry.sqlite');seen_assets=set();ref_assets=set();rows=0
        r.db.execute('BEGIN IMMEDIATE')
        with checked.open('rb') as f:
            for raw in f:
                rows+=1;req(rows<=MAX_RECORDS and raw.endswith(b'\n'),'Invalid journal line count/encoding','SIZE_LIMIT')
                row=json.loads(raw.decode('ascii'));req((canonical(row)+'\n').encode('ascii')==raw,'Noncanonical journal','VERIFY_FAILED')
                req(type(row) is dict and set(row)=={'version','record','assets'} and row['version']==VERSION,'Unknown portable record','VERIFY_FAILED')
                rec=row['record'];r.assets.begin();req(type(row['assets']) is list and len(row['assets'])<=50,'Bad asset list','SIZE_LIMIT')
                for asset in row['assets']:
                    req(type(asset) is dict and set(asset)=={'digest','base64'},'Bad asset entry');h=capid(asset['digest']);req(h not in seen_assets,'Repeated asset','VERIFY_FAILED')
                    data=base64.b64decode(asset['base64'],validate=True);req(0<len(data)<=8*1024*1024 and len(data)%8==0 and base64.b64encode(data).decode('ascii')==asset['base64'] and hashlib.sha256(data).hexdigest()==h,'Asset digest or encoding mismatch','VERIFY_FAILED');seen_assets.add(h);r.assets.staged[h]=data
                for d in descriptors(rec):ref_assets.add(d['digest'])
                # Exact semantics and all numeric manifests/assets checked by the
                # original registry publication path. Native verifier adds probes.
                req(all(h in ref_assets for h in r.assets.staged),'Unreferenced asset','VERIFY_FAILED')
                p=r.publish(rec,r.head(),budget(),_restore_transaction=True);req(not p['idempotent'],'Repeated capability','VERIFY_FAILED')
                r.assets.begin()
        req(rows>0 and ref_assets==seen_assets,'Incomplete journal assets','VERIFY_FAILED')
        r.db.commit()
        audit=r.audit(budget());r.db.execute('PRAGMA wal_checkpoint(TRUNCATE)');r.close();r=None;checked.unlink()
        # No overwrite: require a fresh destination. As with existing OSG
        # restore, exclusive local operator access is required during publication.
        req(not out.exists(),'Restore destination appeared','STORE_ERROR');os.rename(stage,out)
        return {'capabilities':rows,'assets':len(seen_assets),'head':audit['head'],'store':str(out/'registry.sqlite')}
    finally:
        if r:r.close()
        if stage.exists():shutil.rmtree(stage)

def proof_journal(file,out):
    out=Path(out);req(not out.exists(),'Output already exists','STORE_ERROR')
    with Path(file).open('rb') as source:raw=source.read(MAX_FILE+1)
    req(len(raw)<=MAX_FILE,'Oversized proof','SIZE_LIMIT');proof=json.loads(raw)
    data=(canonical(proof)+'\n').encode('ascii');req(len(data)<=MAX_FILE,'Oversized proof','SIZE_LIMIT')
    fd,tmp=tempfile.mkstemp(prefix='.compute-proof-',dir=out.parent)
    try:
        with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        verified=verify_portable(tmp,'exact' if proof.get('version') in ('compute-exact-v5','compute-exact-v6') else 'proofs');os.link(tmp,out);return verified
    finally:os.unlink(tmp)

def native_call(workspace,action,name,*extra):
    cli=ROOT.parent.parent/'dist/cli/src/public.js'
    req(cli.is_file(),'Build native OSG first (npm ci, npm run build)','STORE_ERROR')
    result=subprocess.run(['node',str(cli),'compute',action,'--name',name,'--workspace',str(Path(workspace).resolve()),*extra,'--json'],capture_output=True,text=True,timeout=130)
    try:reply=json.loads(result.stdout)
    except ValueError:raise Fault('STORE_ERROR','Native CLI did not return a result')
    req(result.returncode==0 and reply.get('ok') is True, 'Native CLI rejected operation: '+str((reply.get('error') or {}).get('code','STORE_ERROR')),(reply.get('error') or {}).get('code','STORE_ERROR'));return reply

def checkout(workspace,name,out):
    # Native export independently verifies the selected run before hydration.
    with tempfile.TemporaryDirectory(prefix='osg-compute-checkout-') as tmp:
        target=Path(tmp)/'native-export';reply=native_call(workspace,'export',name,'--out',str(target));file=target/'capabilities.jsonl'
        req(file.is_file(),'Selected run is not a capability journal','INVALID_INPUT');return {**restore_journal(file,out),'native_graph_commit':reply.get('graphCommitId')}

def publish(workspace,name,store):
    # Native import is an explicit append-only CAS publication, not a merge.
    with tempfile.TemporaryDirectory(prefix='osg-compute-publish-') as tmp:
        file=Path(tmp)/'capabilities.jsonl';export_journal(store,file);reply=native_call(workspace,'import',name,'--file',str(file));return {'native_graph_commit':reply.get('graphCommitId'),'native':reply.get('data')}

def converge(workspace,name,incoming):
    # Use the committed run as the authoritative prefix. If another writer
    # advances it incompatibly, native import refuses; caller must retry.
    from convergence import merge_journals
    with tempfile.TemporaryDirectory(prefix='osg-compute-converge-') as tmp:
        stage=Path(tmp)
        native_call(workspace,'export',name,'--out',str(stage/'base'))
        base=stage/'base'/'capabilities.jsonl'
        req(base.is_file(),'Selected run is not a capability journal','INVALID_INPUT')
        merged=stage/'merged.jsonl'
        result=merge_journals(base,incoming,merged)
        # Even a no-op goes through native admission, which pins integrity.
        reply=native_call(workspace,'import',name,'--file',str(merged))
        return {**result,'native_graph_commit':reply.get('graphCommitId'),'native':reply.get('data')}


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    e=sub.add_parser('export');e.add_argument('--store',required=True);e.add_argument('--out',required=True)
    e=sub.add_parser('restore');e.add_argument('--file',required=True);e.add_argument('--out',required=True)
    q=sub.add_parser('proof');q.add_argument('--file',required=True);q.add_argument('--out',required=True)
    c=sub.add_parser('checkout');c.add_argument('--workspace',required=True);c.add_argument('--name',required=True);c.add_argument('--out',required=True)
    w=sub.add_parser('publish');w.add_argument('--workspace',required=True);w.add_argument('--name',required=True);w.add_argument('--store',required=True)
    m=sub.add_parser('merge',help='Offline verified union retaining the exact base prefix');m.add_argument('--base',required=True);m.add_argument('--incoming',nargs='+',required=True);m.add_argument('--out',required=True)
    g=sub.add_parser('converge',help='Explicitly merge into an existing native compute run');g.add_argument('--workspace',required=True);g.add_argument('--name',required=True);g.add_argument('--incoming',nargs='+',required=True)
    f=sub.add_parser('find',help='Find verified capability metadata in portable journals');f.add_argument('--file',nargs='+',required=True);f.add_argument('--kind',choices=['transition','recurrence','program','rotation_family']);f.add_argument('--model-hash');f.add_argument('--domain')
    for action in ('delta','apply-delta'):
        d=sub.add_parser(action);d.add_argument('--base',required=True);d.add_argument('--file',required=True);d.add_argument('--out',required=True)
    q=sub.add_parser('publish-file');q.add_argument('--workspace',required=True);q.add_argument('--name',required=True);q.add_argument('--file',required=True)
    a=p.parse_args()
    try:
        if a.action=='export':result=export_journal(a.store,a.out)
        elif a.action=='restore':result=restore_journal(a.file,a.out)
        elif a.action=='proof':result=proof_journal(a.file,a.out)
        elif a.action=='checkout':result=checkout(a.workspace,a.name,a.out)
        elif a.action=='publish':result=publish(a.workspace,a.name,a.store)
        elif a.action=='merge':
            from convergence import merge_journals
            result=merge_journals(a.base,a.incoming,a.out)
        elif a.action=='converge':result=converge(a.workspace,a.name,a.incoming)
        elif a.action in ('delta','apply-delta'):
            from journal_delta import create_delta,apply_delta
            result=(create_delta if a.action=='delta' else apply_delta)(a.base,a.file,a.out)
        elif a.action=='publish-file':
            reply=native_call(a.workspace,'import',a.name,'--file',str(Path(a.file).resolve()))
            result={'native_graph_commit':reply.get('graphCommitId'),'native':reply.get('data')}
        else:
            from convergence import find_journals
            if a.model_hash:capid(a.model_hash)
            result=find_journals(a.file,kind=a.kind,model_hash=a.model_hash,domain=a.domain)
        print(json.dumps({'ok':True,**result},sort_keys=True))
    except (Fault,ValueError,TypeError,KeyError,OSError,subprocess.TimeoutExpired) as exc:
        print(json.dumps({'ok':False,'error':str(exc)},sort_keys=True),file=sys.stderr);sys.exit(1)
if __name__=='__main__':main()
