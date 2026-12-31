#!/usr/bin/env python3
"""Reproducible v0.2 family workloads through the actual MCP subprocess.
Includes transport overhead, independent exact verification, numerical controls,
restart reuse, and complete raw result bundles. No live LLM or quantum hardware.
"""

def _require(condition,message):
    if not condition:raise AssertionError(message)

import argparse, json, pathlib, sys, time, subprocess, statistics, random, math
import numpy as np
ROOT=pathlib.Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from client import Client
from engine import sha
FIX=ROOT/'examples'/'fixtures'
BUDGET={'max_work':30_000_000,'max_ms':10000}

def load(name):return json.loads((FIX/name).read_text())
def conv(spec):
    g=[]
    for op,q,x in spec['prefix']+spec['tail']:
        if op=='ry':g.append({'op':'ry','target':q,**({'axis':x} if isinstance(x,str) else {'angle_urad':x*1000})})
        else:g.append({'op':op,'control':q,'target':x})
    return {'kind':'rotation_family','qubits':spec['qubits'],'axes':['theta','phi'],'gates':g,'masks':spec['observable_masks']}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',required=True);a=p.parse_args();out=pathlib.Path(a.out).resolve();out.mkdir(parents=True,exist_ok=False);store=out/'compute.sqlite';calls=[]
    def call(c,name,args,label,require=True):
        t=time.perf_counter();r=c.call(name,args);elapsed=(time.perf_counter()-t)*1000
        calls.append({'label':label,'tool':name,'mcp_ms':elapsed,'request_bytes':len(json.dumps(args,separators=(',',':'))),'result_bytes':len(json.dumps(r,separators=(',',':'))),'status':r.get('status'),'ok':r['ok'],'telemetry':r.get('telemetry',{}),'complete':r.get('complete'),'resolved':r.get('resolved'),'plan':r.get('plan',r.get('plans'))})
        if require:_require((r['ok']), ({k:v for k,v in r.items() if k not in ('bundle','family_manifest','numeric_receipt')}))
        return r,elapsed
    def head(c):return c.call('osg_compute_inventory',{'action':'status'})['head']
    def pub(c,m,rep,label,**kwargs):return call(c,'osg_transform',{'model':m,'representation':rep,'publish':True,'expected_head':head(c),'budget':BUDGET,**kwargs},label)
    def batch(c,id,points,label,method='auto',masks=None,kind='numeric'):
        rows=[];receipts=[];cost=0;elapsed=0;nc=0;planned=0;requested=0
        # All paths get identical logical query arrays. Cap each request at
        # 1536 points, and use explicit workload-bound continuation if needed.
        for start in range(0,len(points),1536 if kind=='numeric' else 2048):
            pp=points[start:start+(1536 if kind=='numeric' else 2048)];offset=0;w=None
            while offset<len(pp):
                args={'capability_id':id,'budget':BUDGET,'offset':offset}
                if kind=='numeric':args.update(points=pp,method=method,**({'masks':masks} if masks is not None else {}))
                else:args.update(queries=[{'index':x} for x in pp],strategy=method)
                if w:args['workload_id']=w
                r,t=call(c,'osg_explore',args,label);_require((r['resolved']>0), ({k:v for k,v in r.items() if k not in ('numeric_receipt','bundle')}));w=r['workload_id'];elapsed+=t;cost+=r['telemetry']['work_units'];nc+=1
                if kind=='numeric':
                    receipt=r['numeric_receipt'];rows+=receipt['values'];receipts.append(receipt)
                    for p in r['plans']:planned+=p.get('unique_observable_assignments',0);requested+=p.get('requested_observable_values',0)
                else:rows += [x['value'] for x in r['bundle']['claims']];receipts.append(r['bundle'])
                offset+=r['resolved']
        return np.asarray(rows),{'mcp_ms':elapsed,'work_units':cost,'calls':nc,'unique_observable_assignments':planned if requested else None,'requested_observable_values':requested if requested else None},receipts
    def med(records):return {k:statistics.median(r[k] for r in records) if type(records[0][k]) in (int,float) else records[0][k] for k in records[0]}
    # Exact workload: prior known recurrence, but freshly compile and verify.
    src=load('source_recurrence.proof.json');source=src['capabilities'][-1]['body']['data']['model'];cluster=load('clustered_recurrence.json');scatter=load('scattered_recurrence.json')
    v=load('circuit_variants.json');model=conv(v['base']);edits=[len(v['base']['prefix'])+x for x in v['edits']];patches=[[{'gate':i,'angle_urad':x*1000} for i,x in zip(edits,row)] for row in v['values']];angles=[[round(x*1e6) for x in row] for row in v['angle_queries']];points=[p+[x*1000 for x in values] for values in v['values'] for p in angles]
    with Client(store,True) as c:
        pid1=c.proc.pid;_require((len(c.request('tools/list')['tools'])==8), ('Check failed at family_demo.py:54'))
        rec,t=call(c,'osg_transform',{'model':source,'representation':'recurrence','publish':True,'expected_head':head(c)},'recurrence_compile');rid=rec['capability_id']
        r,t=call(c,'osg_explore',{'capability_id':rid,'queries':[{'index':x} for x in cluster['indices']]},'default_budget_cold_1024');_require((r['complete']), ('Check failed at family_demo.py:56'));_require(([x['value'] for x in r['bundle']['claims']]==cluster['residues']), ('Check failed at family_demo.py:56'));cold={'mcp_ms':t,'telemetry':r['telemetry'],'plan':r['plan']};proof=out/'clustered.proof.json';proof.write_text(json.dumps(r['bundle'],indent=2));start=time.perf_counter();j=subprocess.run(['node',str(ROOT/'verify.mjs'),str(proof)],capture_output=True,text=True,timeout=60);_require((j.returncode==0), (j.stderr));js=json.loads(j.stdout);js['process_ms']=(time.perf_counter()-start)*1000
        # Same optimized matrix ladder in both warm paths, including all
        # requested results. Independent needs continuation under cap.
        y,w,_=batch(c,rid,cluster['indices'],'dense_ladder_prepare','joint',kind='exact');_require((y.tolist()==cluster['residues']), ('Check failed at family_demo.py:59'))
        exact_runs={}
        for method in ('independent','joint'):
            times=[]
            for i in range(3):y,stats,_=batch(c,rid,cluster['indices'],f'recurrence_{method}_{i}',method,kind='exact');_require((y.tolist()==cluster['residues']), ('Check failed at family_demo.py:63'));times.append(stats)
            exact_runs[method]=med(times)
        ys,sc,_=batch(c,rid,scatter['indices'],'scattered_auto','auto',kind='exact');_require((ys.tolist()==scatter['residues']), ('Check failed at family_demo.py:65'))
        # Compile base then reuse a checkpoint before the two edited slots.
        base,bt=pub(c,model,'family_symbolic','base_compile',expected_queries=2048)
        cold_family,ct=call(c,'osg_transform',{'model':model,'representation':'family_symbolic','revisions':patches,'reuse':False,'expected_queries':len(points),'budget':BUDGET},'lift_cold_unpublished')
        revision,rt=call(c,'osg_transform',{'model':model,'representation':'family_symbolic','revisions':patches,'base_capability_id':base['capability_id'],'reuse':False,'expected_queries':len(points),'budget':BUDGET},'lift_reused_unpublished');_require((revision['plan']['reused_prefix_gates']>0), ('Check failed at family_demo.py:69'))
        sym,st=pub(c,model,'family_symbolic','lift_publish',revisions=patches,base_capability_id=base['capability_id'],reuse=False,expected_queries=len(points));_require((sym['capability_id']==revision['capability_id']), ('Check failed at family_demo.py:70'));_require((sym['axis_order']==['theta','phi']+[x['axis'] for x in sym['lifted_positions']]), ('Check failed at family_demo.py:70'))
        fac,ft=pub(c,model,'family_auto','auto_family_compile',revisions=patches,reuse=False,expected_queries=len(points));_require((fac['plan']['method']=='factorized'), (fac['plan']))
        # A family whose full expansion exceeds the configured cap.
        n=12;m12={'kind':'rotation_family','qubits':n,'axes':[f'a{i}' for i in range(n)],'gates':[{'op':'ry','target':i,'axis':f'a{i}'} for i in range(n)],'masks':[1<<i for i in range(n)]};f12,t12=pub(c,m12,'family_auto','twelve_axis_compile',expected_queries=1024);_require((f12['plan']['method']=='factorized' and not f12['plan']['symbolic_feasible']), ('Check failed at family_demo.py:73'))
    # Reopen through an actual separate process: no in-memory state survives.
    with Client(store,True) as c:
        pid2=c.proc.pid;_require((pid1!=pid2), ('Check failed at family_demo.py:76'));found,_=call(c,'osg_transform',{'model':model,'representation':'family_symbolic','revisions':patches},'retained_family_after_restart');_require((found['capability_id']==sym['capability_id'] and found['plan']['method']=='retained_family'), ('Check failed at family_demo.py:76'))
        direct,db,dr=batch(c,sym['capability_id'],points,'direct_all','direct')
        vals={};bench={}
        for name,f in [('full_symbolic',sym),('factorized',fac)]:
            runs=[]
            for i in range(3):y,stats,receipts=batch(c,f['capability_id'],points,f'{name}_{i}');_require((np.max(np.abs(y-direct))<1e-9), ('Check failed at family_demo.py:81'));runs.append(stats)
            vals[name]=y;bench[name]=med(runs)
            # Independently check 24 points spread over all 48 variants; the
            # all-point comparison above is with optimized direct propagation.
            sel=np.linspace(0,len(points)-1,24,dtype=int);z=receipts[0];receipt={'kind':'rotation_numeric_receipt','version':1,'capability_id':f['capability_id'],'model':z['model'],'points':[points[i] for i in sel],'masks':model['masks'],'values':y[sel].tolist()};receipt={'id':sha(receipt),**receipt};chk,t=call(c,'osg_compute_verify',{'numeric_receipt':receipt,'budget':BUDGET},name+'_independent_numeric_check');_require((chk['numerical_check_passed']), ('Check failed at family_demo.py:85'));bench[name]['independent_sample_values']=chk['checked_values'];bench[name]['independent_sample_max_error']=chk['max_abs_error'];bench[name]['independent_check_mcp_ms']=t
        # Held-out gate values + new observables, without new compilation.
        unseen=[p+[1733000,-817000] for p in angles];u,uw,ur=batch(c,sym['capability_id'],unseen,'unseen_edit_pair');ud,udw,_=batch(c,sym['capability_id'],unseen,'unseen_direct','direct');_require((np.max(np.abs(u-ud))<1e-9), ('Check failed at family_demo.py:87'))
        newmask=[2,4,16,64,256];z,nw,_=batch(c,sym['capability_id'],unseen,'new_observable_projection',masks=newmask);zz,zd,_=batch(c,sym['capability_id'],unseen,'new_observable_direct','direct',masks=newmask);_require((np.max(np.abs(z-zz))<1e-9), ('Check failed at family_demo.py:88'))
        # Minimum fixed separating set for 48 hypotheses, with numerical and
        # measurement-error assumptions, plus adaptive continuation.
        probe={'unknown_axes':fac['axis_order'][2:],'hypotheses':[[x*1000 for x in row] for row in v['values']],'probe_points':angles,'masks':model['masks'],'noise_ppb':10_000_000,'model_margin_ppb':1};pr,pt=call(c,'osg_explore',{'capability_id':fac['capability_id'],'probe_plan':probe,'budget':BUDGET},'minimum_information_plan');_require((pr['minimum_additional_fixed_probes']==2), (pr));table=direct.reshape(48,-1);chosen=[x['probe'] for x in pr['fixed_plan']];rad=pr['error_radius_assumption'];minmargin=min(max(abs(table[i,j]-table[k,j])-2*rad for j in chosen) for i in range(48) for k in range(i));_require((minmargin>0), ('Check failed at family_demo.py:91'))
        # Simulate one target's observations from independent direct predictions.
        target=37;obs=[];q=pr;continuations=[]
        while len(q['remaining_hypotheses'])>1:
            j=q['next_probe']['probe'];obs.append({'probe':j,'value_ppb':round(float(table[target,j])*1e9)});q,tm=call(c,'osg_explore',{'capability_id':fac['capability_id'],'probe_plan':{**probe,'observations':obs},'budget':BUDGET},'probe_continuation');continuations.append({'mcp_ms':tm,'work_units':q['telemetry']['work_units'],'prediction_plan':q['prediction_plan']});_require((q['prediction_plan']['cache_hit'] and len(obs)<=4), ('Check failed at family_demo.py:95'))
        _require((q['remaining_hypotheses']==[target]), ('Check failed at family_demo.py:96'));identified=q['remaining_hypotheses']
        # Compact 10-dimensional Cartesian grid across 12 independent axes.
        grid=[{'axis':x,'values':[0,1200000] if i<10 else [500000]} for i,x in enumerate(f12['axis_order'])];q,tg=call(c,'osg_explore',{'capability_id':f12['capability_id'],'grid':grid,'budget':BUDGET},'12_axis_grid');_require((q['complete']), ('Check failed at family_demo.py:98'));p12=q['numeric_receipt']['points'];y12=np.array(q['numeric_receipt']['values']);analytic=np.cos(np.asarray(p12)/1e6);_require((np.max(np.abs(y12-analytic))<1e-9), ('Check failed at family_demo.py:98'));d12,ds12,_=batch(c,f12['capability_id'],p12,'12_axis_direct','direct');_require((np.max(np.abs(y12-d12))<1e-9), ('Check failed at family_demo.py:98'))
        extrema,te=call(c,'osg_explore',{'capability_id':f12['capability_id'],'grid':grid,'return_mode':'extrema','budget':BUDGET},'12_axis_extrema_only');_require((extrema['complete'] and 'numeric_receipt' not in extrema), ('Check failed at family_demo.py:99'));_require((all(abs(e['minimum']-float(y12[:,j].min()))<1e-10 and abs(e['maximum']-float(y12[:,j].max()))<1e-10 for j,e in enumerate(extrema['extrema']))), ('Check failed at family_demo.py:99'));extrema_stats={'mcp_ms':te,'full_result_bytes':len(json.dumps(q,separators=(',',':'))),'extrema_result_bytes':len(json.dumps(extrema,separators=(',',':')))}
        # A dense dependency cone forces the direct fallback rather than a huge expansion.
        md={'kind':'rotation_family','qubits':10,'axes':[f'a{i}' for i in range(10)],'gates':[{'op':'ry','target':i,'axis':f'a{i}'} for i in range(10)]+[{'op':'cx','control':i,'target':i+1} for i in range(9)],'masks':[1023]};fallback,fb=pub(c,md,'family_auto','entangled_control',expected_queries=128);_require((fallback['plan']['method']=='direct'), ('Check failed at family_demo.py:101'));fd,_=call(c,'osg_resolve',{'capability_id':fallback['capability_id'],'query':{'angles_urad':[300000]*10}},'direct_control_result');_require((fd['complete']), ('Check failed at family_demo.py:101'))
        audit,_=call(c,'osg_compute_inventory',{'action':'audit','budget':BUDGET},'registry_audit');_require((audit['verified']), ('Check failed at family_demo.py:102'))
    summary={'scope':'synthetic, local actual MCP subprocess, single BLAS thread; no quantum hardware or live LLM A/B; timing includes request/response serialization, local registry reads, mathematical execution, excludes startup, external verifier unless explicit, cloud roundtrip and LLM inference','separate_processes':[pid1,pid2], 'exact_recurrence':{'queries':1024,'all_exact_matches':1024,'cold_default_budget':cold,'dense_prepare':w,'warm_median_three':exact_runs,'scattered':sc,'independent_js':js},'circuits':{'variants':48,'angles_per_variant':64,'observables':len(model['masks']),'values':int(direct.size),'qubits':model['qubits'],'gates':len(model['gates']),'lifted_positions':sym['lifted_positions'],'cold_lift_mcp_ms':ct,'cold_lift_work':cold_family['telemetry']['work_units'],'revision_lift_mcp_ms':rt,'revision_lift_work':revision['telemetry']['work_units'],'revision_reused_prefix_gates':revision['plan']['reused_prefix_gates'],'full_compile_publish_mcp_ms':st,'full_compile_work':sym['telemetry']['work_units'],'auto_compile_publish_mcp_ms':ft,'auto_compile_work':fac['telemetry']['work_units'],'auto_plan':fac['plan'],'full_plan':sym['plan'],'direct':db,'warm_medians_three':bench,'max_abs_error_full':float(np.max(np.abs(vals['full_symbolic']-direct))),'max_abs_error_factorized':float(np.max(np.abs(vals['factorized']-direct))),'unseen_edit_pair':{**uw,'values':int(u.size),'direct_mcp_ms':udw['mcp_ms'],'max_error':float(np.max(np.abs(u-ud)))},'new_observables':{**nw,'direct_mcp_ms':zd['mcp_ms'],'max_error':float(np.max(np.abs(z-zz)))}},'probe_plan':{'hypotheses':48,'allowed_probes':256,'minimum_fixed_probes':pr['minimum_additional_fixed_probes'],'separable_pairs':pr['separable_pairs'],'prediction_plan':pr['prediction_plan'],'mcp_ms':pt,'direct_separation_margin':minmargin,'assumed_error_radius':rad,'fixed_plan':pr['fixed_plan'],'continuation_target':target,'continuation_probes':len(obs),'continuation_calls':continuations,'remaining':identified},'12_axis':{'points':len(p12),'values':int(y12.size),'compile_mcp_ms':t12,'compile_work':f12['telemetry']['work_units'],'plan':f12['plan'],'grid_mcp_ms':tg,'grid_work':q['telemetry']['work_units'],'grid_plan':q['plans'][0],'extrema_only':extrema_stats,'direct':ds12,'max_abs_error_analytic':float(np.max(np.abs(y12-analytic))),'max_abs_error_direct':float(np.max(np.abs(y12-d12)))},'fallback_control':fallback['plan'],'audit':{k:v for k,v in audit.items() if k!='telemetry'},'mcp_calls':len(calls)}
    (out/'summary.json').write_text(json.dumps(summary,indent=2));(out/'calls.json').write_text(json.dumps(calls,indent=2));np.savez(out/'numeric-results.npz',direct=direct,full_symbolic=vals['full_symbolic'],factorized=vals['factorized'],unseen=u,unseen_direct=ud,twelve_axis=y12,twelve_axis_direct=d12,twelve_axis_analytic=analytic);print(json.dumps({k:v for k,v in summary.items() if k not in ('probe_plan',)},indent=2))
if __name__=='__main__':main()
