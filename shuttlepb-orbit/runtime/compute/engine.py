"""OSG Compute tools v0.1.0: bounded, exact mathematical kernels.
No eval, generated-source execution, network, or cryptographic-target operations.
All IDs use canonical sorted-key ASCII JSON with safe integers (indices are strings).
"""
from __future__ import annotations
import hashlib
import json
import re
import time
from collections import Counter, deque

VERSION = 1
MAX_STATES = 128
MAX_WORD = 256
MAX_CAPS = 512
MAX_BUNDLE = 128
MAX_QUERY = 2048
MAX_MOD = 2147483647
ID = tuple(range(32))
OPS = {
    'xor1': tuple(x ^ 1 for x in ID), 'xor5': tuple(x ^ 5 for x in ID),
    'add2': tuple((x+2)%32 for x in ID), 'sub2': tuple((x-2)%32 for x in ID),
    'rol': tuple(((x<<1)|(x>>4))&31 for x in ID),
    'ror': tuple((x>>1)|((x&1)<<4) for x in ID),
    'tof': tuple(x^(4 if (x&3)==3 else 0) for x in ID),
    'swap': tuple((x&~3)|((x&1)<<1)|((x&2)>>1) for x in ID),
}
INVERSE = {'xor1':'xor1','xor5':'xor5','add2':'sub2','sub2':'add2','rol':'ror','ror':'rol','tof':'tof','swap':'swap'}

class Fault(Exception):
    def __init__(self, code, message):
        super().__init__(message); self.code=code; self.message=message
class Exhausted(Fault):
    def __init__(self): super().__init__('BUDGET_EXHAUSTED','Work or elapsed-time budget exhausted; no conclusion of impossibility follows.')

def req(condition, message='Invalid arguments', code='INVALID_INPUT'):
    if not condition: raise Fault(code,message)

def exact_keys(x, required, optional=()):
    req(type(x) is dict and set(required)<=set(x)<=set(required)|set(optional), 'Missing or unexpected object fields')

def integer(x, lo, hi):
    req(type(x) is int and lo<=x<=hi, f'Expected integer in [{lo},{hi}]'); return x

def canonical(x):
    return json.dumps(x, sort_keys=True, separators=(',',':'), ensure_ascii=True, allow_nan=False)

def sha(x): return hashlib.sha256(canonical(x).encode('ascii')).hexdigest()

def capid(x):
    req(type(x) is str and re.fullmatch(r'[0-9a-f]{64}',x) is not None, 'Invalid capability identifier'); return x

def index_string(x):
    req(type(x) is str and re.fullmatch(r'(0|[1-9][0-9]{0,59})',x) is not None,'Index must be a canonical nonnegative decimal string, up to 60 digits'); return x

def refs(x):
    req(type(x) is list and len(x)<=8,'At most eight context references')
    result=[]
    for r in x:
        exact_keys(r,('domain','graph_commit','element_id'))
        req(type(r['domain']) is str and re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,63}',r['domain']) is not None,'Bad reference domain')
        req(type(r['graph_commit']) is str and re.fullmatch(r'ROOT|c[0-9a-f]{64}',r['graph_commit']) is not None,'Bad source revision')
        req(type(r['element_id']) is str and re.fullmatch(r'[A-Za-z0-9:_.~-]{1,256}',r['element_id']) is not None,'Bad source entity')
        result.append(dict(r))
    return sorted({canonical(r):r for r in result}.values(),key=canonical)

class Budget:
    """Instrumented operation counts and cooperative wall deadline, not FLOPs.
    I/O, interpreter, serialization and SQLite timings are not work units. Host
    process timeout/resource isolation is required for adversarial deployments.
    """
    def __init__(self, spec=None):
        spec={} if spec is None else spec
        exact_keys(spec,(),('max_work','max_ms'))
        self.limit=integer(spec.get('max_work',5_000_000),1,30_000_000)
        self.ms=integer(spec.get('max_ms',3000),1,10000)
        self.counts=Counter(); self.used=0; self.start=time.perf_counter()
    def charge(self,key,n=1):
        if self.used+n>self.limit or (time.perf_counter()-self.start)*1000>self.ms: raise Exhausted()
        self.used+=n; self.counts[key]+=n
    def telemetry(self):
        return {'work_units':self.used,'work_limit':self.limit,'elapsed_ms':round((time.perf_counter()-self.start)*1000,3),'elapsed_limit_ms':self.ms,'counts':dict(self.counts),'budget_kind':'instrumented_work_and_cooperative_wall_deadline'}

