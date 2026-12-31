"""Exact recurrence-family planner. Cached companion powers and forward windows.
Uses int64 only when the full dot-product bound proves no overflow. Otherwise
uses the exact polynomial quotient or original arbitrary-precision Bostan-Mori path. No persistent writes.
"""
from collections import OrderedDict
import numpy as np
from engine import Exhausted, claim_value, index_string

# Small process-local cache, derived solely from verified recurrence coefficients.
_CACHE=OrderedDict()
_CACHE_BYTES=16*1024*1024

def _powers(c,p,bits,b):
    d=len(c)-1;key=(p,tuple(c));ps=_CACHE.pop(key,[]);_CACHE[key]=ps
    if not ps:
        b.charge('ladder_initial',d*d);a=np.zeros((d,d),dtype=np.int64)
        if d>1:a[np.arange(1,d),np.arange(d-1)]=1
        a[:,-1]=[(-x)%p for x in c[:0:-1]];ps.append(a)
    while len(ps)<bits:
        b.charge('ladder_madd',d**3)
        ps.append((ps[-1]@ps[-1])%p)
    while sum(sum(x.nbytes for x in y) for y in _CACHE.values())>_CACHE_BYTES:
        _CACHE.popitem(last=False)
    return ps

def _groups(xs,d,independent=False):
    groups=[]
    for t in xs:
        gap=t-groups[-1][-1] if groups else None
        if not independent and gap is not None and gap<=4096 and gap*d<=max(1,t.bit_count())*d*d:
            groups[-1].append(t)
        else:groups.append([t])
    return groups

def _work(groups,d):
    return sum(g[0].bit_count()*d*d+(g[-1]-g[0])*d+len(g) for g in groups)

def resolve_many(rec,indices,b,strategy='auto'):
    """Returns a contiguous result prefix, planner report. Input order/duplicates preserved."""
    xs=[int(index_string(x)) for x in indices];data=rec['body']['data']
    if rec['body']['kind']!='recurrence':return _legacy(rec,indices,b,'transition_fallback')
    p=data['model']['modulus'];c=data['coefficients'];d=len(c)-1;unique=sorted(set(xs));bits=max(1,max(unique,default=0).bit_length())
    if strategy=='legacy' or (strategy=='auto' and len(unique)<4):return _legacy(rec,indices,b,'bostan_mori')
    if d*(p-1)**2>=2**63 or bits*d*d*8>_CACHE_BYTES:return _polynomial(rec,indices,b,strategy,'matrix_safety_or_memory_cap')
    # Cost selection includes the uncached ladder. A small or scattered workload
    # does not have to pay the price of constructing a dense power ladder.
    cached=len(_CACHE.get((p,tuple(c)),[]));prep=(max(0,bits-max(cached,1))*d**3)+(d*d if not cached else 0)
    groups=_groups(unique,d,strategy=='independent');groupwork=_work(groups,d)
    legacy_est=sum(max(1,t.bit_length())*(d*(d+1)+(d+1)**2) for t in unique)
    if strategy=='auto' and (prep+groupwork>legacy_est or prep+groupwork>b.limit-b.used):return _polynomial(rec,indices,b,strategy,'dense_ladder_cost')
    if strategy=='independent' and prep+groupwork>b.limit-b.used:
        # Largest original-order prefix that fits the independent matrix budget.
        seen=set();cost=prep;count=0
        for t in xs:
            extra=1 if t in seen else t.bit_count()*d*d+1
            if cost+extra>b.limit-b.used:break
            seen.add(t);cost+=extra;count+=1
        if count==0:return [],{'method':'cached_independent','reason':'insufficient_budget_for_first_query','exact':True}
        unique=sorted(seen);groups=_groups(unique,d,True);groupwork=_work(groups,d)
    ans={};completed=[]
    try:
        ps=_powers(c,p,bits,b);init=np.asarray(data['initial'],dtype=np.int64);seeds=np.repeat(init[None,:],len(groups),axis=0)
        # Batch all window seeds across the same power ladder. No per-query matrix squaring.
        for k in range(bits):
            selected=[i for i,g in enumerate(groups) if (g[0]>>k)&1]
            if selected:
                b.charge('seed_madd',len(selected)*d*d);seeds[selected]=(seeds[selected]@ps[k])%p
        tail=ps[0][:,-1]
        for g,state in zip(groups,seeds):
            n=g[0];state=state.copy()
            for t in g:
                while n<t:
                    b.charge('recurrence_advance',d);v=int(state@tail%p)
                    state[:-1]=state[1:];state[-1]=v;n+=1
                b.charge('result_lookup');ans[t]=int(state[0])
            completed.append(g)
    except Exhausted:
        pass
    values=[]
    for t in xs:
        if t not in ans:break
        values.append(ans[t])
    return values,{'method':'cached_independent' if len(groups)==len(unique) else 'shared_recurrence_windows','unique_indices':len(unique),'duplicates':len(xs)-len(unique),'windows':len(groups),'completed_windows':len(completed),'ladder_bits':bits,'ladder_cached_before':cached,'estimated_prepare_work':prep,'estimated_query_work':groupwork,'estimated_independent_work':_work(_groups(unique,d,True),d),'exact':True}

