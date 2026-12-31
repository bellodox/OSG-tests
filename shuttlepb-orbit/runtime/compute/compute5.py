# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Local, bounded exact factor inference and rational interval certificates."""
from collections import OrderedDict
from fractions import Fraction
import re
import math
import heapq
from engine import Budget, Fault, req, exact_keys, integer, sha, canonical

MAX_VARS=64
MAX_WIDTH=12
MAX_FACTORS=64
MAX_WEIGHT=1_000_000
MAX_WIDE_WEIGHT=2**53-1
MAX_QUERY_CACHE_BYTES=8*1024*1024
# Derived immutable data only. No persistence, mutable graph state or untrusted hits.
_CACHE=OrderedDict()
_cache_bytes=0

def memo(key, build,b):
    global _cache_bytes
    hit=_CACHE.pop(key,None)
    if hit is not None:
        _CACHE[key]=hit;b.charge('exact_query_cache_hit');return hit[0]
    value=build()
    size=len(canonical(value))+len(key)+128
    if size<=MAX_QUERY_CACHE_BYTES:
        _CACHE[key]=(value,size);_cache_bytes+=size
        while _cache_bytes>MAX_QUERY_CACHE_BYTES:
            _,(_,n)=_CACHE.popitem(last=False);_cache_bytes-=n
    return value

