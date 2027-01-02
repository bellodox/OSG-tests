"""Typed active tools + local content-addressed dependency graph.
SQLite is a sidecar asset/capability registry, not the native OSG database.
"""
from __future__ import annotations
import math
import json
import sqlite3
from pathlib import Path
from engine import *
import rotation_family as rf
import itertools
import os
import compute5
import compute6
import flight
import mission
import proof_tasks
import proof_tools


ROOT='ROOT'

def head_value(x):
    if x==ROOT:return x
    return capid(x)

class Registry:
    def __init__(self,path):
        self.assets=rf.Assets(None if str(path)==':memory:' else str(path)+'.assets')
        self.db=sqlite3.connect(path,timeout=2)
        self.db.execute('PRAGMA foreign_keys=ON')
        tables={r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if tables and (tables!={'capability','dependency','meta'} or self.db.execute("SELECT value FROM meta WHERE key='format'").fetchone()!=('1',)):
            self.db.close();raise Fault('STORE_ERROR','Refusing to initialize or alter a non-compute database')
        # Existing registries are opened without repeated schema writes.
        if self.db.execute('PRAGMA journal_mode').fetchone()[0]!='wal':
            self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        if not tables:self.db.executescript('''
        CREATE TABLE IF NOT EXISTS capability(
          seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
          semantic TEXT NOT NULL, body TEXT NOT NULL, previous TEXT NOT NULL,
          revision TEXT UNIQUE NOT NULL);
        CREATE INDEX IF NOT EXISTS cap_semantic ON capability(kind,semantic);
        CREATE TABLE IF NOT EXISTS dependency(src TEXT NOT NULL REFERENCES capability(id),
          position INTEGER NOT NULL, dst TEXT NOT NULL REFERENCES capability(id),
          PRIMARY KEY(src,position));
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT OR IGNORE INTO meta VALUES('format','1');
        INSERT OR IGNORE INTO meta VALUES('head','ROOT');
        ''')
        req(self.db.execute("SELECT value FROM meta WHERE key='format'").fetchone()==('1',),'Unsupported local registry format','STORE_ERROR')
        self.db.commit()
    def check(self,rec,previous,b,full=False):
        if rec['body']['kind']=='rotation_family':rf.validate_manifest(rec,previous,self.assets,b,full=full)
        else:check_record(rec,previous,b)
    def close(self):self.db.close()
    def head(self):return self.db.execute("SELECT value FROM meta WHERE key='head'").fetchone()[0]
    def pending(self):
        row=self.db.execute("SELECT value FROM meta WHERE key='native_pending'").fetchone()
        return json.loads(row[0]) if row else None
    def set_pending(self,value):
        req(self.db.in_transaction,'Pending publication must be transactional','STORE_ERROR')
        if value is None:self.db.execute("DELETE FROM meta WHERE key='native_pending'")
        else:self.db.execute("INSERT INTO meta(key,value) VALUES('native_pending',?)",(canonical(value),))
    def count(self):return self.db.execute('SELECT count(*) FROM capability').fetchone()[0]
    def row(self,id):
        capid(id);row=self.db.execute('SELECT body FROM capability WHERE id=?',(id,)).fetchone()
        req(row is not None,'Capability not found','NOT_FOUND');return {'id':id,'body':json.loads(row[0])}
    def load(self,id,b,previous=None,active=None,*,_checked=None):
        previous={} if previous is None else previous;active=set() if active is None else active
        if id in previous:return previous[id]
        req(id not in active and len(active)<32 and len(previous)<MAX_BUNDLE,'Dependency cycle or proof closure limit','VERIFY_FAILED')
        b.charge('registry_reads');rec=self.row(id);active.add(id)
        try:
            deps=rec['body']['depends_on'];req(type(deps) is list and len(deps)<=2,'Invalid dependencies','VERIFY_FAILED')
            indexed=[r[0] for r in self.db.execute('SELECT dst FROM dependency WHERE src=? ORDER BY position',(id,))]
            req(indexed==deps,'Dependency index mismatch','VERIFY_FAILED')
            for d in deps:self.load(capid(d),b,previous,active,_checked=_checked)
            req(len(previous)<MAX_BUNDLE,'Proof closure limit','SIZE_LIMIT')
            self.check_exact_or_reuse(rec,previous,b,_checked);previous[id]=rec;return rec
        finally:active.remove(id)
    def lookup_program(self,target,b,previous):
        # Index is a hint, never a proof. Every reused program is independently checked.
        b.charge('registry_lookups');r=self.db.execute("SELECT id FROM capability WHERE kind='program' AND semantic=? ORDER BY seq LIMIT 1",(bytes(target).hex(),)).fetchone()
        if r is None:return None
        rec=self.load(r[0],b,previous);req(tuple(rec['body']['data']['table'])==target,'Semantic index mismatch','VERIFY_FAILED');return rec
    def program_ids(self,b,limit=96):
        b.charge('registry_lookups');return [r[0] for r in self.db.execute("SELECT id FROM capability WHERE kind='program' ORDER BY seq DESC LIMIT ?",(limit,))]
    def program_candidates(self,b,limit=96):
        # Indexed permutations are search hints, not proof. Verify the entire
        # selected dependency closure before producing any successful result.
        b.charge('registry_lookups')
        return self.db.execute("SELECT id,semantic FROM capability WHERE kind='program' ORDER BY seq DESC LIMIT ?",(limit,)).fetchall()
    def check_exact_or_reuse(self,rec,previous,b,checked,full=False):
        # Only an exact record checked in this invocation may skip math.
        # Resident bodies and dependency indexes are still read and compared.
        if (checked is not None and rec['body']['kind']!='rotation_family'
                and rec['id'] in checked and canonical(rec)==canonical(checked[rec['id']])):
            b.charge('verified_record_reuse')
        else:self.check(rec,previous,b,full=full)
    def publish(self,rec,expected,b,*,_restore_transaction=False,_checked=None):
        expected=head_value(expected);previous={}
        # Read/check proof closure before transaction; transaction checks all dependencies exist.
        for id in rec['body']['depends_on']:self.load(id,b,previous,_checked=_checked)
        self.check_exact_or_reuse(rec,previous,b,_checked,full=True);b.charge('publication')
        body=rec['body'];id=rec['id'];kind=body['kind'];encoded=canonical(body)
        req(len(encoded)<=65536,'Capability asset exceeds size limit','SIZE_LIMIT')
        semantic=bytes(body['data']['table']).hex() if kind=='program' else sha(body['data']['model'])
        try:
            if not _restore_transaction:self.db.execute('BEGIN IMMEDIATE')
            else:req(self.db.in_transaction,'Restore transaction required','STORE_ERROR')
            head=self.head()
            req(self.pending() is None,'Native publication pending; reconcile first','PENDING_PUBLICATION')
            old=self.db.execute('SELECT body,revision FROM capability WHERE id=?',(id,)).fetchone()
            if old:
                req(old[0]==encoded,'Conflicting capability body','VERIFY_FAILED')
                # Recompilation must not hide missing/corrupt previously published assets.
                if kind=='rotation_family':
                    staged=self.assets.staged;self.assets.staged={}
                    try:self.check(rec,previous,b,full=True)
                    finally:self.assets.staged=staged
                if not _restore_transaction:self.db.commit()
                return {'published':True,'idempotent':True,'capability_id':id,'commit':old[1],'head':head}
            req(head==expected,'Registry HEAD changed; review and retry','STALE_HEAD')
            req(self.count()<MAX_CAPS,'Local registry capacity reached','CAPACITY')
            if kind=='rotation_family':self.assets.persist()
            seq=self.count()+1;revision=sha({'seq':seq,'id':id,'previous':head})
            for dep in body['depends_on']:req(self.db.execute('SELECT 1 FROM capability WHERE id=?',(dep,)).fetchone() is not None,'Missing dependency','VERIFY_FAILED')
            self.db.execute('INSERT INTO capability VALUES(?,?,?,?,?,?,?)',(seq,id,kind,semantic,encoded,head,revision))
            for pos,dep in enumerate(body['depends_on']):self.db.execute('INSERT INTO dependency VALUES(?,?,?)',(id,pos,dep))
            self.db.execute("UPDATE meta SET value=? WHERE key='head'",(revision,))
            if not _restore_transaction:self.db.commit()
            return {'published':True,'idempotent':False,'capability_id':id,'commit':revision,'head':revision}
        except BaseException:
            self.db.rollback();raise
    def inventory(self,limit,after,at_head,b):
        # All rows are immutable; head pins an upper sequence bound for stable pages.
        at_head=self.head() if at_head is None else head_value(at_head)
        if at_head==ROOT:upper=0
        else:
            row=self.db.execute('SELECT seq FROM capability WHERE revision=?',(at_head,)).fetchone();req(row is not None,'Unknown registry revision','NOT_FOUND');upper=row[0]
        req(after<=upper,'Cursor exceeds pinned revision')
        rows=self.db.execute('SELECT seq,id,kind,body,revision FROM capability WHERE seq>? AND seq<=? ORDER BY seq LIMIT ?',(after,upper,limit)).fetchall()
        items=[]
        for seq,id,kind,body,revision in rows:
            b.charge('registry_reads');obj=json.loads(body);req(sha(obj)==id and obj['kind']==kind,'Inventory digest mismatch','VERIFY_FAILED')
            data=obj['data'];info={'kind':kind,'depends_on':obj['depends_on'],'context_refs':obj['context_refs']}
            if kind=='program':info['program_length']=len(data['word'])
            elif kind=='rotation_family':info.update(model_kind='rotation_family',qubits=data['model']['qubits'],axes=data['model']['axes'],representation=data['representation'],degrees=data['degrees'],verification='numeric_only')
            else:info.update(model_kind=data['model']['kind'],state_count=data['state_count']);info['recurrence_order']=len(data['coefficients'])-1 if kind=='recurrence' else None
            items.append({'seq':seq,'id':id,'commit':revision,**info})
        last=items[-1]['seq'] if items else after
        return {'head':at_head,'total':upper,'returned':len(items),'items':items,'next_after':last if last<upper else None,'complete':last==upper}
    def search(self,kind,semantic,limit,after,at_head,b):
        at_head=self.head() if at_head is None else head_value(at_head)
        if at_head==ROOT:upper=0
        else:
            row=self.db.execute('SELECT seq FROM capability WHERE revision=?',(at_head,)).fetchone()
            req(row is not None,'Unknown registry revision','NOT_FOUND');upper=row[0]
        req(after<=upper,'Cursor exceeds pinned revision')
        rows=self.db.execute('SELECT seq,id FROM capability WHERE kind=? AND semantic=? AND seq>? AND seq<=? ORDER BY seq LIMIT ?', (kind,semantic,after,upper,limit+1)).fetchall()
        matches=[]
        for seq,cid in rows[:limit]:
            r=self.load(cid,b,{});body=r['body'];data=body['data']
            actual=bytes(data['table']).hex() if kind=='program' else sha(data['model'])
            req(body['kind']==kind and actual==semantic,'Semantic index mismatch','VERIFY_FAILED')
            matches.append({'seq':seq,'capability_id':cid,'kind':kind,'depends_on':body['depends_on'],
                'context_refs':body['context_refs'],'representation':data.get('representation'),
                'verification':'manifest_structure_and_hash' if kind=='rotation_family' else 'exact_verified'})
        return {'head':at_head,'matches':matches,'next_after':matches[-1]['seq'] if len(rows)>limit else None,
                'complete':len(rows)<=limit,'context_refs_verified':False}
    def audit(self,b,*,_in_transaction=False,_verified_prefix=None,_collect=None):
        # Verify within one read transaction, preserving consistency across clients.
        if _in_transaction:req(self.db.in_transaction,'Audit transaction required','STORE_ERROR')
        else:self.db.execute('BEGIN')
        try:
            head=ROOT;previous={};n=0;edges=0;families=0
            for seq,id,kind,semantic,body,prev,revision in self.db.execute('SELECT seq,id,kind,semantic,body,previous,revision FROM capability ORDER BY seq'):
                b.charge('registry_reads');n+=1;obj=json.loads(body);rec={'id':id,'body':obj};self.check_exact_or_reuse(rec,previous,b,_verified_prefix,full=True);families+=int(kind=='rotation_family')
                req(seq==n and prev==head and revision==sha({'seq':seq,'id':id,'previous':head}),'Revision chain mismatch','VERIFY_FAILED')
                req(kind==obj['kind'],'Kind index mismatch','VERIFY_FAILED')
                expected=bytes(obj['data']['table']).hex() if kind=='program' else sha(obj['data']['model'])
                req(semantic==expected,'Semantic index mismatch','VERIFY_FAILED')
                indexed=[r[0] for r in self.db.execute('SELECT dst FROM dependency WHERE src=? ORDER BY position',(id,))]
                req(indexed==obj['depends_on'],'Dependency index mismatch','VERIFY_FAILED');edges+=len(indexed)
                previous[id]=rec;head=revision
            req(head==self.head() and edges==self.db.execute('SELECT count(*) FROM dependency').fetchone()[0],'Registry HEAD or edge mismatch','VERIFY_FAILED')
            if _collect is not None:_collect.update(previous)
            if not _in_transaction:self.db.commit()
            return {'verified':True,'head':head,'capabilities':n,'dependencies':edges,'exact_capabilities':n-families,'numeric_families':families,'numeric_verification':'manifest_and_asset_integrity_only','verification':'local_revision_integrity_exact_semantics_and_numeric_asset_hashes'}
        except BaseException:self.db.rollback();raise

# Strict JSON Schema input descriptions. Runtime checks mirror these constraints.
def obj(props,required=()):return {'type':'object','properties':props,'required':list(required),'additionalProperties':False}
def array(items,lo,hi):return {'type':'array','items':items,'minItems':lo,'maxItems':hi}
def sint(lo,hi):return {'type':'integer','minimum':lo,'maximum':hi}
def string(pattern=None):return {'type':'string',**({'pattern':pattern} if pattern else {})}
def enum(*values):return {'type':'string','enum':list(values)}
CID=string('^[0-9a-f]{64}$');HEAD=string('^(ROOT|[0-9a-f]{64})$');INDEX=string('^(0|[1-9][0-9]{0,59})$');P=sint(2,MAX_MOD);V=array(sint(0,MAX_MOD-1),1,32);PERM=array(sint(0,31),32,32);WORD=array(enum(*OPS),0,MAX_WORD)
MODEL={'oneOf':[obj({'kind':enum('binary_avoidance'),'patterns':array(string('^[01]{1,16}$'),1,16),'modulus':P},('kind','patterns','modulus')),obj({'kind':enum('linear_observable'),'matrix':array(V,1,32),'left':V,'right':V,'modulus':P},('kind','matrix','left','right','modulus'))]}
BUDGET=obj({'max_work':sint(1,30_000_000),'max_ms':sint(1,10000)})
REFS=array(obj({'domain':string('^[a-z0-9][a-z0-9._-]{0,63}$'),'graph_commit':string('^(ROOT|c[0-9a-f]{64})$'),'element_id':string('^[A-Za-z0-9:_.~-]{1,256}$')},('domain','graph_commit','element_id')),0,8)
PUB={'publish':{'type':'boolean','default':False},'expected_head':HEAD,'context_refs':REFS}
QUERY={'oneOf':[obj({'index':INDEX},('index',)),obj({'input':sint(0,31)},('input',))]}
DISCOVERY={'oneOf':[obj({'kind':enum('recurrence'),'model':MODEL},('kind','model')),obj({'kind':enum('recurrence_from_transition'),'capability_id':CID},('kind','capability_id')),obj({'kind':enum('program'),'left':PERM,'right':PERM,'proposal_word':WORD,'max_depth':sint(0,12),'reuse':{'type':'boolean','default':True}},('kind','left','right'))]}
PROBLEM={'oneOf':[obj({'kind':enum('scalar'),'model':MODEL,'index':INDEX,'method':enum('recurrence','direct')},('kind','model','index')),obj({'kind':enum('relation'),'left':PERM,'right':PERM,'word':WORD},('kind','left','right','word'))]}
# Tool bundle has a bounded, typed outer shape; inner proof bodies validated by engine.
BUNDLE=obj({'id':CID,'version':sint(1,1),'capabilities':array({'type':'object'},0,MAX_BUNDLE),'claims':array({'type':'object'},0,MAX_QUERY)},('id','version','capabilities','claims'))
ANGLE=sint(-rf.ANGLE_LIMIT,rf.ANGLE_LIMIT);AXIS=string(rf.AXIS_RE);MASKS=array(sint(0,(1<<rf.MAX_QUBITS)-1),1,16);ANGLE_ROW=array(ANGLE,0,rf.MAX_AXES)
GATE={'oneOf':[obj({'op':enum('ry'),'target':sint(0,rf.MAX_QUBITS-1),'angle_urad':ANGLE},('op','target','angle_urad')),obj({'op':enum('ry'),'target':sint(0,rf.MAX_QUBITS-1),'axis':AXIS},('op','target','axis')),obj({'op':enum('cx','cz'),'control':sint(0,rf.MAX_QUBITS-1),'target':sint(0,rf.MAX_QUBITS-1)},('op','control','target'))]}
FAMILY_MODEL=obj({'kind':enum('rotation_family'),'qubits':sint(1,rf.MAX_QUBITS),'axes':array(AXIS,0,rf.MAX_AXES),'gates':array(GATE,0,rf.MAX_GATES),'masks':MASKS},('kind','qubits','axes','gates','masks'))
LIFT=array(obj({'gate':sint(0,rf.MAX_GATES-1),'axis':AXIS},('gate','axis')),0,rf.MAX_AXES)
REVISIONS=array(array(obj({'gate':sint(0,rf.MAX_GATES-1),'angle_urad':ANGLE},('gate','angle_urad')),0,rf.MAX_AXES),1,64)
FAMILY_Q=obj({'angles_urad':ANGLE_ROW,'masks':MASKS,'method':enum('auto','direct','symbolic')},('angles_urad',))
FAMILY_TRANSFORM=obj({'model':FAMILY_MODEL,'representation':enum('family_auto','family_symbolic','family_factorized','family_direct'),'lift':LIFT,'revisions':REVISIONS,'base_capability_id':CID,'expected_queries':sint(1,1_000_000),'reuse':{'type':'boolean'},'budget':BUDGET,**PUB},('model','representation'))
PROBE_SPEC=obj({'unknown_axes':array(AXIS,1,rf.MAX_AXES),'hypotheses':array(ANGLE_ROW,2,64),'probe_points':array(ANGLE_ROW,1,128),'masks':MASKS,'noise_ppb':sint(0,1_000_000_000),'model_margin_ppb':sint(0,1_000_000_000),'observations':array(obj({'probe':sint(0,255),'value_ppb':sint(-2_000_000_000,2_000_000_000)},('probe','value_ppb')),0,256)},('unknown_axes','hypotheses','probe_points','masks','noise_ppb'))
FAMILY_EXPLORE=obj({'capability_id':CID,'points':array(ANGLE_ROW,1,rf.MAX_POINTS),'grid':array(obj({'axis':AXIS,'values':array(ANGLE,1,rf.MAX_POINTS)},('axis','values')),0,rf.MAX_AXES),'masks':MASKS,'method':enum('auto','direct','symbolic'),'offset':sint(0,rf.MAX_POINTS-1),'return_mode':enum('values','extrema'),'workload_id':CID,'budget':BUDGET},('capability_id',))
SCHEMAS={
 'osg_compute':obj({'problem':PROBLEM,'budget':BUDGET,'context_refs':REFS},('problem',)),
 'osg_discover':obj({'problem':DISCOVERY,'budget':BUDGET,**PUB},('problem',)),
 'osg_transform':{'oneOf':[obj({'model':MODEL,'representation':enum('transition','recurrence'),'budget':BUDGET,**PUB},('model','representation')),FAMILY_TRANSFORM]},
 'osg_compose':obj({'first':CID,'second':CID,'budget':BUDGET,**PUB},('first','second')),
 'osg_resolve':obj({'capability_id':CID,'query':{'oneOf':QUERY['oneOf']+[FAMILY_Q]},'budget':BUDGET},('capability_id','query')),
 'osg_explore':{'oneOf':[obj({'capability_id':CID,'queries':array(QUERY,1,MAX_QUERY),'offset':sint(0,MAX_QUERY-1),'strategy':enum('auto','legacy','independent','joint'),'workload_id':CID,'budget':BUDGET},('capability_id','queries')),FAMILY_EXPLORE,obj({'capability_id':CID,'probe_plan':PROBE_SPEC,'budget':BUDGET},('capability_id','probe_plan'))]},
 'osg_compute_publish':obj({'bundle':BUNDLE,'capability_id':CID,'publish':{'type':'boolean'},'expected_head':HEAD,'budget':BUDGET},('bundle','capability_id','publish','expected_head')),
 'osg_compute_verify':obj({'bundle':BUNDLE,'capability_id':CID,'numeric_receipt':{'type':'object'},'exact_receipt':{'type':'object'},'budget':BUDGET}),
 'osg_compute_inventory':obj({'action':enum('status','list','get','audit','search'),'kind':enum('transition','recurrence','program','rotation_family'),'model':{'oneOf':[MODEL,FAMILY_MODEL]},'table':PERM,'capability_id':CID,'limit':sint(1,50),'after':sint(0,MAX_CAPS),'at_head':HEAD,'budget':BUDGET},('action',)),
}
SCHEMAS.update({
 'osg_proof_task':obj({'statement':string(),'assumptions':array(string(),0,32),'imports':array(string(),0,32),'dependencies':array(string(),0,128),'pins':{'type':'object'},'source_receipt':CID,'budget':BUDGET},('statement','pins')),
 'osg_mathlib_find':obj({'query':string(),'catalog_id':CID,'offset':sint(0,10000),'limit':sint(1,50),'budget':BUDGET},('query',)),
 'osg_exact_find':obj({'kind':enum('field','polynomial_interval','adaptive_interval'),'model_id':CID,'receipt_id':CID,'limit':sint(1,20),'budget':BUDGET}),
 'osg_field':obj({'model':{'type':'object'},'model_id':CID,'evidence':{'type':'object'},'event':{'type':'object'},'budget':BUDGET}),
 'osg_interval':obj({'coefficients':array(array(string(),2,2),1,33),'domain':array(array(string(),2,2),2,2),'parts':sint(1,256),'adaptive':{'type':'boolean'},'tolerance':array(string(),2,2),'budget':BUDGET},('coefficients','domain')),
})
DESCRIPTIONS={
 'osg_exact_find':'Discover bounded local exact receipts by content-addressed mathematical model, kind or receipt ID; not a proof of semantic equivalence.',
 'osg_proof_task':'Prepare a content-addressed unproved theorem task with pinned Lean/Mathlib dependencies. External proof generation only; no execution.',
 'osg_mathlib_find':'Search the configured local version-pinned selective Mathlib theorem metadata catalog; results are not proofs.',
 'osg_field':'Exact binary factor-field partition and conditional event probability. Bounded variable elimination with canonical subproblem reuse; export receipt for native independent replay.',
 'osg_interval':'Certified rational polynomial enclosure via interval Horner evaluation and finite subdivision. Coefficients ascending, rationals as decimal string pairs. Export receipt for independent replay.',
 'osg_compute':'Compute an exact modular scalar sequence (binary forbidden patterns or linear observable) or check a supplied finite program relation. Returns a portable mathematical proof bundle; no persistence.',
 'osg_discover':'Discover a certified scalar recurrence from a model or stored transition capability, or synthesize an allowlisted 5-bit transformation with optional indexed reuse/proposed program. Unknown or exhausted search is not proof of impossibility. Optional explicit local publication.',
 'osg_transform':'Compile a certified transition/recurrence or a bounded RY/CX/CZ circuit family (angle microradians). Family_auto selects symbolic, factorized observable cones or direct; lift/revisions turn fixed angle edits into axes; base_capability_id reuses immutable prefix checkpoints. Optional explicit local publication. Circuit results are floating point, not exact proof.',
 'osg_compose':'Compose two verified stored finite-program capabilities, first then second. Returns new proof with dependency IDs. Optional explicit local publication.',
 'osg_resolve':'Resolve a stored recurrence index, finite-program input or rotation-family angles_urad in declared axis order. Exact bundles for discrete mathematics; numeric receipts for circuit observables.',
 'osg_explore':'Jointly resolve up to 2048 indices, inputs, angle points or a Cartesian angle grid with shared budget and continuation offset. For circuit families, probe_plan finds robust separating queries among finite hypotheses, conditional on numerical/noise assumptions. No publication.',
 'osg_compute_publish':'Explicitly publish a previously computed exact capability bundle at a reviewed registry HEAD. No synthesis retry; revalidates proof and resident dependencies.',
 'osg_compute_verify':'Check a proof bundle, stored capability or exact/numeric receipt (one target). Exact v5 receipt replay warms local derived computations; independent portable replay remains required for native admission. Distinct from OSG Cloud osg_verify, which checks graph integrity.',
 'osg_compute_inventory':'Status, revision-pinned listing, exact typed-model or program-table search, proof retrieval, or full local audit. Read-only; inventory is not itself proof until verified.',
}

SCHEMAS.update({
 'osg_cert_check':obj({'certificate':{'type':'object'},'seed':string(),'budget':BUDGET},('certificate',)),
 'osg_lean_graph':obj({'action':enum('scan','compare','plan_shards'),'root':string('^[a-z0-9][a-z0-9._-]{0,63}$'),'module':string(),'config':string(),'theorem':string(),'shards':sint(1,64),'budget':BUDGET},('action','root','module')),
 'osg_proof_ledger':obj({'action':enum('status','verify','get','list','append'),'claim':CID,'id':CID,'kind':enum('claim','declaration_graph','shard_plan','target','check_receipt','cert_check','review','trajectory_segment','physics_fact','interaction_bubble'),'body':{'type':'object'},'limit':sint(1,50),'after':sint(0,200000),'publish':{'type':'boolean','default':False},'expected_head':HEAD,'budget':BUDGET},('action',)),
})
DESCRIPTIONS.update({
 'osg_cert_check':'Exactly re-check a certificate produced by an external tool: rank_gfp (rank over GF(p) with minor and kernel), snf_z (Smith normal form with unimodular transforms), srs_matrix_natural / srs_matrix_arctic (natural or non-negative arctic matrix interpretation of a string rewriting system: which strict end-only rules can be removed) or srs_loop (an exactly replayed cycle w ->+ w) or identity_gfp (randomized identity test; refutes or finds no difference, never proves), or the physics facts plausibility_step (one trajectory segment is a possible free-flight step for declared vessel constants) and segment_separation (two segments stay apart, exact rational lower bound). Stateless; no persistence.',
 'osg_lean_graph':'Lexical scan of a Lean project under an operator-configured root: import closure, gap tokens (sorry, admit, native_decide, axiom, opaque), closure digest, a text pre-screen of a Comparator challenge against its solution, or a layered shard plan. Lean is not run; this is not verification.',
 'osg_proof_ledger':'Append-only hash-chained ledger linking claims to formal targets, check receipts and reviews, and trajectory segments to physics facts and interaction bubbles (a fact counts only if its certificate check was computed from exactly the cited segments). Read: status, verify, get, list. append needs local publication and the current ledger head. Receipts and reviews are unauthenticated assertions; status never exceeds what the receipts support.',
})

def number(lo=-1e30,hi=1e30):return {'type':'number','minimum':lo,'maximum':hi}
VEC=array(number(-1e18,1e18),3,3)
SCHEMAS['osg_flight']=obj({'bodies':array(obj({'gm':number(1.0,1e30),'r':VEC,'v':VEC},('gm',)),1,8),'vessel':obj({'r':VEC,'v':VEC},('r','v')),'seconds':number(0,3e7),'burn':obj({'dv_m_s':number(0,1e5),'mass_kg':number(1e-3,1e9),'thrust_n':number(1e-3,1e12),'exhaust_m_s':number(1,3e8),'direction':enum('prograde','retrograde','normal','antinormal','against_body'),'body':sint(0,7),'nose_out_rad':number(-0.5,0.5),'dry_kg':number(0,1e9)},('dv_m_s','mass_kg','thrust_n','exhaust_m_s','direction')),'watch':obj({'body':sint(1,7),'radius_m':number(0,1e10),'capture_peak_m':number(0,1e10)},('body','radius_m')),'stop_past':{'type':'boolean'},'budget':BUDGET},('bodies','vessel','seconds'))
DESCRIPTIONS['osg_flight']='Fly one vessel under the gravity of point masses (first body is the origin), with an optional engine burn first. Returns the end state, and for a watched body its angle ahead, the closest pass, the braking needed there to stay, and the orbit round it. Floating point Taylor integration with a hash receipt, not an exact proof.'

_F=SCHEMAS['osg_flight']['properties']
SYSTEM=obj({'bodies':_F['bodies'],'vessel':_F['vessel'],'watch':_F['watch']},('bodies','vessel','watch'))
PUSH=obj({'dv_m_s':number(0,1e5),'mass_kg':number(1e-3,1e9),'thrust_n':number(1e-3,1e12),'exhaust_m_s':number(1,3e8),'direction':enum('prograde','retrograde','normal','antinormal','against_target'),'nose_out_rad':number(-0.5,0.5),'dry_kg':number(0,1e9)},('dv_m_s','mass_kg','thrust_n','exhaust_m_s','direction'))
BURN=array({'oneOf':[string(),number()]},3,3)
PAIR=array(number(),2,2)
SCHEMAS['osg_mission']=obj({'op':enum('score','forecast','rehearse','moves','spread','place','period','features','mean','span','off'),'best':BURN,'scale':number(0,1e6),'moves':{'type':'object'},'sizes':{'type':'object'},'unit':PAIR,'low':PAIR,'high':PAIR,'wrap':{'type':'boolean'},'modes':array(string(),1,16),'tried':array(BURN,0,100000),'points':sint(1,32),'values':{'type':'object'},'bands':array({'type':'object'},0,16),'rules':{'type':'object'},'system':SYSTEM,'burn':PUSH,'start':obj({'mode':enum('angle','before_pass','after_lead'),'x':number(),'lead_s':number(0,3e7),'min_s':number(0,3e7),'pass_in_s':number(0,3e7)},('mode','x','lead_s','min_s')),'judge':enum('pass','orbit'),'about_target':{'type':'boolean'},'near_m':number(0,1e12),'wait_s':number(0,3e7),'horizon_s':number(0,3e7),'not_held':number(),'too_early':number(),'budget':BUDGET},('op',))
DESCRIPTIONS['osg_mission']='Mission calculations on osg_flight: score values against goal bands; forecast (wait, optional burn, coast: closest pass, braking needed, orbit round the target); rehearse one burn (start time, burn, result and score); the untried changes to a burn, or an even spread of burns; place a circular orbit, orbit period, similarity features, averages. Floating point, not an exact proof.'

def validate(schema,value):
    """Strict subset of JSON Schema used above; reject unknown types and fields."""
    if 'oneOf' in schema:
        count=0
        for s in schema['oneOf']:
            try:validate(s,value);count+=1
            except Fault:pass
        req(count==1,'Arguments do not match one supported input variant');return
    t=schema.get('type')
    if t=='object':
        req(type(value) is dict,'Expected object')
        if 'properties' in schema:
            exact_keys(value,schema.get('required',()),schema['properties'])
            for k,v in value.items():validate(schema['properties'][k],v)
    elif t=='array':
        req(type(value) is list and schema['minItems']<=len(value)<=schema['maxItems'],'Array length outside limit')
        for v in value:validate(schema['items'],v)
    elif t=='integer':integer(value,schema['minimum'],schema['maximum'])
    elif t=='number':req(type(value) in (int,float) and math.isfinite(value) and schema.get('minimum',-1e30)<=value<=schema.get('maximum',1e30),'Number outside limit')
    elif t=='boolean':req(type(value) is bool,'Expected boolean')
    elif t=='string':
        req(type(value) is str,'Expected string')
        if 'pattern' in schema:req(re.fullmatch(schema['pattern'],value) is not None,'String format invalid')
        if 'enum' in schema:req(value in schema['enum'],'Unsupported value')
    else:raise Fault('INTERNAL','Unexpected input schema')

def tool_list():
    return [{'name':name,'description':DESCRIPTIONS[name],'inputSchema':s,'annotations':{'readOnlyHint':name not in ('osg_discover','osg_transform','osg_compose','osg_compute_publish','osg_proof_ledger'),'destructiveHint':False,'idempotentHint':name not in ('osg_discover','osg_transform','osg_compose','osg_compute_publish'),'openWorldHint':False}} for name,s in SCHEMAS.items()]

class Service:
    def __init__(self,path,allow_publish=False):
        self.catalog=proof_tasks.Catalog(os.environ.get('OSG_MATHLIB_CATALOG'))
        journal=os.environ.get('OSG_EXACT_REPLAY_JOURNAL')
        self.exact_index=compute6.Discovery()
        checkpoint=os.environ.get('OSG_EXACT_CHECKPOINT');key=os.environ.get('OSG_EXACT_CHECKPOINT_KEY')
        req(bool(checkpoint)==bool(key),'Checkpoint requires both path and private key')
        self.checkpoint=compute6.Checkpoint(checkpoint,key) if checkpoint else None
        self.restored_cache_entries=self.checkpoint.restore(self.exact_index) if self.checkpoint else 0
        self.replayed_receipts=compute6.load_journal(journal,Budget({'max_work':30_000_000,'max_ms':10_000}),self.exact_index) if journal else 0
        self.registry=Registry(path);self.allow_publish=allow_publish
        self.proof=proof_tools.ProofTools(os.environ.get('OSG_LEAN_ROOTS'),os.environ.get('OSG_PROOF_LEDGER'),allow_publish)
    def close(self):
        try:
            if self.checkpoint:self.checkpoint.save(self.exact_index)
        finally:self.registry.close()
    def call(self,name,args):
        b=None;self.registry.assets.begin()
        try:
            req(name in SCHEMAS,'Unknown tool','UNKNOWN_TOOL');validate(SCHEMAS[name],args);b=Budget(args.get('budget'))
            publish=args.get('publish',False);has_head='expected_head' in args
            req(has_head==publish,'Supply expected_head exactly when publish is true')
            if publish:req(self.allow_publish,'Local publication disabled; operator must enable it','PUBLICATION_DISABLED')
            result=self.dispatch(name,args,b)
            if name in ('osg_field','osg_interval'):
                result['model_id']=self.exact_index.add(result['receipt'],result.get('model_id'))
            if name=='osg_compute_verify' and 'exact_receipt' in args:self.exact_index.add(args['exact_receipt'])
            if self.checkpoint and os.environ.get('OSG_CHECKPOINT_EACH_CALL')=='1' and (name in ('osg_field','osg_interval') or (name=='osg_compute_verify' and 'exact_receipt' in args)):
                self.checkpoint.save(self.exact_index)
            return {'ok':True,**result,'telemetry':b.telemetry()}
        except Fault as e:return {'ok':False,'error':{'code':e.code,'message':e.message},**({'telemetry':b.telemetry()} if b else {})}
        except (ValueError,TypeError,KeyError,IndexError,RecursionError,OverflowError) as e:
            return {'ok':False,'error':{'code':'INVALID_DATA','message':'Malformed mathematical arguments or stored proof'},**({'telemetry':b.telemetry()} if b else {})}
        except (sqlite3.Error,OSError):
            return {'ok':False,'error':{'code':'STORE_ERROR','message':'Local registry or asset operation failed'},**({'telemetry':b.telemetry()} if b else {})}
        finally:self.registry.assets.begin()
    def finish(self,rec,previous,claims,args,b,**extra):
        # Minimize proof closure. Discard candidate lookups not used in final answer.
        selected={}
        def visit(r):
            if r['id'] in selected:return
            for id in r['body']['depends_on']:visit(previous[id])
            selected[r['id']]=r
        visit(rec);proof=bundle(selected.values(),claims)
        checked=check_bundle(proof,b)
        result={'status':'verified','capability_id':rec['id'],'bundle':proof,**extra}
        if args.get('publish'):result['publication']=self.registry.publish(rec,args['expected_head'],b,_checked=checked)
        return result
    def make_claim(self,rec,query,b):
        body=rec['body'];data=body['data'];id=rec['id']
        if body['kind']=='program':
            req(set(query)=={'input'},'Program query requires input');value=data['table'][query['input']];b.charge('program_lookup')
            return {'kind':'program_eval','capability_id':id,'input':query['input'],'value':value}
        req(set(query)=={'index'},'Sequence query requires index')
        return {'kind':'scalar','capability_id':id,'index':query['index'],'value':claim_value(rec,query['index'],b)}
    def family_transform(self,a,b):
        reg=self.registry;m=rf.normalize_model(a['model']);extra={};req(not ('lift' in a and 'revisions' in a),'Choose explicit lift or automatic revision lifting')
        if 'lift' in a:m=rf.lift_model(m,a['lift']);extra['lifted_positions']=a['lift']
        if 'revisions' in a:m,extra=rf.lift_revisions(m,a['revisions'])
        mode=a['representation'];parent=None;previous={};r=None
        # Semantic index is only an optimization: validate actual model and manifest.
        if a.get('reuse',True):
            b.charge('family_lookup');rows=reg.db.execute("SELECT id FROM capability WHERE kind='rotation_family' AND semantic=? ORDER BY seq DESC LIMIT 16",(sha(m),)).fetchall()
            for (id,) in rows:
                x=reg.load(id,b,{});data=x['body']['data'];req(data['model']==m,'Family semantic index mismatch','VERIFY_FAILED')
                if (mode=='family_auto' and data['representation'] in ('symbolic','factorized')) or mode=='family_'+data['representation']:
                    r=x;break
        if r is not None:
            plan={'method':'retained_family','reused_capability':True,'reused_prefix_gates':len(m['gates'])}
        else:
            if 'base_capability_id' in a:parent=reg.load(a['base_capability_id'],b,previous);req(parent['body']['kind']=='rotation_family','Expected rotation family parent')
            r,plan=rf.compile_family(m,reg.assets,b,mode,a.get('expected_queries',128),parent,a.get('context_refs',[]));reg.check(r,previous,b)
        result={'status':'numerically_checked' if plan['method']!='retained_family' else 'retained_numeric_family','verified':False,'exact_proof':False,'capability_id':r['id'],'family_manifest':r,'plan':plan,'axis_order':m['axes'],**extra}
        if a.get('publish'):result['publication']=reg.publish(r,a['expected_head'],b)
        return result
    def family_explore(self,r,a,b):
        m=r['body']['data']['model'];reg=self.registry
        if 'probe_plan' in a:return {'capability_id':r['id'],**rf.probe_plan(r,reg.assets,a['probe_plan'],b)}
        req(('points' in a)!=('grid' in a),'Supply points or grid, not both')
        if 'grid' in a:
            grid=a['grid'];req(len(grid)==len(m['axes']) and len({x['axis'] for x in grid})==len(grid) and {x['axis'] for x in grid}==set(m['axes']),'Grid must assign every axis once');values={x['axis']:x['values'] for x in grid};count=1
            for x in values.values():count*=len(x)
            req(count<=rf.MAX_POINTS,'Cartesian grid exceeds point limit','SIZE_LIMIT');pts=[list(x) for x in itertools.product(*(values[axis] for axis in m['axes']))]
        else:pts=a['points']
        masks=a.get('masks',m['masks']);rf.validate_points(m,pts,masks);workload_id=sha({'capability_id':r['id'],'points':pts,'masks':masks,'method':a.get('method','auto'),'return_mode':a.get('return_mode','values')});req(a.get('workload_id',workload_id)==workload_id,'Continuation workload changed','WORKLOAD_MISMATCH');offset=a.get('offset',0);req(offset<len(pts),'Invalid offset');out=[];plans=[]
        # Plan an original-order prefix that fits the direct budget, counting
        # each distinct assignment once across the whole prefix. The kernel
        # batches statevectors internally; no per-32-point reload of checkpoints.
        method=a.get('method','auto');data=r['body']['data'];symbolic=data['representation'] in ('symbolic','factorized') and method!='direct'
        count=len(pts)-offset
        if not symbolic:
            unit=(len(m['gates'])-rf.fixed_prefix(m)+len(masks))*(1<<m['qubits']);seen=set();count=0
            for row in pts[offset:]:
                k=tuple(row);extra=0 if k in seen else unit
                if len(seen)*unit+extra>b.limit-b.used:break
                seen.add(k);count+=1
        # Keep a symbolic batch whole to maximize dependency deduplication.
        # If it does not fit, report no progress rather than claim a partial proof.
        if count:
            try:y,p=rf.resolve_family(r,reg.assets,pts[offset:offset+count],masks,b,method);out.extend(y.tolist());plans.append(p)
            except Exhausted:pass
        end=offset+len(out);result={'status':'numeric_result' if end==len(pts) else 'partial','verified':False,'exact_proof':False,'capability_id':r['id'],'axis_order':m['axes'],'masks':masks,'complete':end==len(pts),'next_offset':end if end<len(pts) else None,'requested':len(pts)-offset,'resolved':len(out),'workload_id':workload_id,'plans':plans,'verification':'not_independently_checked_for_these_points'}
        if end<len(pts):result['partial_reason']='budget exhausted or next query did not fit; resume with same workload_id and next_offset (increase budget if no progress)'
        if out:
            import numpy as np
            yy=np.asarray(out);receipt=rf.make_receipt(r,pts[offset:end],masks,yy)
            if a.get('return_mode')=='extrema':
                result['extrema']=[{'mask':mask,'minimum':float(yy[:,j].min()),'minimum_point':pts[offset+int(yy[:,j].argmin())],'maximum':float(yy[:,j].max()),'maximum_point':pts[offset+int(yy[:,j].argmax())]} for j,mask in enumerate(masks)];result['numeric_receipt_id']=receipt['id'];result['scope']='extrema over returned finite samples only, not global continuous optimum'
            else:result['numeric_receipt']=receipt
        return result
    def dispatch(self,name,a,b):
        reg=self.registry;context=a.get('context_refs',[]);previous={}
        if name=='osg_proof_task':return proof_tasks.task(a,b)
        if name=='osg_cert_check':return self.proof.cert_check(a,b)
        if name=='osg_flight':return flight.run(a,b)
        if name=='osg_mission':return mission.run(a,b)
        if name=='osg_lean_graph':return self.proof.lean_graph(a,b)
        if name=='osg_proof_ledger':return self.proof.proof_ledger(a,b)
        if name=='osg_mathlib_find':
            req(not a.get('offset') or 'catalog_id' in a,'Continuation requires pinned catalog_id');return self.catalog.find(a,b)
        if name=='osg_exact_find':return self.exact_index.find(a,b)
        if name=='osg_field':
            req(('model' in a)!=('model_id' in a),'Supply exactly one model or model_id')
            if 'model_id' in a:return compute5.field(a,b,normalized_model=self.exact_index.get_model(a['model_id'],'field',b),model_identity=a['model_id'])
            return compute5.field(a,b)
        if name=='osg_interval':
            req('tolerance' not in a or a.get('adaptive',False),'Tolerance requires adaptive mode')
            return compute5.adaptive_interval(a,b) if a.get('adaptive',False) else compute5.interval(a,b)
        if name=='osg_compute_inventory':
            action=a['action']
            options={'status':set(),'audit':set(),'get':{'capability_id'},'list':{'limit','after','at_head'},'search':{'kind','model','table','limit','after','at_head'}}[action]
            req(set(a)<=options|{'action','budget'},'Arguments do not match inventory action')
            if action=='status':
                row=reg.db.execute("SELECT value,(SELECT count(*) FROM capability) FROM meta WHERE key='head'").fetchone();return {'head':row[0],'capabilities':row[1],'capacity':MAX_CAPS,'publication_enabled':self.allow_publish,'store':'local_compute_registry','startup_replayed_exact_receipts':self.replayed_receipts,'restored_exact_cache_entries':self.restored_cache_entries}
            if action=='audit':return reg.audit(b)
            if action=='get':
                req('capability_id' in a,'Capability ID required');r=reg.load(a['capability_id'],b,previous)
                if r['body']['kind']=='rotation_family':return {'capability_id':r['id'],'family_manifest':r,'dependencies':list(previous.values()),'head':reg.head(),'verification':'manifest_structure_and_hash'}
                return {'capability_id':r['id'],'bundle':bundle(previous.values()),'head':reg.head()}
            if action=='search':
                req('kind' in a,'Search kind required');kind=a['kind']
                req(('table' in a and 'model' not in a) if kind=='program' else ('model' in a and 'table' not in a),'Supply a model or program table matching the kind')
                if kind=='program':semantic=bytes(perm(a['table'])).hex()
                else:
                    req((a['model']['kind']=='rotation_family')==(kind=='rotation_family'),'Model kind mismatch')
                    semantic=sha(rf.normalize_model(a['model']) if kind=='rotation_family' else normalize_model(a['model'],b))
                after=a.get('after',0);req(not after or 'at_head' in a,'Continuation requires pinned at_head')
                return reg.search(kind,semantic,a.get('limit',20),after,a.get('at_head'),b)
            after=a.get('after',0);req(not after or 'at_head' in a,'Continuation requires pinned at_head');return reg.inventory(a.get('limit',20),after,a.get('at_head'),b)
        if name=='osg_compute_publish':
            req(a['publish'] is True,'Explicit publication required')
            checked=check_bundle(a['bundle'],b)
            target=next((r for r in a['bundle']['capabilities'] if r['id']==a['capability_id']),None)
            req(target is not None,'Capability missing from proof bundle','NOT_FOUND')
            # Original strict CAS and proof/dependency checks remain authoritative.
            return {'status':'verified','capability_id':target['id'],'publication':reg.publish(target,a['expected_head'],b,_checked=checked)}
        if name=='osg_compute_verify':
            req(sum(k in a for k in ('bundle','capability_id','numeric_receipt','exact_receipt'))==1,'Supply exactly one verification target')
            if 'exact_receipt' in a:return compute5.replay(a['exact_receipt'],b)
            if 'numeric_receipt' in a:return rf.verify_receipt(a['numeric_receipt'],b)
            if 'bundle' in a:p=a['bundle'];check_bundle(p,b)
            else:
                r=reg.load(a['capability_id'],b,previous)
                if r['body']['kind']=='rotation_family':
                    reg.check(r,previous,b,full=True);m=r['body']['data']['model'];import numpy as np
                    rng=np.random.default_rng(int(sha(m)[:16],16));pts=rng.integers(-3_000_000,3_000_001,size=(4,len(m['axes']))).tolist();y,_=rf.resolve_family(r,reg.assets,pts,m['masks'],b);return {**rf.verify_receipt(rf.make_receipt(r,pts,m['masks'],y),b),'scope':'asset integrity and four numerical samples, not proof for all parameters'}
                p=bundle(previous.values())
            return {'status':'verified','verified':True,'bundle_id':p['id'],'capabilities':len(p['capabilities']),'claims':len(p['claims']),'verification':'deterministic_semantic_check','context_refs_verified':False}
        if name=='osg_transform':
            if a['model']['kind']=='rotation_family':return self.family_transform(a,b)
            r=make_transition(a['model'],b,context) if a['representation']=='transition' else make_recurrence(a['model'],b,context=context)
            return self.finish(r,previous,[],a,b)
        if name=='osg_compute':
            p=a['problem']
            if p['kind']=='scalar':
                r=make_transition(p['model'],b,context) if p.get('method')=='direct' else make_recurrence(p['model'],b,context=context)
                c=self.make_claim(r,{'index':p['index']},b);return self.finish(r,previous,[c],a,b)
            r=make_program(p['word'],b,context=context);c={'kind':'relation','capability_id':r['id'],'left':p['left'],'right':p['right']}
            return self.finish(r,previous,[c],a,b)
        if name=='osg_compose':
            r1=reg.load(a['first'],b,previous);r2=reg.load(a['second'],b,previous)
            req(r1['body']['kind']==r2['body']['kind']=='program','Only program composition supported')
            r=make_program(r1['body']['data']['word']+r2['body']['data']['word'],b,[r1['id'],r2['id']],context)
            return self.finish(r,previous,[],a,b,method='verified_composition')
        if name=='osg_resolve':
            r=reg.load(a['capability_id'],b,previous)
            if r['body']['kind']=='rotation_family':
                q=a['query'];req('angles_urad' in q,'Family query requires angles_urad');return self.family_explore(r,{'points':[q['angles_urad']],**{k:v for k,v in q.items() if k!='angles_urad'}},b)
            c=self.make_claim(r,a['query'],b)
            return {'status':'verified','capability_id':r['id'],'bundle':bundle(previous.values(),[c])}
        if name=='osg_explore':
            r=reg.load(a['capability_id'],b,previous)
            if r['body']['kind']=='rotation_family':return self.family_explore(r,a,b)
            req('queries' in a,'Sequence/program requires queries');qs=a['queries'];workload_id=sha({'capability_id':r['id'],'queries':qs,'strategy':a.get('strategy','auto')});req(a.get('workload_id',workload_id)==workload_id,'Continuation workload changed','WORKLOAD_MISMATCH');offset=a.get('offset',0);req(offset<len(qs),'Invalid query offset')
            # Validate entire batch before executing any query.
            key='input' if r['body']['kind']=='program' else 'index';req(all(set(q)=={key} for q in qs),'All queries must match capability type')
            if key=='index':
                from family_exact import resolve_many
                indices=[q['index'] for q in qs[offset:]]
                vals,plan=resolve_many(r,indices,b,a.get('strategy','auto'))
                claims=[{'kind':'scalar','capability_id':r['id'],'index':n,'value':v} for n,v in zip(indices,vals)]
                i=offset+len(claims)
                return {'status':'verified' if i==len(qs) else 'partial','capability_id':r['id'],'bundle':bundle(previous.values(),claims),'complete':i==len(qs),'next_offset':i if i<len(qs) else None,'requested':len(indices),'resolved':len(claims),'workload_id':workload_id,'plan':plan}
            claims=[];i=offset
            try:
                for q in qs[offset:]:claims.append(self.make_claim(r,q,b));i+=1
            except Exhausted:pass
            return {'status':'verified' if i==len(qs) else 'partial','capability_id':r['id'],'bundle':bundle(previous.values(),claims),'complete':i==len(qs),'next_offset':i if i<len(qs) else None,'requested':len(qs)-offset,'resolved':len(claims),'workload_id':workload_id}
        if name=='osg_discover':
            p=a['problem'];kind=p['kind']
            if kind=='recurrence':r=make_recurrence(p['model'],b,context=context);return self.finish(r,previous,[],a,b,method='berlekamp_massey_residual_certificate')
            if kind=='recurrence_from_transition':
                parent=reg.load(p['capability_id'],b,previous);req(parent['body']['kind']=='transition','Expected transition capability')
                r=make_recurrence(parent['body']['data']['model'],b,parent['id'],context);return self.finish(r,previous,[],a,b,method='berlekamp_massey_residual_certificate')
            target=relative(p['left'],p['right'],b)
            if parity(target,b):
                proof=bundle([], [{'kind':'impossible','left':p['left'],'right':p['right']}]);check_bundle(proof,b)
                return {'status':'impossible','bundle':proof,'method':'permutation_parity','publication':None}
            if 'proposal_word' in p:
                w=p['proposal_word'];method='external_proposal';deps=[]
            else:
                found=None;deps=[];w=None;method='bounded_bidirectional_search'
                # Exact semantic lookup then residual factorization, never expand primitive search alphabet.
                if p.get('reuse',True):
                    # Each candidate uses its own closure to avoid accumulating unrelated proof trees.
                    local={};found=reg.lookup_program(target,b,local)
                    if found:w=found['body']['data']['word'];previous.update(local);method='exact_capability_reuse'
                    if not found:
                        for id,semantic in reg.program_candidates(b):
                            b.charge('registry_reads')
                            hint=perm(list(bytes.fromhex(semantic)))
                            residual=compose(inverse(hint,b),target,b)
                            # Do not recursively verify unrelated candidates.
                            # A hit still checks both proofs and the index mapping.
                            local={};second=reg.lookup_program(residual,b,local)
                            if second:
                                first=reg.load(id,b,local);data=first['body']['data']
                                req(tuple(data['table'])==hint,'Semantic index mismatch','VERIFY_FAILED')
                                if len(data['word'])+len(second['body']['data']['word'])<=MAX_WORD:
                                    w=data['word']+second['body']['data']['word'];deps=[id,second['id']];previous.update(local);method='indexed_residual_composition';break
                if w is None and p.get('reuse',True) and reg.count():
                    # A retained executable word can be extended by one primitive.
                    # Certify the resulting full word directly; it needs no fabricated
                    # dependency IDs for a primitive that is not itself registered.
                    for op,table in OPS.items():
                        inv=OPS[INVERSE[op]]
                        for residual,prepend in ((compose(target,inv,b),False),(compose(inv,target,b),True)):
                            local={};candidate=reg.lookup_program(residual,b,local)
                            if candidate:
                                base_word=candidate['body']['data']['word']
                                if len(base_word)<MAX_WORD:
                                    w=[op]+base_word if prepend else base_word+[op]
                                    method='indexed_primitive_extension';break
                        if w is not None:break
                if w is None:
                    try:w=synthesize(target,b,p.get('max_depth',12))
                    except Exhausted:return {'status':'unresolved','reason':'budget_exhausted','verified':False}
                    except Fault as e:
                        if e.code!='SIZE_LIMIT':raise
                        return {'status':'unresolved','reason':'search_state_cap','verified':False}
                if w is None:return {'status':'unresolved','reason':'depth_limit','verified':False}
            r=found if 'found' in locals() and found else make_program(w,b,deps,context)
            # Verify against the original relation; rejected proposals are not learned.
            c={'kind':'relation','capability_id':r['id'],'left':p['left'],'right':p['right']}
            return self.finish(r,previous,[c],a,b,method=method,invocation_context_refs=refs(context))
        raise Fault('UNKNOWN_TOOL','Unknown tool')
