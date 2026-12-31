"""Concurrent mathematical workers; no LLM claims. Same tasks and budgets across arms."""

def _require(condition,message):
    if not condition:raise RuntimeError(message)

import urllib.request
import argparse, concurrent.futures as cf, hashlib, json, os, pathlib, random, sqlite3, sys, time
os.environ.setdefault('OPENBLAS_NUM_THREADS','1')
os.environ.setdefault('OMP_NUM_THREADS','1')
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'discovery'))
from run import ID, OPS, evaluate, search, tasks, comp, inv
def worker(job):
 arm,db,target,root,live=job; t=time.perf_counter(); retries=0; work=0
 decision=None;usage=None;proposal=None
 if live:
  prompt='Find a verified five bit executable word for observed outputs '+json.dumps(target)+'. Primitive operations: '+','.join(__import__('run').OPS)+'. Choose a mathematical solver or propose your own operation word. Solver automatically consults all available retained capabilities before searching. Return JSON {"action":"solve"} or {"action":"propose","word":[...]}.'
  req=urllib.request.Request('http://127.0.0.1:18080/v1/chat/completions',data=json.dumps({'model':'local','messages':[{'role':'user','content':prompt}],'max_tokens':128,'temperature':0,'response_format':{'type':'json_object'}}).encode(),headers={'Content-Type':'application/json'})
  with urllib.request.urlopen(req,timeout=240) as f:z=json.load(f)
  decision=z['choices'][0]['message']['content'];usage=z.get('usage')
  try: choice=json.loads(decision)
  except ValueError:choice={}
  if choice.get('action')!='solve':
   try:valid=choice.get('action')=='propose' and evaluate(choice['word'])==target
   except (KeyError,TypeError):valid=False
   if not valid:return {'success':False,'method':'invalid_model_choice','work':0,'retries':0,'seconds':time.perf_counter()-t,'model':decision,'usage':usage}
   proposal=choice["word"]

 if arm=='osg':
  sys.path.insert(0,str(pathlib.Path(root)/'tools/compute-runtime'))
  from service import Service
  s=Service(db,True)
  try:
   for attempt in range(20):
    h=s.call('osg_compute_inventory',{'action':'status'})['head']
    z=s.call('osg_discover',{'problem':{'kind':'program','left':list(ID),'right':list(target),**({'proposal_word':proposal} if proposal is not None else {})},'budget':{'max_work':128000,'max_ms':3000},'publish':True,'expected_head':h})
    work+=z.get('telemetry',{}).get('counts',{}).get('permutation_entries',0)/32
    if z.get('error',{}).get('code') not in ('STALE_HEAD','STORE_ERROR'):break
    retries+=1;time.sleep(.005*(attempt+1))
   w=next((r['body']['data']['word'] for r in z.get('bundle',{}).get('capabilities',[]) if r['id']==z.get('capability_id')),None)
   method=z.get('method',z.get('status',z.get('error',{}).get('code')))
  finally:s.close()
 else:
  c=sqlite3.connect(db,timeout=30) if arm=='library' else None
  try:
   records={k:json.loads(v) for k,v in c.execute('SELECT target,word FROM capabilities')} if c else {}
   def verify_record(k,seen=None):
    seen=set() if seen is None else seen
    if k in seen:return
    r=records[k];body=r['body'];_require(hashlib.sha256(json.dumps(body,sort_keys=True,separators=(',',':')).encode()).hexdigest()==r['id'],'Benchmark verification failed: provenance.py:45')
    _require(evaluate(body['word'])==tuple(bytes.fromhex(k)),'Benchmark verification failed: provenance.py:46')
    for dep in body['dependencies']:verify_record(dep,seen)
    if body['dependencies']:_require(body['word']==sum([records[d]['body']['word'] for d in body['dependencies']],[]),'Benchmark verification failed: provenance.py:48')
    seen.add(k)
   lib={tuple(bytes.fromhex(k)):r['body']['word'] for k,r in records.items()}
   w,work,method=(proposal,0,"model_proposal") if proposal is not None else search(target,lib)
   if c and w is not None and evaluate(w)==target:
    deps=[]
    if method=='residual':
     for first,word in lib.items():
      second=comp(inv(first),target)
      if second in lib and word+lib[second]==w:deps=[bytes(first).hex(),bytes(second).hex()];break
    for dep in deps:verify_record(dep)
    body={'word':w,'dependencies':deps};rec={'body':body,'id':hashlib.sha256(json.dumps(body,sort_keys=True,separators=(',',':')).encode()).hexdigest()}
    c.execute('INSERT OR IGNORE INTO capabilities VALUES (?,?)',(bytes(target).hex(),json.dumps(rec)));c.commit()
  finally:
   if c:c.close()
 return {'success':w is not None and evaluate(w)==target,'method':method,'work':work,'retries':retries,'seconds':time.perf_counter()-t,'model':decision,'usage':usage}
