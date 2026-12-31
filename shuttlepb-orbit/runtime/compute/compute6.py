# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Local exact-result discovery, authenticated checkpoints and deduplicated transport."""
import hashlib,hmac,json,os,tempfile,stat
from pathlib import Path
from collections import OrderedDict
from engine import canonical,sha,req,exact_keys,capid
import compute5 as kernel

MAX_JOURNAL=16*1024*1024
MAX_RECEIPTS=128
MAX_INDEX_BYTES=8*1024*1024
MAX_CHECKPOINT=32*1024*1024
FORMAT='osg-exact-compact-v1'

def model_of(body):
    return ('field',body['model']) if body['kind']=='field' else (body['kind'],{'coefficients':body['coefficients']})

def model_id(body):
    kind,model=model_of(body)
    return sha({'kind':kind,'model':model})

def pack(receipts):
    seen=set();models=set();lines=[]
    for r in receipts:
        exact_keys(r,('id','version','body'));req(r['id']==sha({'version':r['version'],'body':r['body']}) and r['id'] not in seen,'Invalid/duplicate receipt')
        seen.add(r['id']);kind,m=model_of(r['body']);mid=model_id(r['body'])
        if mid not in models:
            lines.append({'version':FORMAT,'type':'model','id':mid,'kind':kind,'model':m});models.add(mid)
        body=dict(r['body']);del body['model' if kind=='field' else 'coefficients']
        lines.append({'version':FORMAT,'type':'receipt','id':r['id'],'receipt_version':r['version'],'model_id':mid,'body':body})
    req(1<=len(seen)<=MAX_RECEIPTS,'Receipt count limit','SIZE_LIMIT')
    raw=''.join(canonical(x)+'\n' for x in lines);req(len(raw)<=MAX_JOURNAL,'Journal limit','SIZE_LIMIT');return raw

def unpack(raw):
    req(type(raw) is str and raw.isascii() and raw.endswith('\n') and len(raw)<=MAX_JOURNAL,'Invalid journal bytes','SIZE_LIMIT')
    lines=raw.splitlines();req(1<=len(lines)<=2*MAX_RECEIPTS,'Journal count limit','SIZE_LIMIT')
    rows=[]
    for line in lines:
        r=json.loads(line);req(canonical(r)==line,'Noncanonical journal','VERIFY_FAILED');rows.append(r)
    if rows[0].get('version')!=FORMAT:
        req(len(rows)<=MAX_RECEIPTS,'Receipt count limit','SIZE_LIMIT');return rows
    models={};used=set();receipts=[];size=0
    for r in rows:
        req(r.get('version')==FORMAT,'Mixed transport format')
        if r.get('type')=='model':
            exact_keys(r,('version','type','id','kind','model'))
            req(r['kind'] in ('field','polynomial_interval','adaptive_interval') and r['id']==sha({'kind':r['kind'],'model':r['model']}) and r['id'] not in models,'Invalid model definition','VERIFY_FAILED')
            if r['kind']!='field':exact_keys(r['model'],('coefficients',))
            models[r['id']]=(r['kind'],r['model'])
        else:
            exact_keys(r,('version','type','id','receipt_version','model_id','body'))
            req(r['type']=='receipt' and r['model_id'] in models,'Missing model definition','VERIFY_FAILED')
            kind,m=models[r['model_id']];req(type(r['body']) is dict,'Invalid compact body');body=dict(r['body']);key='model' if kind=='field' else 'coefficients'
            req(body.get('kind')==kind and key not in body,'Conflicting model reference','VERIFY_FAILED')
            body[key]=m if kind=='field' else m['coefficients'];used.add(r['model_id'])
            receipt={'id':r['id'],'version':r['receipt_version'],'body':body}
            req(receipt['id']==sha({'version':receipt['version'],'body':body}),'Receipt hash mismatch','VERIFY_FAILED')
            size+=len(canonical(receipt))+1;req(size<=MAX_JOURNAL,'Expanded journal limit','SIZE_LIMIT');receipts.append(receipt)
    req(1<=len(receipts)<=MAX_RECEIPTS and used==set(models) and len({r['id'] for r in receipts})==len(receipts),'Invalid compact journal','VERIFY_FAILED')
    return receipts

