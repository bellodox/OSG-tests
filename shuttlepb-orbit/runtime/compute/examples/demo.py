#!/usr/bin/env python3
"""Actual MCP round-trip demo: compile, discover, restart, resolve, compose, verify.
The fixture generator is not passed to the synthesis tool. Optional source refs
are caller-supplied OSG recall references, never treated as proof or authority.
"""

def _require(condition,message):
    if not condition:raise AssertionError(message)

import argparse,json,pathlib,random,subprocess,sys,time
ROOT=pathlib.Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from client import Client
from engine import ID,evaluate,Budget

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',required=True,help='New empty output directory');p.add_argument('--context-refs',help='Optional file with OSG source references');a=p.parse_args()
    out=pathlib.Path(a.out).resolve();out.mkdir(parents=True,exist_ok=False);store=out/'compute.sqlite';refs=json.loads(pathlib.Path(a.context_refs).read_text()) if a.context_refs else []
    model={'kind':'binary_avoidance','patterns':[format(i,'09b') for i in sorted(random.Random(10931).sample(range(512),12))],'modulus':65521}
    target='100000000000000000000000000000000000000123';calls=[];checks=[]
    def call(client,name,args,label,require=True):
        start=time.perf_counter();r=client.call(name,args);elapsed=round((time.perf_counter()-start)*1000,3);calls.append({'label':label,'tool':name,'args':args,'result':r,'mcp_roundtrip_ms':elapsed});
        if require:_require((r['ok']), (r))
        if 'bundle' in r:
            f=out/(label+'.proof.json');f.write_text(json.dumps(r['bundle'],indent=2));v=subprocess.run(['node',str(ROOT/'verify.mjs'),str(f)],capture_output=True,text=True,timeout=60);_require((v.returncode==0), (v.stderr));checks.append({'label':label,**json.loads(v.stdout)})
        return r
    def head(c):return call(c,'osg_compute_inventory',{'action':'status'},'status-'+str(len(calls)))['head']
    with Client(store,True) as c:
        first_pid=c.proc.pid;tools=c.request('tools/list')['tools'];_require((len(tools)==8), ('Check failed at demo.py:24'))
        t=call(c,'osg_transform',{'model':model,'representation':'transition','context_refs':refs,'publish':True,'expected_head':head(c)},'transition')
        recurrence=call(c,'osg_discover',{'problem':{'kind':'recurrence_from_transition','capability_id':t['capability_id']},'context_refs':refs,'publish':True,'expected_head':head(c)},'discovery')
        w1=['rol','xor5','add2','tof','swap'];w2=['sub2','ror','tof','xor1','rol']
        def problem(w):return {'kind':'program','left':list(ID),'right':list(evaluate(w,Budget()))}
        p1=call(c,'osg_discover',{'problem':problem(w1),'publish':True,'expected_head':head(c)},'program-a')
        p2=call(c,'osg_discover',{'problem':problem(w2),'publish':True,'expected_head':head(c)},'program-b')
    # Separate MCP process: no in-memory capability data survives.
    with Client(store,True) as c:
        second_pid=c.proc.pid;_require((first_pid!=second_pid), ('Check failed at demo.py:33'))
        q=call(c,'osg_resolve',{'capability_id':recurrence['capability_id'],'query':{'index':target}},'new-math-answer')
        batch=call(c,'osg_explore',{'capability_id':recurrence['capability_id'],'queries':[{'index':str(int(target)+i*9317)} for i in range(5)],'budget':{'max_work':30_000_000,'max_ms':10000}},'explore');_require((batch['complete']), ('Check failed at demo.py:35'))
        comparison={'max_work':4000,'max_ms':3000};cold=call(c,'osg_discover',{'problem':{**problem(w1+w2),'reuse':False},'budget':comparison},'cold-synthesis');warm=call(c,'osg_discover',{'problem':problem(w1+w2),'budget':comparison},'warm-synthesis');_require((cold['status']=='unresolved' and warm['status']=='verified'), ('Check failed at demo.py:36'))
        composed=call(c,'osg_compose',{'first':p1['capability_id'],'second':p2['capability_id'],'publish':True,'expected_head':head(c)},'composed')
        ev=call(c,'osg_resolve',{'capability_id':composed['capability_id'],'query':{'input':19}},'composed-evaluation');_require((ev['bundle']['claims'][0]['value']==evaluate(w1+w2,Budget())[19]), ('Check failed at demo.py:38'))
        v=call(c,'osg_compute_verify',{'bundle':q['bundle']},'verification');_require((v['verified']), ('Check failed at demo.py:39'))
        old=call(c,'osg_compute',{'problem':{'kind':'scalar','model':{'kind':'binary_avoidance','patterns':[format(i,'09b') for i in sorted(random.Random(571).sample(range(512),12))],'modulus':65521},'index':'1000000000123456789'}},'previous-math-regression');_require((old['bundle']['claims'][0]['value']==51455), ('Check failed at demo.py:40'))
        audit=call(c,'osg_compute_inventory',{'action':'audit'},'audit');_require((audit['verified']), ('Check failed at demo.py:41'))
    (out/'calls.json').write_text(json.dumps(calls,indent=2));(out/'independent-checks.json').write_text(json.dumps(checks,indent=2))
    state=recurrence['bundle']['capabilities'][-1]['body']['data'];lookup={c['label']:c for c in calls}
    summary={'tool_count':len(tools),'mcp_calls':len(calls),'separate_processes':[first_pid,second_pid],'new_math':{'patterns':model['patterns'],'index':target,'modulus':model['modulus'],'answer':q['bundle']['claims'][0]['value'],'state_count':state['state_count'],'recurrence_order':len(state['coefficients'])-1,'discovery_work':recurrence['telemetry']['work_units'],'discovery_mcp_ms':lookup['discovery']['mcp_roundtrip_ms'],'resolve_work':q['telemetry']['work_units'],'resolve_mcp_ms':lookup['new-math-answer']['mcp_roundtrip_ms'],'batch_results':batch['bundle']['claims'],'context_refs':refs},'synthesis':{'per_task_budget':comparison,'without_reuse_status':cold['status'],'without_reuse_work':cold['telemetry']['work_units'],'with_reuse_status':warm['status'],'with_reuse_method':warm['method'],'with_reuse_work':warm['telemetry']['work_units'],'initial_discovery_work':p1['telemetry']['work_units']+p2['telemetry']['work_units'],'warm_proof_dependencies':warm['bundle']['capabilities'][-1]['body']['depends_on']},'independent_verified_bundles':len(checks),'independent_verified_claims':sum(x['claims'] for x in checks),'local_registry_audit':{k:v for k,v in audit.items() if k!='telemetry'},'limitations':['Synthetic mathematical tasks; no live LLM inference or quantum performance comparison','MCP round-trip times exclude external JavaScript audit, prior memory recall and model tokens','Caller-supplied OSG reference metadata is not authenticated by this service','Local SQLite capability graph, not native OSG storage or cloud deployment']}
    (out/'summary.json').write_text(json.dumps(summary,indent=2));print(json.dumps(summary,indent=2))
if __name__=='__main__':main()