def prime(p,b):
    integer(p,2,MAX_MOD)
    if p==2:return p
    req(p%2==1,'Modulus must be prime')
    i=3
    while i*i<=p:
        b.charge('prime_trial'); req(p%i!=0,'Modulus must be prime'); i+=2
    return p

def vector(v,n,p):
    req(type(v) is list and len(v)==n,'Invalid vector dimension')
    return [integer(x,0,p-1) for x in v]

def normalize_model(m,b):
    req(type(m) is dict,'Model must be an object')
    kind=m.get('kind')
    if kind=='binary_avoidance':
        exact_keys(m,('kind','patterns','modulus')); p=prime(m['modulus'],b)
        pat=m['patterns']; req(type(pat) is list and 1<=len(pat)<=16,'Expected 1..16 patterns')
        req(all(type(s) is str and re.fullmatch('[01]{1,16}',s) for s in pat),'Patterns must be nonempty binary strings of at most 16 bits')
        pat=sorted(set(pat)); return {'kind':kind,'patterns':pat,'modulus':p}
    if kind=='linear_observable':
        exact_keys(m,('kind','matrix','left','right','modulus')); p=prime(m['modulus'],b)
        a=m['matrix']; req(type(a) is list and 1<=len(a)<=32,'Matrix dimension must be 1..32')
        n=len(a); return {'kind':kind,'matrix':[vector(row,n,p) for row in a],'left':vector(m['left'],n,p),'right':vector(m['right'],n,p),'modulus':p}
    raise Fault('INVALID_INPUT','Unsupported mathematical model')

def transitions(model,b):
    """Sparse row-transition model: v_{t+1}=v_t A; q_t=v_t r."""
    p=model['modulus']
    if model['kind']=='linear_observable':
        a=model['matrix']; b.charge('matrix_scan',len(a)**2)
        return [[(j,w) for j,w in enumerate(row) if w] for row in a],model['left'][:],model['right'][:]
    pats=model['patterns']
    states=sorted({''}|{w[:i] for w in pats for i in range(1,len(w)) if not any(z in w[:i] for z in pats)},key=lambda x:(len(x),x))
    req(len(states)<=MAX_STATES,'Prefix automaton exceeds state cap','SIZE_LIMIT')
    idx={s:i for i,s in enumerate(states)}; rows=[]
    for s in states:
        row=Counter()
        for bit in '01':
            t=s+bit; b.charge('pattern_checks',len(pats))
            if any(t.endswith(w) for w in pats):continue
            b.charge('suffix_checks',len(states))
            next_state=next(z for z in reversed(states) if t.endswith(z)); row[idx[next_state]]+=1
        rows.append(sorted((j,w%p) for j,w in row.items() if w%p))
    return rows,[1]+[0]*(len(states)-1),[1]*len(states)

def sequence(rows,v,r,p,count,b):
    n=len(rows); out=[]; edges=sum(len(row) for row in rows); v=v[:]
    for _ in range(count):
        b.charge('state_dot',n); out.append(sum(x*y for x,y in zip(v,r))%p)
        b.charge('state_transition',edges+n); w=[0]*n
        for i,row in enumerate(rows):
            for j,x in row: w[j]=(w[j]+v[i]*x)%p
        v=w
    return out

def bm(s,p,b):
    """Berlekamp-Massey candidate; proof is a distinct residual check."""
    c,prev=[1],[1]; L,m,bb=0,1,1
    for n,x in enumerate(s):
        b.charge('bm_discrepancy',L+1)
        delta=(x+sum(c[i]*s[n-i] for i in range(1,L+1)))%p
        if delta==0:m+=1;continue
        old=c[:];b.charge('bm_update',len(prev)+p.bit_length());coef=delta*pow(bb,-1,p)%p
        c += [0]*max(0,len(prev)+m-len(c))
        for j,y in enumerate(prev):c[j+m]=(c[j+m]-coef*y)%p
        if 2*L<=n:L=n+1-L;prev=old;bb=delta;m=1
        else:m+=1
    # An identically zero sequence uses order 1, a_0=0, a_{n+1}=0.
    return c[:L+1] if L else [1,0]