def field_model(model, wide=False, b=None):
    exact_keys(model,('variables','factors'))
    vs=model['variables'];fs=model['factors']
    req(type(vs) is list and 1<=len(vs)<=MAX_VARS and all(type(x) is str and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,31}',x) for x in vs) and len(set(vs))==len(vs),'Invalid variables')
    req(type(fs) is list and 1<=len(fs)<=MAX_FACTORS,'Invalid factor count')
    out=[]
    for f in fs:
        exact_keys(f,('scope','weights'));s=f['scope'];w=f['weights']
        req(type(s) is list and len(s)<=MAX_WIDTH and all(type(x) is str and x in vs for x in s) and len(set(s))==len(s),'Invalid scope')
        req(type(w) is list and len(w)==1<<len(s),'Invalid factor table')
        if any(type(x) is list for x in w):
            req(wide,'Rational weights require wide normalization')
            values=[parse_fraction(x) if type(x) is list else Fraction(integer(x,0,MAX_WIDE_WEIGHT)) for x in w]
            req(all(x>=0 for x in values),'Negative factor weight')
            denominator=1
            for x in values:
                if b:b.charge('factor_normalization')
                denominator=math.lcm(denominator,x.denominator)
                req(denominator.bit_length()<=512,'Rational factor denominator limit','SIZE_LIMIT')
            integers=[int(x*denominator) for x in values];g=math.gcd(*integers) or 1
            w=[x//g for x in integers]
        w=[integer(x,0,MAX_WIDE_WEIGHT if wide else MAX_WEIGHT) for x in w]
        order=sorted(s);pos=[order.index(x) for x in s]
        out.append({'scope':order,'weights':[w[sum(((i>>j)&1)<<k for k,j in enumerate(pos))] for i in range(len(w))]})
    return {'variables':sorted(vs),'factors':sorted(out,key=canonical)}

def evidence(e,vs):
    req(type(e) is dict and all(k in vs for k in e),'Invalid evidence')
    return {k:integer(v,0,1) for k,v in sorted(e.items())}

def eliminate(model,e,b):
    # Add unit unary factors for isolated variables, then eliminate by min union width.
    factors=[(tuple(f['scope']),tuple(f['weights'])) for f in model['factors']]
    factors.extend(((v,), (1,1)) for v in model['variables'])
    for v,x in e.items():factors.append(((v,), (int(x==0),int(x==1))))
    remaining=set(model['variables'])
    while remaining:
        # Construct each adjacency union once per elimination, without
        # rescanning every factor for every remaining variable.
        scopes={v:set() for v in remaining}
        for s,_ in factors:
            for v in s:scopes[v].update(s)
        v=min(remaining,key=lambda v:(len(scopes[v]),v))
        chosen=[(s,w) for s,w in factors if v in s]
        union=tuple(sorted(scopes[v]));req(len(union)<=MAX_WIDTH,'Elimination width exceeds cap','SIZE_LIMIT')
        rest=tuple(x for x in union if x!=v)
        # Canonical subproblem key shares unaffected factor contractions across evidence queries.
        chosen.sort()
        key=sha({'op':'sum_out-v1','v':v,'factors':[[list(s),list(map(str,w))] for s,w in chosen]})
        def build():
            b.charge('field_cells',(1<<len(union))*len(chosen))
            positions=[[union.index(x) for x in s] for s,w in chosen];out=[0]*(1<<len(rest));j=union.index(v)
            for i in range(1<<len(union)):
                p=1
                for (_,w),pos in zip(chosen,positions):p*=w[sum(((i>>x)&1)<<k for k,x in enumerate(pos))]
                out[(i&((1<<j)-1))|((i>>(j+1))<<j)]+=p
            return list(map(str,out))
        values=tuple(map(int,memo(key,build,b)))
        factors=[(s,w) for s,w in factors if v not in s]+[(rest,values)]
        remaining.remove(v)
    z=1
    for s,w in factors:z*=w[0]
    return str(z)

def field(args,b,force_version=None,normalized_model=None,model_identity=None):
    m=normalized_model if normalized_model is not None else field_model(args['model'],wide=force_version!='compute-exact-v5',b=b);e=evidence(args.get('evidence',{}),m['variables']);q=evidence(args.get('event',{}),m['variables'])
    mid=model_identity or sha({'kind':'field','model':m})
    key=sha({'op':'field_partition-v3','model_id':mid,'evidence':e})
    z=memo(key,lambda:eliminate(m,e,b),b)
    if any(k in e and e[k]!=v for k,v in q.items()):n='0'
    else:
        eq={**e,**q};key=sha({'op':'field_partition-v3','model_id':mid,'evidence':eq})
        n=memo(key,lambda:eliminate(m,eq,b),b)
    p=None if z=='0' else fraction(Fraction(int(n),int(z)))
    body={'kind':'field','model':m,'evidence':e,'event':q,'normalizer':z,'event_weight':n,'probability':p}
    version=force_version or ('compute-exact-v6' if any(max(f['weights'])>MAX_WEIGHT for f in m['factors']) else 'compute-exact-v5')
    return {**receipt(body,version),'model_id':mid}

def fraction(f):return [str(f.numerator),str(f.denominator)]
def parse_fraction(v):
    req(type(v) is list and len(v)==2 and all(type(x) is str and re.fullmatch(r'-?(0|[1-9][0-9]{0,59})',x) for x in v),'Expected rational pair')
    req(int(v[1])>0,'Denominator must be positive')
    return Fraction(int(v[0]),int(v[1]))

def interval_cell(c,coefficients,l,h,b):
    key=sha({'op':'interval_horner-v1','coefficients':coefficients,'domain':[fraction(l),fraction(h)]})
    def build():
        lo=hi=c[-1]
        for x in reversed(c[:-1]):
            b.charge('interval_rational_ops',4);p=[lo*l,lo*h,hi*l,hi*h];lo=min(p)+x;hi=max(p)+x
        return [fraction(lo),fraction(hi)]
    return tuple(Fraction(int(x),int(y)) for x,y in memo(key,build,b))

def adaptive_interval(args,b,leaves=None):
    cs=args['coefficients'];req(type(cs) is list and 1<=len(cs)<=33,'Invalid polynomial degree')
    c=[parse_fraction(x) for x in cs];a,d=map(parse_fraction,args['domain']);req(a<=d,'Invalid interval')
    coefficients=[fraction(x) for x in c]
    def cell(path):
        i=int(path or '0',2);n=2**len(path)
        l=a+(d-a)*i/n;h=a+(d-a)*(i+1)/n
        return interval_cell(c,coefficients,l,h,b)
    if leaves is not None:
        req(type(leaves) is list and 1<=len(leaves)<=256 and all(type(p) is str and re.fullmatch('[01]{0,32}',p) for p in leaves),'Invalid adaptive partition')
        req(leaves==sorted(set(leaves)) and all(not y.startswith(x) for x,y in zip(leaves,leaves[1:])) and sum(2**(32-len(p)) for p in leaves)==2**32,'Adaptive partition must cover domain exactly')
        cells={p:cell(p) for p in leaves}
    else:
        limit=integer(args.get('parts',32),1,256);tol=parse_fraction(args.get('tolerance',['0','1']));req(tol>=0,'Negative tolerance')
        def point(x):
            v=c[-1]
            for k in reversed(c[:-1]):b.charge('adaptive_sample_ops',2);v=v*x+k
            return v
        left,right=point(a),point(d);low,high=min(left,right),max(left,right)
        cells={};lower=[];upper=[]
        def add(path):
            lo,hi=cells[path]=cell(path)
            if len(path)<32:
                heapq.heappush(lower,(lo,path));heapq.heappush(upper,(-hi,path))
        add('')
        while len(cells)<limit:
            # The maximum overhang must be attained by the minimum lower
            # bound or maximum upper bound. Lazy deletion preserves exact
            # lexicographic tie-breaking and the original subdivision.
            while lower and lower[0][1] not in cells:heapq.heappop(lower)
            while upper and upper[0][1] not in cells:heapq.heappop(upper)
            if not lower:break
            score,p=min((lower[0][0]-low,lower[0][1]),(upper[0][0]+high,upper[0][1]))
            if -score<=tol:break
            i=int(p or '0',2);sample=point(a+(d-a)*Fraction(2*i+1,2**(len(p)+1)))
            low,high=min(low,sample),max(high,sample)
            del cells[p];add(p+'0');add(p+'1')
    body={'kind':'adaptive_interval','coefficients':coefficients,'domain':[fraction(a),fraction(d)],'leaves':sorted(cells),'bounds':[fraction(min(x[0] for x in cells.values())),fraction(max(x[1] for x in cells.values()))]}
    return receipt(body,'compute-exact-v6')

def interval(args,b):
    cs=args['coefficients'];req(type(cs) is list and 1<=len(cs)<=33,'Invalid polynomial degree')
    c=[parse_fraction(x) for x in cs];a,d=map(parse_fraction,args['domain']);req(a<=d,'Invalid interval')
    parts=integer(args.get('parts',1),1,256)
    coefficients=[fraction(x) for x in c]
    bounds=[interval_cell(c,coefficients,a+(d-a)*i/parts,a+(d-a)*(i+1)/parts,b) for i in range(parts)]
    body={'kind':'polynomial_interval','coefficients':coefficients,'domain':[fraction(a),fraction(d)],'parts':parts,'bounds':[fraction(min(x[0] for x in bounds)),fraction(max(x[1] for x in bounds))]}
    return receipt(body)

def receipt(body,version='compute-exact-v5'):
    obj={'version':version,'body':body}
    return {'status':'exact_result','receipt':{'id':sha(obj),**obj},'verification':'exact_arithmetic_not_independent_until_native_replay'}

def replay(r,b):
    """Reconstruct a stored receipt with the local kernel; warms only derived exact entries.
    Independent JS replay remains required for portable admission.
    """
    exact_keys(r,('id','version','body'));req(r['version'] in ('compute-exact-v5','compute-exact-v6'),'Unknown receipt version')
    body=r['body'];kind=body.get('kind') if type(body) is dict else None
    if kind=='field':
        expected=field({k:body[k] for k in ('model','evidence','event')},b,r['version'])
    elif kind=='adaptive_interval' and r['version']=='compute-exact-v6':
        expected=adaptive_interval(body,b,leaves=body['leaves'])
    elif kind=='polynomial_interval' and r['version']=='compute-exact-v5':
        expected=interval({k:body[k] for k in ('coefficients','domain','parts')},b)
    else:raise Fault('INVALID_INPUT','Unknown exact receipt kind')
    req(expected['receipt']==r,'Exact receipt mismatch','VERIFY_FAILED')
    return {'status':'locally_replayed','receipt_id':r['id'],'verification':'same_kernel_exact_replay','independent_verification':False}

def warm_journal(path,b):
    """Operator-selected immutable export. Check each receipt before accepting the startup.
    No persistent cache; no externally asserted cache keys or values are loaded.
    """
    from pathlib import Path
    import json
    with Path(path).open('rb') as file:raw=file.read(16*1024*1024+1)
    req(len(raw)<=16*1024*1024 and raw.endswith(b'\n'),'Invalid exact journal size/encoding','SIZE_LIMIT')
    rows=raw.splitlines()
    req(1<=len(rows)<=128,'Exact journal count limit','SIZE_LIMIT')
    seen=set()
    for line in rows:
        r=json.loads(line.decode('ascii'))
        req(canonical(r).encode('ascii')==line,'Noncanonical exact journal','VERIFY_FAILED')
        result=replay(r,b);cid=result['receipt_id']
        req(cid not in seen,'Duplicate exact receipt','VERIFY_FAILED');seen.add(cid)
    return len(seen)
