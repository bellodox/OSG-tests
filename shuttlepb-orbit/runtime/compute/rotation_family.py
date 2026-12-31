"""Bounded real RY/CX/CZ computational families.
Symbolic homogeneous state basis, observable projections, revision checkpoints,
causal-cone query deduplication and finite robust probe selection. Floating-point
results are NOT exact proof/interval certificates. No arbitrary code execution.
"""
from __future__ import annotations
import hashlib, math, os, re, tempfile
from pathlib import Path
from collections import Counter, OrderedDict
import numpy as np
from engine import req, integer, exact_keys, sha, capid, refs, record, Fault, Exhausted

KERNEL='rotation-family-1'
MAX_AXES=12
MAX_QUBITS=12
MAX_GATES=256
MAX_POINTS=2048
MAX_VALUES=16384
MAX_INTERNAL_POINTS=8192
MAX_BASIS=128
MAX_BASIS_ELEMENTS=524288
MAX_ASSET_BYTES=8*1024*1024
MAX_CHECKPOINT_BYTES=8*1024*1024
MAX_STORE_BYTES=256*1024*1024
TOL=1e-9
ANGLE_LIMIT=100_000_000  # integer microradians
AXIS_RE=r'^[a-z][a-z0-9_]{0,31}$'


def axis(x):
    req(type(x) is str and re.fullmatch(AXIS_RE,x) is not None,'Bad axis name');return x

def normalize_model(m):
    exact_keys(m,('kind','qubits','axes','gates','masks'))
    req(m['kind']=='rotation_family','Expected rotation family')
    n=integer(m['qubits'],1,MAX_QUBITS);axes=m['axes'];gs=m['gates'];masks=m['masks']
    req(type(axes) is list and len(axes)<=MAX_AXES and len(set(map(axis,axes)))==len(axes),'Invalid or duplicate axes')
    req(type(gs) is list and 0<=len(gs)<=MAX_GATES,'Invalid gate count')
    used=set()
    for g in gs:
        req(type(g) is dict,'Gate must be object');op=g.get('op')
        if op=='ry':
            req(('axis' in g)!=('angle_urad' in g),'RY requires exactly one fixed or variable angle')
            exact_keys(g,('op','target','axis') if 'axis' in g else ('op','target','angle_urad'))
            integer(g['target'],0,n-1)
            if 'axis' in g:used.add(axis(g['axis']));req(g['axis'] in axes,'Undeclared angle axis')
            else:integer(g['angle_urad'],-ANGLE_LIMIT,ANGLE_LIMIT)
        else:
            req(op in ('cx','cz'),'Only RY/CX/CZ supported');exact_keys(g,('op','control','target'));integer(g['target'],0,n-1);integer(g['control'],0,n-1);req(g['control']!=g['target'],'Control and target must differ')
    req(used==set(axes),'Unused axes are not allowed')
    validate_masks(masks,n)
    return m


def validate_masks(masks,n):
    req(type(masks) is list and 1<=len(masks)<=16,'Expected 1..16 diagonal Pauli masks');req(len(set(integer(x,0,(1<<n)-1) for x in masks))==len(masks),'Duplicate masks');return masks


def lift_model(m,lifts):
    import copy
    m=copy.deepcopy(normalize_model(m));seen=set()
    req(type(lifts) is list and len(lifts)<=MAX_AXES,'Too many lifted positions')
    for l in lifts:
        exact_keys(l,('gate','axis'));i=integer(l['gate'],0,len(m['gates'])-1);a=axis(l['axis']);g=m['gates'][i]
        req(i not in seen and g['op']=='ry' and 'angle_urad' in g,'Only distinct fixed RY gates can be lifted');seen.add(i)
        g.pop('angle_urad');g['axis']=a
        if a not in m['axes']:m['axes'].append(a)
    return normalize_model(m)


def lift_revisions(m,revisions):
    """Turn a finite collection of fixed-angle circuit edits into family axes.
    Caller supplies only patches; no requirement to predeclare varying slots."""
    normalize_model(m);req(type(revisions) is list and 1<=len(revisions)<=64,'Expected 1..64 revisions')
    positions=set();changes=[]
    for edits in revisions:
        req(type(edits) is list and len(edits)<=MAX_AXES,'Revision patch cap');row={}
        for p in edits:
            exact_keys(p,('gate','angle_urad'));i=integer(p['gate'],0,len(m['gates'])-1);g=m['gates'][i];req(g['op']=='ry' and 'angle_urad' in g and i not in row,'Revision edits must identify distinct fixed RY positions');row[i]=integer(p['angle_urad'],-ANGLE_LIMIT,ANGLE_LIMIT)
            if row[i]!=g['angle_urad']:positions.add(i)
        changes.append(row)
    lifts=[];names=set(m['axes'])
    for i in sorted(positions):
        a=f'edit_{i}'
        while a in names:a+='x'
        axis(a);names.add(a);lifts.append({'gate':i,'axis':a})
    model=lift_model(m,lifts)
    values=[{l['axis']:row.get(l['gate'],m['gates'][l['gate']]['angle_urad']) for l in lifts} for row in changes]
    return model,{'lifted_positions':lifts,'revision_assignments_urad':values}