class Discovery:
    def __init__(self):self.rows=OrderedDict();self.models={};self.size=0;self.expanded=0
    def _remove(self,rid):
        raw,mid=self.rows.pop(rid);self.size-=len(raw);self.expanded-=len(raw)+len(self.models[mid][0])+1
        m=self.models[mid];m[1]-=1
        if m[1]==0:self.size-=len(m[0]);del self.models[mid]
    def add(self,r,mid=None):
        kind,model=model_of(r['body']);mid=mid or model_id(r['body']);modelraw=self.models[mid][0] if mid in self.models else canonical({'kind':kind,'model':model})
        body=dict(r['body']);del body['model' if kind=='field' else 'coefficients']
        raw=canonical({'id':r['id'],'version':r['version'],'body':body})
        n=len(raw)+len(modelraw)
        if n>MAX_INDEX_BYTES:return mid
        if r['id'] in self.rows:self._remove(r['id'])
        if mid not in self.models:self.models[mid]=[modelraw,0];self.size+=len(modelraw)
        self.models[mid][1]+=1;self.rows[r['id']]=(raw,mid);self.size+=len(raw);self.expanded+=n+1
        while len(self.rows)>MAX_RECEIPTS or self.size>MAX_INDEX_BYTES or self.expanded>MAX_JOURNAL:self._remove(next(iter(self.rows)))
        return mid
    def _receipt(self,raw,mid):
        r=json.loads(raw);m=json.loads(self.models[mid][0]);kind=m['kind']
        r['body']['model' if kind=='field' else 'coefficients']=m['model'] if kind=='field' else m['model']['coefficients']
        return r
    def receipts(self):return [self._receipt(raw,mid) for raw,mid in self.rows.values()]
    def get_model(self,mid,kind,b):
        capid(mid);b.charge('exact_index_lookup');req(mid in self.models,'Exact model not in local index','NOT_FOUND')
        m=json.loads(self.models[mid][0]);req(m['kind']==kind,'Exact model kind mismatch','NOT_FOUND');return m['model']
    def find(self,a,b):
        results=[];size=0
        for rid,(raw,mid) in reversed(self.rows.items()):
            b.charge('exact_index_scan')
            if a.get('model_id',mid)!=mid or a.get('receipt_id',rid)!=rid:continue
            body=json.loads(raw)['body']
            if a.get('kind',body['kind'])!=body['kind']:continue
            r=self._receipt(raw,mid);size+=len(canonical(r))
            if size>MAX_INDEX_BYTES:break
            results.append({'receipt_id':rid,'model_id':mid,'kind':body['kind'],'receipt':r})
            if len(results)>=a.get('limit',10):break
        return {'matches':results,'scope':'bounded local exact receipts; not semantic theorem equivalence','verification':'local_kernel_or_authenticated_checkpoint'}

def load_journal(path,b,index):
    with Path(path).open('rb') as f:raw=f.read(MAX_JOURNAL+1)
    rows=unpack(raw.decode('ascii'));seen=set()
    for r in rows:
        req(r['id'] not in seen,'Duplicate receipt','VERIFY_FAILED');kernel.replay(r,b);seen.add(r['id']);index.add(r)
    return len(rows)

def fingerprint():
    h=hashlib.sha256()
    for p in ('compute5.py','compute6.py','engine.py'):
        h.update(Path(__file__).with_name(p).read_bytes())
    return h.hexdigest()

class Checkpoint:
    """Authenticated same-installation acceleration, never a portable proof.
    Key is operator-provisioned, private and never stored in checkpoint.
    """
    def __init__(self,path,keyfile):
        self.path=Path(path);kf=Path(keyfile)
        req(self.path.resolve()!=kf.resolve(),'Checkpoint and secret key must differ')
        req(kf.is_file() and not kf.is_symlink(),'Checkpoint key must be ordinary file')
        if os.name=='posix':req(stat.S_IMODE(kf.stat().st_mode)&0o077==0,'Checkpoint key must be private')
        with kf.open('rb') as f:self.key=f.read(33)
        req(len(self.key)==32,'Checkpoint key must contain 32 random bytes')
        self.fingerprint=fingerprint()
    def restore(self,index):
        if not self.path.exists():return 0
        with self.path.open('rb') as f:raw=f.read(MAX_CHECKPOINT+1)
        req(len(raw)<=MAX_CHECKPOINT,'Checkpoint size limit','SIZE_LIMIT')
        doc=json.loads(raw);exact_keys(doc,('payload','mac'))
        payload=doc['payload'];req(type(payload) is str and type(doc['mac']) is str,'Invalid checkpoint')
        req(hmac.compare_digest(hmac.new(self.key,payload.encode('ascii'),hashlib.sha256).hexdigest(),doc['mac']),'Checkpoint authentication failed','VERIFY_FAILED')
        data=json.loads(payload);exact_keys(data,('version','kernel','cache','receipts'))
        req(data['version']==1 and data['kernel']==self.fingerprint,'Checkpoint kernel mismatch','VERIFY_FAILED')
        entries=OrderedDict();size=0
        for k,v in data['cache']:
            capid(k);req(k not in entries,'Duplicate checkpoint key')
            n=len(canonical(v))+len(k)+128;size+=n;req(size<=kernel.MAX_QUERY_CACHE_BYTES,'Checkpoint cache cap','SIZE_LIMIT');entries[k]=(v,n)
        fresh=Discovery()
        req(type(data['receipts']) is str,'Invalid checkpoint receipt index')
        for r in unpack(data['receipts']) if data['receipts'] else []:fresh.add(r)
        kernel._CACHE.clear();kernel._CACHE.update(entries);kernel._cache_bytes=size
        index.rows=fresh.rows;index.models=fresh.models;index.size=fresh.size;index.expanded=fresh.expanded
        return len(entries)
    def save(self,index):
        payload=canonical({'version':1,'kernel':self.fingerprint,'cache':[[k,v[0]] for k,v in kernel._CACHE.items()],'receipts':pack(index.receipts()) if index.rows else ''})
        raw=canonical({'payload':payload,'mac':hmac.new(self.key,payload.encode('ascii'),hashlib.sha256).hexdigest()})
        req(len(raw)<=MAX_CHECKPOINT,'Checkpoint size limit','SIZE_LIMIT')
        fd,tmp=tempfile.mkstemp(prefix='.osg-checkpoint-',dir=self.path.parent)
        try:
            with os.fdopen(fd,'w',encoding='ascii') as f:f.write(raw);f.flush();os.fsync(f.fileno())
            os.replace(tmp,self.path)
            if os.name=='posix':
                dfd=os.open(self.path.parent,os.O_RDONLY|os.O_DIRECTORY)
                try:os.fsync(dfd)
                finally:os.close(dfd)
        finally:
            if os.path.exists(tmp):os.unlink(tmp)
