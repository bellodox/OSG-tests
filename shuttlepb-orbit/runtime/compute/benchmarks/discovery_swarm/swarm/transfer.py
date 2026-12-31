"""Cross-run portable capability transfer; separate producer and consumer runners."""

def _require(condition,message):
    if not condition:raise RuntimeError(message)

import argparse,concurrent.futures as cf,hashlib,json,os,pathlib,random,sqlite3,sys,time
from staged import worker,OPS,ID,evaluate,search
from run import native
p=argparse.ArgumentParser();p.add_argument('phase',choices=['produce','consume']);p.add_argument('--root',required=True);p.add_argument('--out',required=True);a=p.parse_args()
root=str(pathlib.Path(a.root).resolve());out=pathlib.Path(a.out).resolve();out.mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(pathlib.Path(root)/'tools/compute-runtime'))
from service import Service
from native_bridge import export_journal,restore_journal,publish,checkout
def run(arm,db,targets):
 t=time.perf_counter()
 with cf.ProcessPoolExecutor(max_workers=4) as pool:r=list(pool.map(worker,[(arm,str(db),tuple(x),root,False) for x in targets]))
 return {'success':sum(x['success'] for x in r),'total':len(r),'seconds':time.perf_counter()-t,'methods':{m:sum(q['method']==m for q in r) for m in set(q['method'] for q in r)}}
def newlib(db):
 c=sqlite3.connect(db);c.execute('PRAGMA journal_mode=WAL');c.execute('CREATE TABLE capabilities(target TEXT PRIMARY KEY,word TEXT)');c.commit();return c
def graph_roundtrip(db,name):
 g=out/(name+'-graph');g.mkdir();native(['node',str(pathlib.Path(root)/'dist/cli/src/public.js'),'init','--workspace',str(g),'--json']);publish(g,'swarm',db);dest=out/(name+'-checkout');checkout(g,'swarm',dest);return dest/'registry.sqlite'
if a.phase=='produce':
 rng=random.Random(7103);seen=set();base=[];pairs=[];triples=[]
 while len(base)<32:
  w=rng.choices(list(OPS),k=7);v=evaluate(w)
  if v not in seen and search(v,{})[0] is not None and search(v,{},limit=100)[0] is None:base.append(w);seen.add(v)
 for group,n,first in [(pairs,64,base),(triples,32,pairs)]:
  while len(group)<n:
   w=rng.choice(first)+rng.choice(base);v=evaluate(w)
   if v not in seen:group.append(w);seen.add(v)
 # Only target permutations, not generating words, are transferred.
 (out/'targets.json').write_text(json.dumps([[evaluate(w) for w in segment] for segment in [pairs,triples]]))
 db=out/'producer-osg.sqlite';Service(db,True).close();r1=run('osg',db,[evaluate(w) for w in base]);db=graph_roundtrip(db,'producer');export_journal(db,out/'capabilities.jsonl')
 lib=out/'producer-library.sqlite';newlib(lib).close();r2=run('library',lib,[evaluate(w) for w in base]);c=sqlite3.connect(lib);(out/'library.json').write_text(json.dumps(c.execute('SELECT target,word FROM capabilities ORDER BY target').fetchall()));c.close()
 print(json.dumps({'phase':'produce','osg':r1,'library':r2,'files':{n:hashlib.sha256((out/n).read_bytes()).hexdigest() for n in ['targets.json','capabilities.jsonl','library.json']}}))
else:
 targets=json.loads((out/'targets.json').read_text());result={}
 for arm in ['stateless','library','osg']:
  db=out/(arm+'-consumer.sqlite')
  if arm=='library':
   c=newlib(db)
   for k,v in json.loads((out/'library.json').read_text()):
    _require(evaluate(json.loads(v))==tuple(bytes.fromhex(k)),'Benchmark verification failed: transfer.py:39');c.execute('INSERT INTO capabilities VALUES (?,?)',(k,v))
   c.commit();c.close()
  elif arm=='osg':
   dest=out/'restored';restore_journal(out/'capabilities.jsonl',dest);db=graph_roundtrip(dest/'registry.sqlite','consumer')
  result[arm]=[run(arm,db,x) for x in targets]
 print(json.dumps({'phase':'consume','results':result,'files':{n:hashlib.sha256((out/n).read_bytes()).hexdigest() for n in ['targets.json','capabilities.jsonl','library.json']}}))