def conv(a,b,p,budget):
    budget.charge('polynomial_products',len(a)*len(b)); out=[0]*(len(a)+len(b)-1)
    for i,x in enumerate(a):
        for j,y in enumerate(b): out[i+j]=(out[i+j]+x*y)%p
    return out

def nth(initial,coeff,index,p,budget):
    """Bostan-Mori rational generating function coefficient extraction."""
    d=len(coeff)-1; t=int(index)
    if t<d: return initial[t]
    num=conv(initial,coeff,p,budget)[:d]; den=coeff[:]
    while t:
        neg=[x if i%2==0 else (-x)%p for i,x in enumerate(den)]
        num=conv(num,neg,p,budget)[t%2::2]; den=conv(den,neg,p,budget)[::2]
        if not num:num=[0]
        t//=2
    budget.charge('field_inverse',p.bit_length())
    return num[0]*pow(den[0],-1,p)%p

def matmul(a,c,p,b):
    n=len(a); b.charge('matrix_products',n**3); out=[[0]*n for _ in range(n)]
    for i in range(n):
        for k,x in enumerate(a[i]):
            if x:
                for j,y in enumerate(c[k]):out[i][j]=(out[i][j]+x*y)%p
    return out

def direct_nth(rows,v,r,p,index,b):
    """Independent full-state exponentiation; stronger cached variants possible."""
    n=len(rows); a=[[0]*n for _ in range(n)]
    for i,row in enumerate(rows):
        for j,x in row:a[i][j]=x
    t=int(index); v=v[:]
    while t:
        if t&1:
            b.charge('matrix_vector',n*n); v=[sum(v[i]*a[i][j] for i in range(n))%p for j in range(n)]
        t//=2
        if t:a=matmul(a,a,p,b)
    b.charge('state_dot',n); return sum(x*y for x,y in zip(v,r))%p

def perm(a):
    req(type(a) is list and len(a)==32 and all(type(x) is int for x in a) and sorted(a)==list(ID),'Expected a permutation of integers 0..31'); return tuple(a)

def word(w):
    req(type(w) is list and len(w)<=MAX_WORD and all(type(k) is str and k in OPS for k in w),'Invalid allowlisted program'); return w[:]

def compose(a,c,b): b.charge('permutation_entries',32); return tuple(c[x] for x in a)
def inverse(a,b):
    b.charge('permutation_entries',32); z=[0]*32
    for i,x in enumerate(a):z[x]=i
    return tuple(z)
def parity(a,b):
    b.charge('parity_comparisons',496);return sum(a[i]>a[j] for i in range(32) for j in range(i+1,32))%2

def evaluate(w,b):
    a=ID
    for k in word(w):a=compose(a,OPS[k],b)
    return a

def relative(left,right,b):return compose(inverse(perm(left),b),perm(right),b)

def synthesize(target,b,max_depth=12):
    """Bounded bidirectional BFS, primitive search, no supplied hidden generator.
    Returning None is unresolved, never an impossibility proof.
    """
    if target==ID:return []
    # A permutation of 0..31 fits in 32 bytes. CPython's bytes.translate
    # composes it in native code, preserving BFS order and charged work.
    identity=bytes(ID);target=bytes(target)
    translations={k:bytes(op)+bytes(range(32,256)) for k,op in OPS.items()}
    front,back={identity:()},{target:()}; lf,lb=[identity],[target]; df=db=0
    while lf and lb and df+db<max_depth:
        forward=len(lf)<=len(lb); own,other=(front,back) if forward else (back,front); layer=lf if forward else lb; new=[]
        for a in layer:
            for k,op in OPS.items():
                b.charge('permutation_entries',32);t=a.translate(translations[k if forward else INVERSE[k]])
                if t in own:continue
                req(len(front)+len(back)<100000,'Search state cap reached','SIZE_LIMIT')
                w=own[a]+(k,) if forward else (k,)+own[a]; own[t]=w; new.append(t)
                if t in other:return list(w+other[t] if forward else other[t]+w)
        if forward:lf=new;df+=1
        else:lb=new;db+=1
    return None