def main():
 p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--out',required=True);p.add_argument('--workers',type=int,nargs='+',default=[1,4,16,64]);p.add_argument('--seeds',type=int,nargs='+',default=[7103,7104,7105]);p.add_argument('--native',action='store_true');p.add_argument('--unique',action='store_true');p.add_argument('--live',action='store_true');a=p.parse_args()
 root=str(pathlib.Path(a.root).resolve());out=pathlib.Path(a.out).resolve();out.mkdir(parents=True,exist_ok=True);sys.path.insert(0,str(pathlib.Path(root)/'tools/compute-runtime'))
 from service import Service
 from native_bridge import export_journal,restore_journal,publish,checkout
 from run import native
 results=[]
 for seed in a.seeds:
  words=tasks(seed,20);rng=random.Random(seed)
  waves=[]
  if a.live:
   waves=[[evaluate(w) for w in segment] for segment in [words[:5],words[5:15],words[15:]]]
  elif a.unique:
   used=set();base=[];pairs=[];triples=[]
   while len(base)<32:
    w=rng.choices(list(OPS),k=7);v=evaluate(w)
    if v not in used and search(v,{})[0] is not None and search(v,{},limit=100)[0] is None:base.append(w);used.add(v)
   while len(pairs)<64:
    w=rng.choice(base)+rng.choice(base);v=evaluate(w)
    if v not in used:pairs.append(w);used.add(v)
   while len(triples)<32:
    w=rng.choice(pairs)+rng.choice(base);v=evaluate(w)
    if v not in used:triples.append(w);used.add(v)
   waves=[[evaluate(w) for w in segment] for segment in [base,pairs,triples]]
  else:
   for segment in [words[:5],words[5:15],words[15:]]:
    wave=[evaluate(segment[i%len(segment)]) for i in range(64)];rng.shuffle(wave);waves.append(wave)
  for n in a.workers:
   for arm in ['library']:
    d=out/f'{seed}-{n}-{arm}';d.mkdir();db=d/'registry.sqlite';graph=d/'graph'
    if arm=='library':
     c=sqlite3.connect(db);c.execute('PRAGMA journal_mode=WAL');c.execute('PRAGMA synchronous=FULL');c.execute('CREATE TABLE capabilities(target TEXT PRIMARY KEY,word TEXT)');c.commit();c.close()
    if arm=='osg':
     Service(db,True).close()
     if a.native:
      graph.mkdir();native(['node',str(pathlib.Path(root)/'dist/cli/src/public.js'),'init','--workspace',str(graph),'--json'])
    rows=[];begin=time.perf_counter();serialize_s=0
    for i,wave in enumerate(waves):
     t=time.perf_counter()
     # All worker processes terminate at each boundary: only serialized knowledge survives.
     with cf.ProcessPoolExecutor(max_workers=n) as pool:r=list(pool.map(worker,[(arm,str(db),target,root,a.live) for target in wave],chunksize=1))
     elapsed=time.perf_counter()-t;transfer=time.perf_counter();bytes_count=0
     if arm=='osg' and any(x['success'] for x in r):
      path=d/f'wave-{i}.jsonl';meta=export_journal(db,path);bytes_count=meta['bytes'];dest=d/f'checkout-{i}'
      if a.native:
       publish(graph,'swarm',db);checkout(graph,'swarm',dest)
      else:restore_journal(path,dest)
      db=dest/'registry.sqlite'
     elif arm=='library':
      c=sqlite3.connect(db);records=c.execute('SELECT target,word FROM capabilities ORDER BY target').fetchall();c.close()
      path=d/f'wave-{i}.json';path.write_text(json.dumps(records));bytes_count=path.stat().st_size
      new=d/f'checkout-{i}.sqlite';c=sqlite3.connect(new);c.execute('PRAGMA journal_mode=WAL');c.execute('PRAGMA synchronous=FULL');c.execute('CREATE TABLE capabilities(target TEXT PRIMARY KEY,word TEXT)')
      for k,v in json.loads(path.read_text()):
       rec=json.loads(v);body=rec['body'];_require(hashlib.sha256(json.dumps(body,sort_keys=True,separators=(',',':')).encode()).hexdigest()==rec['id'],'Benchmark verification failed: provenance.py:117');_require(evaluate(body['word'])==tuple(bytes.fromhex(k)),'Benchmark verification failed: provenance.py:117');c.execute('INSERT INTO capabilities VALUES (?,?)',(k,v))
      bykey={k:json.loads(v)['body'] for k,v in records}
      for k,b in bykey.items():
       if b['dependencies']:_require(b['word']==sum([bykey[d]['word'] for d in b['dependencies']],[]),'Benchmark verification failed: provenance.py:120')
      c.commit();c.close();db=new
     serial=time.perf_counter()-transfer;serialize_s+=serial
     rows.append({'wave':i,'worker_seconds':elapsed,'serialization_seconds':serial,'serialized_bytes':bytes_count,'tasks':r})
    result={'seed':seed,'workers':n,'arm':arm,'native_graph':a.native,'success':sum(t['success'] for w in rows for t in w['tasks']),'wall_seconds':time.perf_counter()-begin,'serialization_seconds':serialize_s,'work':sum(t['work'] for w in rows for t in w['tasks']),'retries':sum(t['retries'] for w in rows for t in w['tasks']),'waves':rows}
    results.append(result);(out/'results.json').write_text(json.dumps(results,indent=2));print(json.dumps({k:v for k,v in result.items() if k!='waves'}),flush=True)
if __name__=='__main__':main()
