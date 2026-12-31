#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verified incremental publication over a bounded, local native child session.

The retained registry is an execution checkout, not an alternative authority.
A successful sync binds its audited revision to the exact native journal digest
and graph commit. Fresh or independently moved peers still use native checkout.
"""
import hashlib
import json
import subprocess
import tempfile
import threading
import time
import uuid
import re
from pathlib import Path

from engine import canonical, req, Fault
from native_bridge import ROOT, VERSION, MAX_FILE, MAX_RECORDS, budget, descriptors, export_journal, native_call, restore_journal
from service import Registry
import base64

class NativeSession:
    def __init__(self, workspace, name):
        self.workspace = Path(workspace).resolve()
        self.name = name
        self.base = None
        self.head = 'ROOT'
        self.count = 0
        self.assets = set()
        self.digest = hashlib.sha256()
        self.process = None
        self.failed = False
        self._lock = threading.Lock()
        self._replies = None
        self._verified_prefix={}
        self._audit_waves=0

    def __enter__(self):
        req(self.process is None and not self.failed, 'Session already open or failed', 'STORE_ERROR')
        cli = ROOT.parent.parent/'dist/cli/src/index.js'
        req(cli.is_file(), 'Build native OSG first', 'STORE_ERROR')
        self._replies = tempfile.TemporaryDirectory(prefix='osg-native-ipc-')
        try:
            self.process = subprocess.Popen(
                ['node', str(cli), 'compute-session', '--workspace', str(self.workspace), '--reply-dir', self._replies.name],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                text=True, encoding='utf-8', bufsize=1)
        except BaseException:
            self._replies.cleanup();self._replies=None
            raise
        return self

    def close(self):
        if self.process is None:return
        try:
            try:self.process.stdin.close()
            except OSError:pass
            try:self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill();self.process.wait()
        finally:
            self.process = None
            self._replies.cleanup(); self._replies = None

    def __exit__(self, *_):
        self.close()

    def _call(self, request):
        with self._lock:
            req(self.process is not None and not self.failed,'Native session unavailable; reconcile with native checkout','STORE_ERROR')
            request_id=uuid.uuid4().hex
            path=Path(self._replies.name)/(request_id+'.json')
            try:
                frame=json.dumps({**request,'request_id':request_id},ensure_ascii=True)+'\n'
                req(len(frame)<=16384,'Native request exceeds frame limit','SIZE_LIMIT')
                self.process.stdin.write(frame);self.process.stdin.flush()
                deadline=time.monotonic()+130
                while not path.is_file():
                    req(self.process.poll() is None,'Native session terminated','STORE_ERROR')
                    if time.monotonic()>deadline:
                        self.process.kill();self.process.wait()
                        raise Fault('STORE_ERROR','Native session acknowledgement timed out')
                    time.sleep(.005)
                with path.open('rb') as f:raw=f.read(65537)
                req(len(raw)<=65536,'Native reply exceeds frame limit','VERIFY_FAILED')
                reply=json.loads(raw)
                req(type(reply) is dict and reply.get('request_id')==request_id and reply.get('action')==request['action'],
                    'Mismatched native acknowledgement','VERIFY_FAILED')
                if reply.get('ok') is not True:
                    error=reply.get('error',{});code=error.get('code','STORE_ERROR')
                    raise Fault(code,'Native session rejected operation: '+str(code))
                data=reply.get('data')
                req(type(data) is dict,'Invalid native response','VERIFY_FAILED')
                if request['action']=='sync':
                    req(data.get('name')==self.name and data.get('format')=='capability-journal'
                        and data.get('journal')==request['target'] and type(data.get('noop')) is bool
                        and isinstance(data.get('commitId'),str) and re.fullmatch(r'c[0-9a-f]{64}',data['commitId'])
                        and type(data.get('counts')) is dict and type(data['counts'].get('entries')) is int
                        and 1<=data['counts']['entries']<=MAX_RECORDS,
                        'Unexpected native sync receipt','VERIFY_FAILED')
                elif request['action']=='verify':
                    req(data.get('verified') is True and type(data.get('runs')) is list
                        and len(data['runs'])==1 and data['runs'][0].get('name')==self.name
                        and isinstance(data.get('graphCommitId'),str) and re.fullmatch(r'c[0-9a-f]{64}',data['graphCommitId']),
                        'Invalid verification receipt','VERIFY_FAILED')
                    if self.base is not None:
                        req(data['runs'][0].get('journal')==self.base,
                            'Native run advanced beyond the acknowledged revision','STALE_HEAD')
                return data
            except BaseException:
                self.failed=True
                raise
            finally:path.unlink(missing_ok=True)

    def _binding(self):
        return {'workspace':str(self.workspace),'name':self.name,'base_head':self.head,'base':self.base}

    def _adopt(self, raw, head):
        self.digest=hashlib.sha256(raw)
        self.base={'sha256':self.digest.hexdigest(),'bytes':len(raw)} if raw else None
        self.head=head;self.count=len(raw.splitlines())
        self.assets={a['digest'] for line in raw.splitlines() for a in json.loads(line)['assets']}

    def resume(self, store):
        """Recover exactly an authorized pending batch, or catch up a strict local prefix.
        A divergent or unauthorized ahead checkout must be reviewed explicitly.
        """
        req(self.process is not None and not self.failed and self.base is None,
            'Resume requires a fresh open session','STORE_ERROR')
        store=Path(store);Registry(store).close()
        try:
            with tempfile.TemporaryDirectory(prefix='osg-native-resume-') as tmp:
                p=Path(tmp);native_raw=b'';native_commit=None
                try:
                    reply=native_call(self.workspace,'export',self.name,'--out',str(p/'native'))
                    native=p/'native'/'capabilities.jsonl'
                    req(native.is_file(),'Run is not a capability journal','INVALID_INPUT')
                    native_raw=native.read_bytes();native_commit=reply.get('graphCommitId')
                except Fault as e:
                    if e.code!='COMMIT_NOT_FOUND':raise
                r=Registry(store)
                try:
                    pending=r.pending();local_head=r.head()
                    if r.count():
                        meta=export_journal(store,p/'local.jsonl');local_raw=(p/'local.jsonl').read_bytes()
                        req(meta['head']==local_head,'Checkout changed during resume','STALE_HEAD')
                    else:local_raw=b''
                    if pending:
                        req(pending.get('workspace')==str(self.workspace) and pending.get('name')==self.name
                            and pending.get('target_head')==local_head,'Pending publication binding mismatch','STALE_HEAD')
                        base=pending['base'];base_bytes=base['bytes'] if base else 0
                        raw_base=local_raw[:base_bytes]
                        req((not base and not raw_base) or hashlib.sha256(raw_base).hexdigest()==base['sha256'],
                            'Pending base digest mismatch','VERIFY_FAILED')
                        if local_raw and native_raw.startswith(local_raw):
                            r.db.execute('BEGIN IMMEDIATE')
                            req(r.head()==local_head and r.pending()==pending,'Pending state advanced','STALE_HEAD')
                            r.set_pending(None);r.db.commit();pending=None
                        elif native_raw==raw_base:
                            self._adopt(raw_base,pending['base_head'])
                            return self.sync_registry(store,expected_head=local_head)
                        else:raise Fault('STALE_HEAD','Pending publication conflicts with native journal')
                    if native_raw==local_raw:
                        self._adopt(local_raw,local_head)
                    elif native_raw.startswith(local_raw):
                        # Hydrate the independently verified native journal in an isolated registry,
                        # then append its verified suffix in one local CAS transaction.
                        restored=restore_journal(native,p/'verified')
                        peer=Registry(restored['store'])
                        try:
                            r.db.execute('BEGIN IMMEDIATE')
                            req(r.head()==local_head and r.pending() is None,'Checkout advanced','STALE_HEAD')
                            audit=r.audit(budget(),_in_transaction=True)
                            for seq,cid,body in peer.db.execute('SELECT seq,id,body FROM capability WHERE seq>? ORDER BY seq',(audit['capabilities'],)):
                                rec={'id':cid,'body':json.loads(body)}
                                r.assets.begin()
                                for d in descriptors(rec):r.assets.staged[d['digest']]=peer.assets.read(d).tobytes()
                                r.publish(rec,r.head(),budget(),_restore_transaction=True)
                            req(r.head()==restored['head'],'Catch-up revision mismatch','VERIFY_FAILED')
                            r.audit(budget(),_in_transaction=True);r.db.commit()
                            self._adopt(native_raw,restored['head'])
                        finally:peer.close()
                    else:raise Fault('STALE_HEAD','Unauthorized ahead or divergent checkout; reconcile explicitly')
                finally:r.close()
                return {'head':self.head,'capabilities':self.count,'journal_sha256':self.base['sha256'] if self.base else None,
                        'bytes':len(native_raw),'native_graph_commit':native_commit}
        except BaseException:
            self.failed=True;raise

    def run_batch(self, store, jobs, workers=1, *, expected_head, publication_budget=None):
        from swarm import run_batch
        req(self.process is not None and not self.failed,'Native session unavailable','STORE_ERROR')
        req(expected_head==self.head,'Batch must start at the acknowledged native checkout','STALE_HEAD')
        result=run_batch(store,jobs,workers,expected_head=expected_head,_pending=self._binding(),publication_budget=publication_budget)
        result['native_sync']=None
        if result['publications'] and all(p['ok'] for p in result['publications'].values()):
            result['native_sync']=self.sync_registry(store,expected_head=result['end_head'])
        return result

    def sync_registry(self, store, *, expected_head=None):
        """Publish the explicitly pinned revision. Journal intent becomes durable before IPC."""
        store=Path(store)
        req(store.is_file() and not store.is_symlink(),'Existing registry required','STORE_ERROR')
        r=Registry(store)
        try:
            r.db.execute('BEGIN IMMEDIATE')
            checked={}
            audit=r.audit(budget(),_in_transaction=True,_verified_prefix=self._verified_prefix if self._audit_waves%16 else None,_collect=checked)
            head=audit['head'];count=r.count()
            req(expected_head is None or head==expected_head,'Authorized local revision changed','STALE_HEAD')
            req(1<=count<=MAX_RECORDS and count>=self.count,'Invalid capability count','SIZE_LIMIT')
            if self.count:
                prior=r.db.execute('SELECT revision FROM capability WHERE seq=?',(self.count,)).fetchone()
                req(prior is not None and prior[0]==self.head,'Local checkout prefix changed','STALE_HEAD')
            intent={**self._binding(),'target_head':head}
            pending=r.pending()
            req(pending is None or pending==intent,'Pending publication binding mismatch','STALE_HEAD')
            digest=self.digest.copy();emitted=self.assets.copy();sent=0
            total=self.base['bytes'] if self.base else 0
            with tempfile.TemporaryDirectory(prefix='osg-native-sync-') as tmp:
                file=Path(tmp)/'suffix.jsonl'
                with file.open('xb') as f:
                    for cap,body in r.db.execute('SELECT id,body FROM capability WHERE seq>? ORDER BY seq',(self.count,)):
                        rec={'id':cap,'body':json.loads(body)};assets=[]
                        for d in sorted(descriptors(rec),key=lambda d:d['digest']):
                            h=d['digest']
                            if h in emitted:continue
                            raw=r.assets.read(d).tobytes()
                            assets.append({'digest':h,'base64':base64.b64encode(raw).decode('ascii')});emitted.add(h)
                        line=(canonical({'version':VERSION,'record':rec,'assets':assets})+'\n').encode('ascii')
                        sent+=len(line);req(total+sent<=MAX_FILE,'Portable journal exceeds native size limit','SIZE_LIMIT')
                        digest.update(line);f.write(line)
                target={'sha256':digest.hexdigest(),'bytes':total+sent}
                if pending is None:r.set_pending(intent)
                r.db.commit()
                receipt=self._call({'action':'sync','name':self.name,'base':self.base,'target':target,'file':str(file)})
                req(receipt['counts']['entries']==count,'Native capability count mismatch','VERIFY_FAILED')
            r.db.execute('BEGIN IMMEDIATE')
            req(r.head()==head and r.pending()==intent,'Pending checkout advanced','STALE_HEAD')
            r.set_pending(None);r.db.commit()
            self.base=target;self.head=head;self.count=count;self.digest=digest;self.assets=emitted
            self._verified_prefix=checked;self._audit_waves+=1
            return {'head':head,'capabilities':count,'bytes':target['bytes'],'transferred_bytes':sent,
                    'journal_sha256':target['sha256'],'native_graph_commit':receipt['commitId'],'noop':receipt['noop']}
        except BaseException:
            self.failed=True;raise
        finally:r.close()

    def verify(self):
        return self._call({'action':'verify','name':self.name})