def degrees(m,step=None):
    c=Counter(g.get('axis') for g in m['gates'][:step]);return [c[a] for a in m['axes']]


def support(m,mask):
    cone={q for q in range(m['qubits']) if mask>>q&1};dep=set();positions=[]
    for i in reversed(range(len(m['gates']))):
        g=m['gates'][i];qs={g['target']} if g['op']=='ry' else {g['target'],g['control']}
        if qs&cone:
            cone|=qs;positions.append(i)
            if 'axis' in g:dep.add(g['axis'])
    return [a for a in m['axes'] if a in dep], sorted(positions)


def cone_model(m,mask):
    """Backward observable cone, then renumber only required qubits. Safe for
    product |0> inputs and the local unitary gates in this typed model."""
    axes,positions=support(m,mask);gs=[m['gates'][i] for i in positions];qs={q for q in range(m['qubits']) if mask>>q&1}
    for g in gs:
        qs.add(g['target'])
        if 'control' in g:qs.add(g['control'])
    mapping={q:i for i,q in enumerate(sorted(qs))};gates=[]
    for g in gs:
        x={**g,'target':mapping[g['target']]}
        if 'control' in g:x['control']=mapping[g['control']]
        gates.append(x)
    reduced_mask=sum(1<<j for q,j in mapping.items() if mask>>q&1)
    return {'kind':'rotation_family','qubits':max(1,len(qs)),'axes':axes,'gates':gates,'masks':[reduced_mask]}

def symbolic_cost(m,expected_queries):
    d=degrees(m);D=1<<m['qubits'];B=math.prod(x+1 for x in d);terms=math.prod(2*x+1 for x in d)
    prop=sum(math.prod(x+1 for x in degrees(m,i))*D for i in range(len(m['gates'])));project=B*B*D*len(m['masks'])
    # Full coefficient storage still pays the full expansion; query cost only
    # includes structurally relevant parameter dimensions for each observable.
    perquery=sum(math.prod(2*d[m['axes'].index(a)]+1 for a in support(m,mask)[0]) for mask in m['masks'])
    fits=B<=MAX_BASIS and B*D<=MAX_BASIS_ELEMENTS and terms*len(m['masks'])*8<=MAX_ASSET_BYTES
    return {'basis':B,'terms':terms,'prepare':prop+project,'total':prop+project+expected_queries*perquery,'fits':fits,'per_query':perquery}

def prefix_hash(m,step):return sha({'qubits':m['qubits'],'gates':m['gates'][:step]})


def fixed_prefix(m):return next((i for i,g in enumerate(m['gates']) if 'axis' in g),len(m['gates']))


def basis_shape(m,step=None):return [r+1 for r in degrees(m,step)]+[1<<m['qubits']]


