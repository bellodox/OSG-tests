"""Fresh-session live-agent pilot. No target generator words exposed to model."""

def _require(condition,message):
    if not condition:raise RuntimeError(message)

import argparse,json,random,time,pathlib,sys,urllib.request,subprocess
from collections import deque
ID=tuple(range(32))
OPS={'xor1':tuple(x^1 for x in ID),'xor5':tuple(x^5 for x in ID),'add2':tuple((x+2)%32 for x in ID),'sub2':tuple((x-2)%32 for x in ID),'rol':tuple(((x<<1)|(x>>4))&31 for x in ID),'ror':tuple((x>>1)|((x&1)<<4) for x in ID),'tof':tuple(x^(4 if x&3==3 else 0) for x in ID),'swap':tuple((x&~3)|((x&1)<<1)|((x&2)>>1) for x in ID)}
def comp(a,b):return tuple(b[x] for x in a)
def inv(a):return tuple(a.index(x) for x in ID)
def evaluate(w):
 a=ID
 for k in w:a=comp(a,OPS[k])
 return a
def search(target,lib,limit=4000):
 work=0
 if target in lib:return lib[target],work,'exact'
 for first,w in lib.items():
  work+=1; residual=comp(inv(first),target)
  if residual in lib:return w+lib[residual],work,'residual'
 if target==ID:return [],work,'identity'
 forward,back={ID:[]},{target:[]};f,b=[ID],[target]
 while f and b:
  direction=len(f)<=len(b); own,other,layer=(forward,back,f) if direction else (back,forward,b);new=[]
  for a in layer:
   for k,op in OPS.items():
    work+=1
    if work>limit:return None,work-1,'exhausted'
    t=comp(a,op if direction else inv(op))
    if t in own:continue
    w=own[a]+[k] if direction else [k]+own[a];own[t]=w;new.append(t)
    if t in other:return (w+other[t] if direction else other[t]+w),work,'bfs'
  if direction:f=new
  else:b=new
 return None,work,'unresolved'
def tasks(seed,n):
 rng=random.Random(seed);keys=list(OPS); words=[]
 while len(words)<5:
  w=rng.choices(keys,k=7);t=evaluate(w)
  if search(t,{},limit=4000)[0] is not None and all(t!=evaluate(x) for x in words) and search(t,{},limit=100)[0] is None:words.append(w)
 if n==3:return [words[0],words[1],words[0]+words[1]]
 return words+[words[i]+words[j] for i,j in [(0,1),(2,3),(1,4),(4,0),(3,2),(0,2),(3,1),(4,2),(1,0),(2,4)]]+[words[0]+['tof'],words[3]+['xor1'],words[2]+['swap'],words[0]+words[1]+words[4],words[2]+words[3]+words[0]]
def model(messages):
 body={'model':'local-compute3','messages':messages,'temperature':0,'seed':4242,'max_tokens':256,'cache_prompt':False,'response_format':{'type':'json_object'}}
 req=urllib.request.Request('http://127.0.0.1:18080/v1/chat/completions',data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})
 with urllib.request.urlopen(req,timeout=240) as r:v=json.load(r)
 return v['choices'][0]['message']['content'],v.get('usage',{})
def native(args):
 p=subprocess.run(args,capture_output=True,text=True,timeout=180)
 if p.returncode:raise RuntimeError(p.stderr+p.stdout)
 v=json.loads(p.stdout)
 if not v.get('ok',True):raise RuntimeError(str(v))
 return v