def record(kind,data,deps=(),context=()):
    body={'version':VERSION,'kind':kind,'data':data,'depends_on':list(deps),'context_refs':refs(list(context))}
    return {'id':sha(body),'body':body}

def make_transition(model,b,context=()):
    model=normalize_model(model,b); rows,v,r=transitions(model,b)
    return record('transition',{'model':model,'state_count':len(rows)},context=context)

def make_recurrence(model,b,parent=None,context=()):
    model=normalize_model(model,b); rows,v,r=transitions(model,b); n=len(rows);p=model['modulus']
    s=sequence(rows,v,r,p,2*n,b); c=bm(s,p,b);d=len(c)-1
    req(1<=d<=n,'Invalid discovered order','VERIFY_FAILED')
    return record('recurrence',{'model':model,'state_count':n,'coefficients':c,'initial':s[:d]},[parent] if parent else [],context)

def make_program(w,b,deps=(),context=()):
    w=word(w);return record('program',{'word':w,'table':list(evaluate(w,b))},deps,context)

def check_record(rec,previous,b):
    """Check semantics and dependency composition, not merely digest equality.
    Recurrence proof: a D-dimensional linear system's scalar residual itself
    obeys the characteristic recurrence. D consecutive zeros prove all terms.
    """
    exact_keys(rec,('id','body')); capid(rec['id']); body=rec['body']
    exact_keys(body,('version','kind','data','depends_on','context_refs'))
    req(type(body['version']) is int and body['version']==VERSION,'Unsupported capability version','VERIFY_FAILED')
    req(sha(body)==rec['id'],'Capability digest mismatch','VERIFY_FAILED')
    req(refs(body['context_refs'])==body['context_refs'],'Noncanonical context references','VERIFY_FAILED')
    deps=body['depends_on'];req(type(deps) is list and len(deps)<=2,'Invalid dependencies','VERIFY_FAILED')
    for dep in deps:capid(dep);req(dep in previous,'Missing or unordered dependency','VERIFY_FAILED')
    kind=body['kind'];data=body['data'];b.charge('record_checks')
    if kind in ('transition','recurrence'):
        keys=('model','state_count') if kind=='transition' else ('model','state_count','coefficients','initial')
        exact_keys(data,keys);m=normalize_model(data['model'],b);req(m==data['model'],'Noncanonical model','VERIFY_FAILED')
        rows,v,r=transitions(m,b);n=len(rows);p=m['modulus']
        req(type(data['state_count']) is int and data['state_count']==n,'Wrong state dimension','VERIFY_FAILED')
        if kind=='transition':req(not deps,'Unexpected transition dependency','VERIFY_FAILED');return
        req(len(deps)<=1,'Too many recurrence dependencies','VERIFY_FAILED')
        if deps:
            parent=previous[deps[0]]['body'];req(parent['kind']=='transition' and parent['data']['model']==m,'Wrong transition dependency','VERIFY_FAILED')
        c=data['coefficients'];req(type(c) is list and 2<=len(c)<=n+1,'Bad recurrence order','VERIFY_FAILED');d=len(c)-1
        c=vector(c,d+1,p);req(c[0]==1,'Recurrence must be normalized','VERIFY_FAILED');init=vector(data['initial'],d,p)
        s=sequence(rows,v,r,p,n+d,b);req(init==s[:d],'Initial values do not match model','VERIFY_FAILED')
        for t in range(d,n+d):
            b.charge('recurrence_residual',d+1);req(sum(c[j]*s[t-j] for j in range(d+1))%p==0,'Recurrence residual nonzero','VERIFY_FAILED')
    elif kind=='program':
        exact_keys(data,('word','table'));w=word(data['word']);a=perm(data['table'])
        req(evaluate(w,b)==a,'Program semantics mismatch','VERIFY_FAILED')
        if deps:
            req(len(deps)==2,'Program composition needs two dependencies','VERIFY_FAILED');parents=[previous[x]['body'] for x in deps]
            req(all(x['kind']=='program' for x in parents),'Incompatible composition','VERIFY_FAILED')
            req(w==parents[0]['data']['word']+parents[1]['data']['word'],'Composition word mismatch','VERIFY_FAILED')
            req(compose(tuple(parents[0]['data']['table']),tuple(parents[1]['data']['table']),b)==a,'Composition semantics mismatch','VERIFY_FAILED')
    else:raise Fault('VERIFY_FAILED','Unknown capability kind')