# Lower-work exact alternative for cold/large ladders. It stores O(d log n)
# coefficients rather than O(d^2 log n) matrix elements. Python integers are
# used when the int64 convolution bound is not satisfied.
_POLY_CACHE=OrderedDict()
def _polynomial(rec,indices,b,strategy,reason):
    data=rec['body']['data'];p=data['model']['modulus'];c=data['coefficients'];d=len(c)-1;xs=list(map(int,indices));unique=sorted(set(xs));groups=_groups(unique,d,strategy=='independent');bits=max(1,max(unique,default=0).bit_length());key=(p,tuple(c));ps=_POLY_CACHE.pop(key,[]);_POLY_CACHE[key]=ps
    prep=max(0,bits-max(1,len(ps)))*2*d*d+(d if not ps else 0);work=sum(g[0].bit_count()*2*d*d+(g[-1]-g[0]+len(g))*d for g in groups)
    legacy_est=sum(max(1,t.bit_length())*(d*(d+1)+(d+1)**2) for t in unique)
    if strategy=='auto' and (prep+work>legacy_est or prep+work>b.limit-b.used):return _legacy(rec,indices,b,'cost_or_budget_fallback')
    safe=d*(p-1)**2<2**63;tail=c[:0:-1];init=data['initial'];a64=np.asarray(tail,dtype=np.int64) if safe else None
    def mul(a,z):
        b.charge('quotient_polynomial_products',2*d*d)
        if safe:
            y=np.convolve(np.asarray(a,dtype=np.int64),np.asarray(z,dtype=np.int64))%p
            for k in range(2*d-2,d-1,-1):y[k-d:k]=(y[k-d:k]-y[k]*a64)%p
            return y[:d].tolist()
        y=[0]*(2*d-1)
        for i,v in enumerate(a):
            for j,w in enumerate(z):y[i+j]+=v*w
        for k in range(2*d-2,d-1,-1):
            v=y[k]%p
            for j in range(d):y[k-d+j]-=v*tail[j]
        return [v%p for v in y[:d]]
    ans={};done=0
    try:
        if not ps:
            b.charge('quotient_initial',d);ps.append([(-c[1])%p] if d==1 else [0,1]+[0]*(d-2))
        while len(ps)<bits:ps.append(mul(ps[-1],ps[-1]))
        while sum(len(y)*len(y[0])*32 for y in _POLY_CACHE.values() if y)>_CACHE_BYTES:_POLY_CACHE.popitem(last=False)
        for g in groups:
            t=g[0];y=[1]+[0]*(d-1);n=t
            for k in range(t.bit_length()):
                if t>>k&1:y=mul(y,ps[k])
            for t in g:
                while n<t:
                    b.charge('quotient_advance',d);last=y[-1];y=[(v-last*w)%p for v,w in zip([0]+y[:-1],tail)];n+=1
                b.charge('quotient_observable',d);ans[t]=sum(v*w for v,w in zip(y,init))%p
            done+=1
    except Exhausted:pass
    out=[]
    for t in xs:
        if t not in ans:break
        out.append(ans[t])
    return out,{'method':'shared_quotient_polynomial_windows','selection_reason':reason,'exact':True,'windows':len(groups),'completed_windows':done,'unique_indices':len(unique),'duplicates':len(xs)-len(unique),'estimated_prepare_work':prep,'estimated_query_work':work,'safe_int64':safe}

def _legacy(rec,indices,b,method):
    out=[];seen={}
    try:
        for idx in indices:
            if idx not in seen:seen[idx]=claim_value(rec,idx,b)
            else:b.charge('result_lookup')
            out.append(seen[idx])
    except Exhausted:pass
    return out,{'method':method,'unique_indices':len(set(indices)),'duplicates':len(indices)-len(set(indices)),'exact':True}