def main():
 p=argparse.ArgumentParser();p.add_argument('--root',type=pathlib.Path,required=True);p.add_argument('--out',type=pathlib.Path,required=True);p.add_argument('--tasks',type=int,choices=[3,20],default=3);p.add_argument('--seed',type=int,default=7103);p.add_argument('--arm',choices=['stateless','library','osg'],required=True);p.add_argument('--self-test',action='store_true');a=p.parse_args()
 a.root=a.root.resolve();a.out=a.out.resolve();a.out.mkdir(parents=True,exist_ok=True)
 ws=tasks(a.seed,a.tasks);targets=[evaluate(w) for w in ws]
 if a.self_test:
  lib={}
  for target in targets:
   w,work,method=search(target,lib);_require(w is not None and evaluate(w)==target,'Benchmark verification failed: run.py:58');(lib.update({target:w}));print(method,work)
  return
 sys.path.insert(0,str(a.root/'tools/compute-runtime'));from client import Client
 bridge=a.root/'tools/compute-runtime/native_bridge.py';cli=a.root/'dist/cli/src/public.js'
 lib={};results=[];graph=a.out/'graph';graph.mkdir();db=a.out/'registry.sqlite'
 if a.arm=='osg':native(['node',str(cli),'init','--workspace',str(graph),'--json'])
 for i,target in enumerate(targets):
  t=time.perf_counter();row={'session':i+1,'target':target,'events':[],'success':False};results.append(row)
  # All observations are given equally; goal is a verified executable program, not table lookup.
  system='You are solving exact 5-bit transformation tasks. Find an executable word of primitive operations that maps every input 0..31 to the observed output table. Available primitives: '+','.join(OPS)+'. Tools: search (fresh bidirectional search); reuse (search retained executable library, then fallback to fresh search); submit (provide a word list). Return JSON with action, and word only for submit. You decide which tool to use. Search and reuse return a candidate word or unresolved. At most 3 calls. No prior chat is available.'
  if a.arm=='stateless':system+=' No retained library exists.'
  messages=[{'role':'system','content':system},{'role':'user','content':'Observed outputs in input order: '+json.dumps(target)+'. Find a verified word.'}]
  if a.arm=='osg' and any(r['success'] for r in results[:-1]):
   checkout=a.out/f'checkout-{i}';native([sys.executable,str(bridge),'checkout','--workspace',str(graph),'--name','learning','--out',str(checkout)]);db=checkout/'registry.sqlite'
  for attempt in range(3):
   raw,usage=model(messages);event={'model':raw,'usage':usage};row['events'].append(event)
   try:
    x=json.loads(raw);action=x['action']
    if action=='submit':
     w=x['word'];method='agent';work=None
    elif action in ('search','reuse'):
     if a.arm=='osg':
      with Client(db,True) as c:
       head=c.call('osg_compute_inventory',{'action':'status'})['head']
       z=c.call('osg_discover',{'problem':{'kind':'program','left':list(ID),'right':list(target),'reuse':action=='reuse'},'budget':{'max_work':128000,'max_ms':3000},'publish':True,'expected_head':head})
       event['native']=z
       w=next((r['body']['data']['word'] for r in z.get('bundle',{}).get('capabilities',[]) if r['id']==z.get('capability_id')),None);method=z.get('method',z.get('status'));work=z.get('telemetry')
       if w is not None:
        v=c.call('osg_compute_verify',{'capability_id':z['capability_id']});_require(v['ok'] and v['verified'],'Benchmark verification failed: run.py:86')
     else:w,work,method=search(target,lib if action=='reuse' and a.arm=='library' else {})
    else:raise ValueError('invalid action')
    event.update(word=w,method=method,work=work)
    if w is not None and evaluate(w)==target:
     row.update(success=True,word=w,method=method)
     if a.arm=='library':lib[target]=w
     if a.arm=='osg':
      if action=='submit':
       with Client(db,True) as c:
        h=c.call('osg_compute_inventory',{'action':'status'})['head'];z=c.call('osg_discover',{'problem':{'kind':'program','left':list(ID),'right':list(target),'proposal_word':w},'publish':True,'expected_head':h});_require(z['ok'],'Benchmark verification failed: run.py:96')
      row['graph_publish']=native([sys.executable,str(bridge),'publish','--workspace',str(graph),'--name','learning','--store',str(db)])
     break
    messages.extend([{'role':'assistant','content':raw},{'role':'user','content':'Tool unresolved or invalid. Try another action.'}])
   except (ValueError,KeyError,TypeError) as e:
    event['error']=str(e);messages.extend([{'role':'assistant','content':raw},{'role':'user','content':'Invalid action. Retry.'}])
  row['elapsed_s']=time.perf_counter()-t
  (a.out/'results.json').write_text(json.dumps(results,indent=2));print(json.dumps({k:v for k,v in row.items() if k not in ('events','graph_publish','target')}),flush=True)
 print('COMPLETE',sum(r['success'] for r in results),len(results),flush=True)
if __name__=='__main__':main()