def bundle(records,claims=()):
    body={'version':VERSION,'capabilities':list(records),'claims':list(claims)}
    return {'id':sha(body),**body}

def claim_value(rec,index,b,method='auto'):
    body=rec['body'];data=body['data'];p=data['model']['modulus'];index_string(index)
    if body['kind']=='recurrence' and method=='auto':return nth(data['initial'],data['coefficients'],index,p,b)
    req(body['kind'] in ('transition','recurrence'),'Not a sequence capability')
    rows,v,r=transitions(data['model'],b);return direct_nth(rows,v,r,p,index,b)

def check_bundle(obj,b,check_claims=True):
    exact_keys(obj,('id','version','capabilities','claims'));capid(obj['id']);req(type(obj['version']) is int and obj['version']==VERSION,'Unsupported proof version','VERIFY_FAILED')
    req(sha({k:v for k,v in obj.items() if k!='id'})==obj['id'],'Bundle digest mismatch','VERIFY_FAILED')
    records,claims=obj['capabilities'],obj['claims'];req(type(records) is list and len(records)<=MAX_BUNDLE and type(claims) is list and len(claims)<=MAX_QUERY,'Bundle too large','SIZE_LIMIT')
    req(bool(records or claims),'Empty mathematical proof bundle','VERIFY_FAILED')
    previous={}
    for rec in records:
        check_record(rec,previous,b);req(rec['id'] not in previous,'Duplicate capability','VERIFY_FAILED');previous[rec['id']]=rec
    if not check_claims:return previous
    # Validate scalar claims before sharing work. The portable JS checker uses
    # a different exact polynomial representation. Other claims remain unchanged.
    scalar_groups={};scalar_answers={}
    for c in claims:
        if type(c) is dict and c.get('kind')=='scalar' and c.get('capability_id') in previous:
            rec=previous[c['capability_id']]
            if rec['body']['kind']=='recurrence':
                exact_keys(c,('kind','capability_id','index','value'));index_string(c['index'])
                scalar_groups.setdefault(c['capability_id'],[]).append(c['index'])
    for id,indices in scalar_groups.items():
        if len(indices)>=4:
            from family_exact import resolve_many
            values,_=resolve_many(previous[id],indices,b)
            if len(values)!=len(indices):raise Exhausted()
            scalar_answers.update({(id,i):v for i,v in zip(indices,values)})
    for c in claims:
        req(type(c) is dict,'Bad claim');kind=c.get('kind');b.charge('claim_checks')
        if kind=='impossible':
            exact_keys(c,('kind','left','right'));req(all(parity(x,b)==0 for x in OPS.values()) and parity(relative(c['left'],c['right'],b),b)==1,'Invalid parity impossibility','VERIFY_FAILED');continue
        req(c.get('capability_id') in previous,'Unknown claim capability','VERIFY_FAILED');rec=previous[c['capability_id']];body=rec['body'];data=body['data']
        if kind=='scalar':
            exact_keys(c,('kind','capability_id','index','value'));req(body['kind'] in ('transition','recurrence'),'Incompatible scalar claim','VERIFY_FAILED')
            integer(c['value'],0,data['model']['modulus']-1);key=(c['capability_id'],c['index']);expected=scalar_answers[key] if key in scalar_answers else claim_value(rec,c['index'],b);req(expected==c['value'],'Scalar answer mismatch','VERIFY_FAILED')
        elif kind=='relation':
            exact_keys(c,('kind','capability_id','left','right'));req(body['kind']=='program','Incompatible relation claim','VERIFY_FAILED')
            req(compose(perm(c['left']),tuple(data['table']),b)==perm(c['right']),'Relation does not hold','VERIFY_FAILED')
        elif kind=='program_eval':
            exact_keys(c,('kind','capability_id','input','value'));req(body['kind']=='program','Incompatible program claim','VERIFY_FAILED')
            req(data['table'][integer(c['input'],0,31)]==integer(c['value'],0,31),'Program answer mismatch','VERIFY_FAILED')
        else:raise Fault('VERIFY_FAILED','Unknown claim')
    return previous