class Assets:
    """Immutable raw little-endian float64 assets, no pickle, no supplied paths.
    Publication is explicit. Registry CAS is performed separately; interrupted
    publications can leave bounded unreferenced assets, never a partial manifest.
    """
    def __init__(self,root):self.root=Path(root) if root is not None else None;self.staged={}
    def begin(self):self.staged={}
    def stage(self,z):
        a=np.ascontiguousarray(z,dtype='<f8');req(0<a.nbytes<=MAX_ASSET_BYTES and np.isfinite(a).all(),'Invalid numeric asset','SIZE_LIMIT');raw=a.tobytes();h=hashlib.sha256(raw).hexdigest();self.staged[h]=raw
        req(sum(map(len,self.staged.values()))<=MAX_CHECKPOINT_BYTES+2*MAX_ASSET_BYTES,'Staged asset size cap','SIZE_LIMIT')
        return {'digest':h,'shape':list(a.shape),'bytes':len(raw)}
    def validate_descriptor(self,d):
        exact_keys(d,('digest','shape','bytes'));capid(d['digest']);s=d['shape'];req(type(s) is list and 1<=len(s)<=MAX_AXES+1,'Bad asset shape');n=math.prod(integer(x,1,1<<MAX_QUBITS) for x in s)*8;req(type(d['bytes']) is int and n==d['bytes'] and 0<n<=MAX_ASSET_BYTES,'Bad asset length')
    def read(self,d):
        self.validate_descriptor(d);h=d['digest'];raw=self.staged.get(h)
        if raw is None:
            req(self.root is not None,'Persistent asset store unavailable','NOT_FOUND');p=self.root/(h+'.f64')
            try:
                fd=os.open(p,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
                with os.fdopen(fd,'rb') as f:raw=f.read(d['bytes']+1)
            except OSError:raise Fault('VERIFY_FAILED','Missing or unreadable numeric asset')
        req(len(raw)==d['bytes'] and hashlib.sha256(raw).hexdigest()==h,'Numeric asset digest mismatch','VERIFY_FAILED')
        z=np.frombuffer(raw,dtype='<f8').reshape(d['shape']);req(np.isfinite(z).all(),'Nonfinite asset','VERIFY_FAILED');return z
    def persist(self):
        req(self.root is not None,'Cannot publish assets in in-memory registry','PUBLICATION_DISABLED');self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        req(not self.root.is_symlink(),'Asset directory must not be a symlink','STORE_ERROR')
        used=sum(p.stat().st_size for p in self.root.glob('*.f64') if p.is_file());extra=sum(len(raw) for h,raw in self.staged.items() if not (self.root/(h+'.f64')).exists());req(used+extra<=MAX_STORE_BYTES,'Asset store capacity reached','CAPACITY')
        for h,raw in self.staged.items():
            p=self.root/(h+'.f64')
            if p.exists():
                req(not p.is_symlink() and p.stat().st_size==len(raw) and hashlib.sha256(p.read_bytes()).hexdigest()==h,'Existing asset is corrupt','VERIFY_FAILED');continue
            fd,tmp=tempfile.mkstemp(prefix='.stage-',dir=self.root)
            try:
                with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
                os.replace(tmp,p)
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
        if hasattr(os,'O_DIRECTORY'):
            fd=os.open(self.root,os.O_DIRECTORY)
            try:os.fsync(fd)
            finally:os.close(fd)


class Kernel:
    def __init__(self,m):
        self.m=m;self.n=m['qubits'];self.D=1<<self.n;self.axes=m['axes'];self.idx=np.arange(self.D)
        self.pairs=[(self.idx[self.idx&(1<<q)==0],self.idx[self.idx&(1<<q)!=0]) for q in range(self.n)]
        self.maps={}
        for g in m['gates']:
            if g['op'] in ('cx','cz'):
                a,z=g['control'],g['target'];k=(g['op'],a,z)
                self.maps[k]=self.idx^(((self.idx>>a)&1)<<z) if g['op']=='cx' else 1-2*(((self.idx>>a)&1)*((self.idx>>z)&1))
    def start(self):
        z=np.zeros([1]*len(self.axes)+[self.D]);z.flat[0]=1;return z
    def obs(self,mask):return np.array([1-2*((int(i)&mask).bit_count()%2) for i in self.idx],dtype=float)
    def apply(self,z,g,b,angles=None):
        # z is a matrix of real statevectors, or coefficient statevectors.
        b.charge('gate_state_elements',z.size);op=g['op'];q=g['target']
        if op=='cx':return z[:,self.maps[op,g['control'],q]]
        if op=='cz':return z*self.maps[op,g['control'],q]
        a=(angles[:,self.axes.index(g['axis'])]/1e6)[:,None] if 'axis' in g else g['angle_urad']/1e6
        c=np.cos(a/2);s=np.sin(a/2);i,j=self.pairs[q];r=np.empty_like(z);u=z[:,i];v=z[:,j];r[:,i]=c*u-s*v;r[:,j]=s*u+c*v;return r
    def advance(self,z,g,b):
        shape=z.shape;f=z.reshape(-1,self.D)
        if 'axis' not in g:return self.apply(f,g,b).reshape(shape)
        b.charge('symbolic_gate_elements',z.size);i,j=self.pairs[g['target']];w=np.empty_like(f);w[:,i]=-f[:,j];w[:,j]=f[:,i];ax=self.axes.index(g['axis']);new=list(shape);new[ax]+=1
        req(math.prod(new)<=MAX_BASIS_ELEMENTS,'Symbolic basis exceeds memory cap','SIZE_LIMIT')
        r=np.zeros(new);sl=[slice(None)]*len(shape);sl[ax]=slice(0,shape[ax]);r[tuple(sl)]+=z;sl[ax]=slice(1,None);r[tuple(sl)]+=w.reshape(shape);return r
    def project(self,z,masks,b):
        shape=z.shape[:-1];B=math.prod(shape);v=z.reshape(B,self.D);outshape=tuple(2*s-1 for s in shape)
        b.charge('observable_contraction',len(masks)*B*B*self.D)
        if shape:
            ix=np.indices(shape).reshape(len(shape),-1).T;acc=np.ravel_multi_index((ix[:,None,:]+ix[None,:,:]).reshape(-1,len(shape)).T,outshape)
        else:acc=np.zeros(1,dtype=int)
        h=np.zeros((math.prod(outshape),len(masks)))
        for i,mask in enumerate(masks):np.add.at(h[:,i],acc,((v*self.obs(mask))@v.T).reshape(-1))
        return h.reshape(outshape+(len(masks),))
    def direct(self,points,masks,b,prefix=None,step=0):
        pts=np.asarray(points,dtype=np.int64).reshape(len(points),len(self.axes));out=[]
        if prefix is None:prefix=self.start().reshape(-1);step=0
        for start in range(0,len(pts),32):
            a=pts[start:start+32];z=np.repeat(prefix[None,:],len(a),axis=0)
            for g in self.m['gates'][step:]:z=self.apply(z,g,b,a)
            b.charge('observable_direct',len(a)*len(masks)*self.D);out.append((z*z)@np.column_stack([self.obs(m) for m in masks]))
        return np.concatenate(out,axis=0)


def independent_direct(m,points,masks,b):
    """Independent reference: tensor axis rotation, index permutation, signed
    parity projection; does not use symbolic basis or the cached gate kernel."""
    n=m['qubits'];D=1<<n;idx=np.arange(D);out=[]
    for row in points:
        amap=dict(zip(m['axes'],row));z=np.zeros(D);z[0]=1.
        for g in m['gates']:
            b.charge('reference_gate_elements',D);q=g['target'];op=g['op']
            if op=='ry':
                a=amap[g['axis']] if 'axis' in g else g['angle_urad'];c=math.cos(a/2e6);s=math.sin(a/2e6);t=np.moveaxis(z.reshape((2,)*n),n-1-q,0)
                z=np.moveaxis((np.array([[c,-s],[s,c]])@t.reshape(2,-1)).reshape(t.shape),0,n-1-q).reshape(-1)
            else:
                control=g['control'];active=(idx&(1<<control))!=0
                if op=='cx':z=z[idx^np.where(active,1<<q,0)]
                else:z=np.where(active&((idx&(1<<q))!=0),-z,z)
        b.charge('reference_observable_elements',len(masks)*D);sq=z*z
        out.append([float(sum(sq[i]*(1-2*((i&mask).bit_count()%2)) for i in range(D))) for mask in masks])
    return np.asarray(out)


def validate_points(m,points,masks,internal=False):
    maxp=MAX_INTERNAL_POINTS if internal else MAX_POINTS
    req(type(points) is list and 1<=len(points)<=maxp,'Point count outside limit');validate_masks(masks,m['qubits']);req(len(points)*len(masks)<=MAX_VALUES*2 if internal else len(points)*len(masks)<=MAX_VALUES,'Too many observable values','SIZE_LIMIT')
    for row in points:
        req(type(row) is list and len(row)==len(m['axes']),'Each angle row must match declared axis order')
        for a in row:integer(a,-ANGLE_LIMIT,ANGLE_LIMIT)
    return points


def weights(a,d):
    a=np.asarray(a,dtype=float)[:,None]/2e6;k=np.arange(d+1)[None,:];return np.cos(a)**(d-k)*np.sin(a)**k


def eval_coeff(h,m,points,masks,b):
    # Backward support is exact structural information. Set irrelevant axes to
    # zero and evaluate each unique relevant assignment once. No rounded keys.
    ans=np.empty((len(points),len(masks)));unique_total=0;terms_total=0
    for j,mask in enumerate(masks):
        b.charge('dependency_analysis',len(m['gates']));dep,_=support(m,mask);keep=[m['axes'].index(a) for a in dep];pmap={};inverse=[]
        for row in points:
            k=tuple(row[i] for i in keep)
            if k not in pmap:pmap[k]=len(pmap)
            inverse.append(pmap[k])
        keys=list(pmap);coeff=h[tuple(slice(None) if i in keep else 0 for i in range(len(m['axes'])))+(j,)]
        terms=int(np.size(coeff));b.charge('symbolic_query_terms',terms*len(keys));b.charge('result_lookup',len(points));unique_total+=len(keys);terms_total+=terms*len(keys)
        if not keep:y=np.full(len(keys),float(coeff))
        else:
            a=np.asarray(keys,dtype=np.int64);y=[]
            for st in range(0,len(keys),128):
                x=a[st:st+128];w=weights(x[:,0],coeff.shape[0]-1)
                for i in range(1,len(keep)):w=(w[:,:,None]*weights(x[:,i],coeff.shape[i]-1)[:,None,:]).reshape(len(x),-1)
                y.extend((w@coeff.reshape(-1)).tolist())
            y=np.asarray(y)
        ans[:,j]=y[inverse]
    return ans,{'unique_observable_assignments':unique_total,'requested_observable_values':len(points)*len(masks),'query_terms':terms_total,'support_deduplication':len(points)*len(masks)-unique_total}


def validate_manifest(rec,previous,assets,b,full=False):
    exact_keys(rec,('id','body'));body=rec['body'];exact_keys(body,('version','kind','data','depends_on','context_refs'));req(type(body['version']) is int and body['version']==1 and body['kind']=='rotation_family' and sha(body)==rec['id'],'Family manifest digest mismatch','VERIFY_FAILED');capid(rec['id']);req(refs(body['context_refs'])==body['context_refs'],'Bad context provenance');d=body['data'];exact_keys(d,('model','kernel','representation','degrees','supports','basis','response','checkpoints','reused_prefix_gates','sample_checks','components'))
    m=normalize_model(d['model']);req(d['kernel']==KERNEL and d['representation'] in ('symbolic','factorized','direct'),'Unknown family representation','VERIFY_FAILED');req(d['degrees']==degrees(m),'Family degree mismatch','VERIFY_FAILED');req(d['supports']==[support(m,x)[0] for x in m['masks']],'Incorrect dependency support','VERIFY_FAILED');integer(d['sample_checks'],1,8)
    if d['representation']=='symbolic':
        req(d['basis']['shape']==basis_shape(m) and d['response']['shape']==[2*r+1 for r in degrees(m)]+[len(m['masks'])],'Family asset shape mismatch','VERIFY_FAILED');assets.validate_descriptor(d['basis']);assets.validate_descriptor(d['response'])
        if full:assets.read(d['basis']);assets.read(d['response'])
    else:req(d['basis'] is None and d['response'] is None,'Non-full representation must not claim a full basis')
    comps=d['components'];req(type(comps) is list,'Invalid components')
    if d['representation']=='factorized':
        req([x['mask'] for x in comps]==m['masks'],'Component mask mismatch','VERIFY_FAILED')
        for c in comps:
            exact_keys(c,('mask','model_hash','response'));cm=cone_model(m,c['mask']);req(c['model_hash']==sha(cm) and c['response']['shape']==[2*x+1 for x in degrees(cm)]+[1],'Component model or shape mismatch','VERIFY_FAILED');assets.validate_descriptor(c['response'])
            if full:assets.read(c['response'])
    else:req(not comps,'Unexpected factorized components','VERIFY_FAILED')
    cps=d['checkpoints'];req(type(cps) is list and len(cps)<=32,'Checkpoint count cap');steps=[];total=0
    for cp in cps:
        exact_keys(cp,('step','prefix_hash','asset'));i=integer(cp['step'],0,len(m['gates']));steps.append(i);req(cp['prefix_hash']==prefix_hash(m,i) and cp['asset']['shape']==basis_shape(m,i),'Invalid checkpoint dependency','VERIFY_FAILED');assets.validate_descriptor(cp['asset']);total+=cp['asset']['bytes']
        if full:assets.read(cp['asset'])
    req(steps==sorted(set(steps)) and total<=MAX_CHECKPOINT_BYTES,'Checkpoint ordering/cap error','VERIFY_FAILED');req(fixed_prefix(m) in steps,'Missing fixed prefix checkpoint','VERIFY_FAILED');deps=body['depends_on'];req(type(deps) is list and len(deps)<=1,'Family supports at most one revision dependency');reused=integer(d['reused_prefix_gates'],0,len(m['gates']))
    if deps:
        capid(deps[0]);req(deps[0] in previous,'Missing revision dependency','VERIFY_FAILED');parent=previous[deps[0]]['body'];req(parent['kind']=='rotation_family' and reused>0,'Invalid revision parent','VERIFY_FAILED');old=parent['data'];req(any(x['step']==reused and x['prefix_hash']==prefix_hash(m,reused) for x in old['checkpoints']),'No matching parent checkpoint','VERIFY_FAILED')
    else:req(reused==0,'Unbound checkpoint reuse','VERIFY_FAILED')
    b.charge('family_manifest_checks',1+len(m['gates'])+len(cps))


def align_checkpoint(z,old_axes,new_axes):
    # New axes which did not occur in the prefix have degree zero. Retain the
    # actual old axis ordering through an explicit permutation/reshape.
    used=[a for i,a in enumerate(old_axes) if z.shape[i]>1]
    if not set(used)<=set(new_axes):return None
    z=z[tuple(slice(None) if a in used else 0 for a in old_axes)+(slice(None),)]
    ordered=[a for a in new_axes if a in used];order=[used.index(a) for a in ordered]+[len(used)];z=z.transpose(order)
    shape=[z.shape[ordered.index(a)] if a in ordered else 1 for a in new_axes]+[z.shape[-1]];return z.reshape(shape)


def compile_family(m,assets,b,mode='family_auto',expected_queries=128,parent=None,context=()):
    m=normalize_model(m);k=Kernel(m);ds=degrees(m);D=k.D;N=len(m['gates']);prefix=fixed_prefix(m)
    cost=symbolic_cost(m,expected_queries);B=cost['basis'];terms=cost['terms'];estimate=cost['total'];fits=cost['fits']
    cones=[cone_model(m,mask) for mask in m['masks']];cone_costs=[symbolic_cost(cm,expected_queries) for cm in cones];factor_prepare=prefix*D+sum(x['prepare'] for x in cone_costs);factor_total=prefix*D+sum(x['total'] for x in cone_costs);factor_fits=all(x['fits'] for x in cone_costs) and sum(x['terms']*8 for x in cone_costs)<=MAX_ASSET_BYTES
    direct_est=(prefix+expected_queries*(N-prefix+len(m['masks'])))*D
    # Include independent sample admission and a conservative preparation budget.
    reserve=4*(N+len(m['masks']))*D
    choices=[(direct_est,'direct')]
    if fits and cost['prepare']+reserve<b.limit-b.used:choices.append((estimate,'symbolic'))
    if factor_fits and factor_prepare+reserve<b.limit-b.used:choices.append((factor_total,'factorized'))
    rep=min(choices)[1] if mode=='family_auto' else mode.removeprefix('family_');symbolic=rep=='symbolic';factorized=rep=='factorized'
    req(not symbolic or fits,'Symbolic expansion cap exceeded; use family_auto or family_direct','SIZE_LIMIT');req(not factorized or factor_fits,'Observable cone expansion cap exceeded; use family_auto or family_direct','SIZE_LIMIT')
    stop=N if symbolic else prefix;z=k.start();start=0;deps=[];checkpoints=[];cp_bytes=0
    # Always retain the fixed prefix; select revision checkpoints conservatively.
    if parent:
        old=parent['body']['data'];om=old['model']
        if om['qubits']==m['qubits']:
            common=0
            for a,c in zip(om['gates'],m['gates']):
                if a!=c:break
                common+=1
            candidates=[cp for cp in old['checkpoints'] if 0<cp['step']<=min(common,stop) and cp['prefix_hash']==prefix_hash(m,cp['step'])]
            for cp in reversed(candidates):
                az=align_checkpoint(assets.read(cp['asset']),om['axes'],m['axes'])
                if az is not None and list(az.shape)==basis_shape(m,cp['step']):z=az;start=cp['step'];deps=[parent['id']];break
            # Retain/reuse earlier compatible checkpoints too, including fixed prefix.
            if start:
                for cp in candidates:
                    if cp['step']>start:continue
                    az=align_checkpoint(assets.read(cp['asset']),om['axes'],m['axes'])
                    if az is None or list(az.shape)!=basis_shape(m,cp['step']):continue
                    if cp_bytes+az.nbytes<=MAX_CHECKPOINT_BYTES:
                        checkpoints.append({'step':cp['step'],'prefix_hash':prefix_hash(m,cp['step']),'asset':assets.stage(az)});cp_bytes+=az.nbytes
    # Ensure fixed prefix is not skipped: a changed parameter declaration may
    # make the new fixed-prefix boundary earlier than the reused checkpoint.
    if start>prefix and not any(cp['step']==prefix for cp in checkpoints):z=k.start();start=0;deps=[];checkpoints=[];cp_bytes=0
    def keep(i,z):
        nonlocal cp_bytes
        if any(cp['step']==i for cp in checkpoints):return
        if cp_bytes+z.nbytes>MAX_CHECKPOINT_BYTES or len(checkpoints)>=32:return
        checkpoints.append({'step':i,'prefix_hash':prefix_hash(m,i),'asset':assets.stage(z)});cp_bytes+=z.nbytes
    for i in range(start,stop):
        if i==prefix or i%16==0 or 'axis' in m['gates'][i]:keep(i,z)
        z=k.advance(z,m['gates'][i],b)
    if stop==prefix:keep(prefix,z)
    if symbolic and prefix==N:keep(prefix,z)
    if prefix==0 and not any(cp['step']==0 for cp in checkpoints):keep(0,k.start())
    req(any(cp['step']==prefix for cp in checkpoints),'Fixed prefix not retained','SIZE_LIMIT')
    h=k.project(z,m['masks'],b) if symbolic else None
    basis=assets.stage(z) if symbolic else None;response=assets.stage(h) if symbolic else None;components=[];component_arrays=[]
    if factorized:
        for mask,cm in zip(m['masks'],cones):
            ck=Kernel(cm);cz=ck.start()
            for g in cm['gates']:cz=ck.advance(cz,g,b)
            ch=ck.project(cz,cm['masks'],b);component_arrays.append(ch);components.append({'mask':mask,'model_hash':sha(cm),'response':assets.stage(ch)})
    # Numerical admission check over deterministic independently generated samples.
    rng=np.random.default_rng(int(sha(m)[:16],16));samples=[[0]*len(m['axes'])]+rng.integers(-3_000_000,3_000_001,size=(3,len(m['axes']))).tolist()
    ref=independent_direct(m,samples,m['masks'],b)
    if symbolic:pred=eval_coeff(h,m,samples,m['masks'],b)[0]
    elif factorized:
        pred=np.column_stack([eval_coeff(ch,cm,[[row[m['axes'].index(a)] for a in cm['axes']] for row in samples],cm['masks'],b)[0][:,0] for ch,cm in zip(component_arrays,cones)])
    else:pred=k.direct(samples,m['masks'],b,z.reshape(-1),prefix)
    err=float(np.max(np.abs(ref-pred)));req(err<=TOL,'Family numerical cross-check failed','VERIFY_FAILED')
    d={'model':m,'kernel':KERNEL,'representation':rep,'degrees':ds,'supports':[support(m,x)[0] for x in m['masks']],'basis':basis,'response':response,'components':components,'checkpoints':sorted(checkpoints,key=lambda x:x['step']),'reused_prefix_gates':start,'sample_checks':len(samples)}
    rec=record('rotation_family',d,deps,context)
    return rec,{'method':rep,'basis_vectors':B if symbolic else sum(x['basis'] for x in cone_costs) if factorized else 0,'coefficient_terms_per_observable':terms if symbolic else None,'full_expansion_basis_vectors':B,'component_qubits':[x['qubits'] for x in cones] if factorized else [],'estimated_symbolic_work':estimate,'estimated_factorized_work':factor_total,'estimated_direct_work':direct_est,'symbolic_feasible':fits,'factorized_feasible':factor_fits,'expected_queries':expected_queries,'reused_prefix_gates':start,'checkpoint_count':len(checkpoints),'max_admission_sample_error':err,'checked_samples':len(samples),'asset_bytes_referenced':sum(x['asset']['bytes'] for x in checkpoints)+(basis['bytes']+response['bytes'] if symbolic else sum(x['response']['bytes'] for x in components))}


_PROJECT_CACHE=OrderedDict()
def resolve_family(rec,assets,points,masks,b,method='auto',internal=False):
    d=rec['body']['data'];m=d['model'];validate_points(m,points,masks,internal)
    req(method!='symbolic' or d['representation'] in ('symbolic','factorized'),'No symbolic response stored')
    if d['representation']=='symbolic' and method!='direct':
        if masks==m['masks']:h=assets.read(d['response']);projection='retained_response'
        else:
            key=(d['basis']['digest'],tuple(d['basis']['shape']),tuple(masks));h=_PROJECT_CACHE.pop(key,None)
            if h is None:h=Kernel(m).project(assets.read(d['basis']),masks,b);projection='new_observable_projection'
            else:projection='cached_observable_projection'
            _PROJECT_CACHE[key]=h
            while sum(x.nbytes for x in _PROJECT_CACHE.values())>8*1024*1024:_PROJECT_CACHE.popitem(last=False)
        y,plan=eval_coeff(h,m,points,masks,b);plan.update(method='symbolic_response',projection=projection)
    elif d['representation']=='factorized' and method!='direct':
        by_mask={c['mask']:c for c in d['components']};ys=[];unique=0;work=0;methods=[]
        for mask in masks:
            cm=cone_model(m,mask);pp=[[row[m['axes'].index(a)] for a in cm['axes']] for row in points]
            if mask in by_mask:
                h=assets.read(by_mask[mask]['response']);yy,sub=eval_coeff(h,cm,pp,cm['masks'],b);methods.append('retained_component');unique+=sub['unique_observable_assignments'];work+=sub['query_terms']
            else:
                # New observable: compute only its cone. Do not silently add an
                # unverified or unbounded symbolic asset to the registry.
                keys={};order=[]
                for row in pp:
                    t=tuple(row)
                    if t not in keys:keys[t]=len(keys)
                    order.append(keys[t])
                yy=Kernel(cm).direct(list(map(list,keys)),cm['masks'],b)[order];unique+=len(keys);methods.append('new_observable_direct_cone')
            ys.append(yy[:,0])
        y=np.column_stack(ys);plan={'method':'factorized_observable_response','components':methods,'unique_observable_assignments':unique,'requested_observable_values':len(points)*len(masks),'support_deduplication':len(points)*len(masks)-unique,'query_terms':work}
    else:
        pmap={};ix=[]
        for row in points:
            key=tuple(row)
            if key not in pmap:pmap[key]=len(pmap)
            ix.append(pmap[key])
        cp=next(x for x in d['checkpoints'] if x['step']==fixed_prefix(m));z=assets.read(cp['asset']).reshape(-1);y=Kernel(m).direct(list(map(list,pmap)),masks,b,z,cp['step'])[ix];plan={'method':'prefix_cached_direct','unique_points':len(pmap),'duplicate_points':len(points)-len(pmap)}
    req(np.isfinite(y).all() and np.max(np.abs(y))<=1+TOL,'Nonfinite or invalid observable result','VERIFY_FAILED')
    return y,plan


def make_receipt(rec,points,masks,values):
    # Float receipts are content-addressed within Python's canonical JSON;
    # portability of hash serialization is not an interval correctness proof.
    body={'kind':'rotation_numeric_receipt','version':1,'capability_id':rec['id'],'model':rec['body']['data']['model'],'points':points,'masks':masks,'values':values.tolist()};return {'id':sha(body),**body}


def verify_receipt(r,b):
    exact_keys(r,('id','kind','version','capability_id','model','points','masks','values'));capid(r['id']);capid(r['capability_id']);req(r['kind']=='rotation_numeric_receipt' and r['version']==1 and sha({k:v for k,v in r.items() if k!='id'})==r['id'],'Numeric receipt digest mismatch','VERIFY_FAILED');m=normalize_model(r['model']);pts=validate_points(m,r['points'],r['masks']);v=r['values'];req(type(v) is list and len(v)==len(pts) and all(type(row) is list and len(row)==len(r['masks']) and all(type(x) in (float,int) and math.isfinite(x) and abs(x)<=1+TOL for x in row) for row in v),'Bad numeric result')
    ref=independent_direct(m,pts,r['masks'],b);err=float(np.max(np.abs(ref-np.array(v))));req(err<=TOL,'Independent numerical result mismatch','VERIFY_FAILED');return {'status':'numerically_checked','verified':False,'numerical_check_passed':True,'exact_proof':False,'checked_values':int(ref.size),'max_abs_error':err,'tolerance':TOL,'receipt_id':r['id'],'capability_id_label_authenticated':False,'verification':'independent_direct_model_relative'}


_PROBE_CACHE=OrderedDict()

def probe_plan(rec,assets,spec,b):
    """Minimum fixed separating set when size 1 or 2 is demonstrated; otherwise
    greedy set cover with explicit lower/upper bounds. Adaptive next probe is
    minimax over overlapping predicted intervals. All claims conditional on
    caller's error envelope; no rigorous floating-point enclosures."""
    exact_keys(spec,('unknown_axes','hypotheses','probe_points','masks','noise_ppb'),('model_margin_ppb','observations'))
    m=rec['body']['data']['model'];axes=m['axes'];unknown=spec['unknown_axes'];req(type(unknown) is list and 1<=len(unknown)<=len(axes) and len(set(unknown))==len(unknown) and set(unknown)<=set(axes),'Invalid unknown axes');known=[a for a in axes if a not in unknown]
    hs=spec['hypotheses'];ps=spec['probe_points'];masks=validate_masks(spec['masks'],m['qubits']);req(type(hs) is list and 2<=len(hs)<=64 and type(ps) is list and 1<=len(ps)<=128 and len(ps)*len(masks)<=256 and len(hs)*len(ps)*len(masks)<=MAX_VALUES*2,'Probe workload cap','SIZE_LIMIT')
    for rows,width in ((hs,len(unknown)),(ps,len(known))):
        req(all(type(row) is list and len(row)==width for row in rows),'Probe axis width mismatch')
        for row in rows:
            for a in row:integer(a,-ANGLE_LIMIT,ANGLE_LIMIT)
    req(len(set(map(tuple,hs)))==len(hs),'Duplicate hypotheses');radius=(integer(spec['noise_ppb'],0,1_000_000_000)+integer(spec.get('model_margin_ppb',1),0,1_000_000_000))/1e9
    H=len(hs);M=len(ps)*len(masks)
    # The predicted observations do not depend on measurements received later
    # or the noise threshold. Keep the table, not a second copy of the circuit.
    key=sha({'capability_id':rec['id'],'unknown_axes':unknown,'hypotheses':hs,'probe_points':ps,'masks':masks});cached=_PROBE_CACHE.pop(key,None)
    if cached is not None:
        pred=cached;_PROBE_CACHE[key]=pred;b.charge('probe_prediction_cache_hit');plan={'method':'retained_probe_predictions','cache_hit':True,'requested_observable_values':int(pred.size),'reused_prediction_values':int(pred.size),'unique_observable_assignments':0,'query_terms':0}
    else:
        points=[]
        for h in hs:
            for p in ps:
                values=dict(zip(unknown,h));values.update(zip(known,p));points.append([values[a] for a in axes])
        pred,plan=resolve_family(rec,assets,points,masks,b,internal=True);pred=pred.reshape(H,M);pred.setflags(write=False);_PROBE_CACHE[key]=pred
        while sum(x.nbytes for x in _PROBE_CACHE.values())>8*1024*1024:_PROBE_CACHE.popitem(last=False)
        plan['cache_hit']=False
    obs=spec.get('observations',[]);req(type(obs) is list and len(obs)<=256,'Too many observations');active=list(range(H));used=set()
    for o in obs:
        exact_keys(o,('probe','value_ppb'));j=integer(o['probe'],0,M-1);v=integer(o['value_ppb'],-2_000_000_000,2_000_000_000)/1e9;req(j not in used,'Duplicate observation');used.add(j);active=[i for i in active if abs(pred[i,j]-v)<=radius]
    if len(active)<=1:return {'status':'identified' if active else 'inconsistent','remaining_hypotheses':active,'minimum_additional_fixed_probes':0 if active else None,'error_radius_assumption':radius,'numeric_only':True,'prediction_plan':plan}
    pairs=[(i,j) for x,i in enumerate(active) for j in active[x+1:]];allmask=(1<<len(pairs))-1;covers={};rank=[]
    for j in range(M):
        if j in used:continue
        b.charge('probe_pair_comparisons',len(pairs));c=0
        for z,(i,k) in enumerate(pairs):
            if abs(pred[i,j]-pred[k,j])>2*radius:c|=1<<z
        if c and c not in covers:covers[c]=j
        a=sorted(float(pred[i,j]) for i in active);left=0;worst=0
        for right,v in enumerate(a):
            while v-a[left]>2*radius:left+=1
            worst=max(worst,right-left+1)
        rank.append((worst,-c.bit_count(),j))
    union=0
    for c in covers:union|=c
    candidates=sorted(covers,key=lambda c:(-c.bit_count(),covers[c]));selected=[];minimum=None;lb=None
    if union==allmask:
        lb=math.ceil(len(pairs)/max(c.bit_count() for c in candidates))
        if allmask in covers:selected=[covers[allmask]];minimum=1;lb=1
        else:
            # Search all distinct pair-coverage masks; equality of covers is enough
            # for nonadaptive robust pair separation. No claim beyond size 2.
            for i,c in enumerate(candidates):
                for e in candidates[i+1:]:
                    b.charge('probe_cover_pair')
                    if c|e==allmask:selected=[covers[c],covers[e]];minimum=2;lb=2;break
                if minimum:break
            if minimum is None:
                lb=max(3,lb);remaining=allmask
                while remaining:
                    c=max(candidates,key=lambda x:(x&remaining).bit_count());selected.append(covers[c]);remaining&=~c
                if len(selected)==lb:minimum=lb
    def describe(j):return {'probe':j,'known_axes':dict(zip(known,ps[j//len(masks)])),'mask':masks[j%len(masks)],'dependent_axes':support(m,masks[j%len(masks)])[0],'predictions':[{'hypothesis':i,'value':float(pred[i,j])} for i in active]}
    next_probe=describe(min(rank)[2]) if rank and min(rank)[0]<len(active) else None
    return {'status':'conditional_probe_plan' if union==allmask else 'not_fully_separable','remaining_hypotheses':active,'pairs':len(pairs),'separable_pairs':union.bit_count(),'minimum_additional_fixed_probes':minimum,'lower_bound_fixed_probes':lb,'upper_bound_fixed_probes':len(selected) if selected else None,'fixed_plan':[describe(j) for j in selected],'next_probe':next_probe,'error_radius_assumption':radius,'numeric_only':True,'claim_scope':'finite candidate set, allowed scalar probes, conditional interval separation; not an adaptive global optimum or rigorous numerical certificate','prediction_plan':plan}
