# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Operator-only proof checking in an already installed, trusted Lean project.
Do not run untrusted Lean source or untrusted task statements on the host:
Lean elaboration can execute code. Use isolated offline OS process/container.
This produces local checker evidence, NOT a portable native proof certificate.
"""
import argparse,json,subprocess,tempfile,re,hashlib
from pathlib import Path
from engine import req,sha,canonical,Fault,exact_keys
from proof_tasks import pins,name,bounded_text
KERNEL_PROGRAM=Path(__file__).with_name('osg_kernel_check.lean')
ALLOWED_AXIOMS={'propext','Classical.choice','Quot.sound'}
def kernel_check(project,stmt_imports,goals,proof_modules,pairs,timeout=600,extra_lean_path=()):
    """Statement-isolated check. goals: {goal_name: statement_text}. The statements are compiled in a module that imports only
    stmt_imports (trusted, never a proof module); proof_modules are then imported as data by a Lean program that adds
    `theorem osgTaskCheck : GOAL := THEOREM` to the kernel directly (osg_kernel_check.lean). No text of a proof module is parsed
    or elaborated, so macros, notation or syntax defined there cannot change what a statement says. pairs: [(goal_name, theorem_name)].
    Returns (results, challenge_sha256) with results[(goal,theorem)] = (ok, axioms_or_reason)."""
    project=Path(project).resolve()
    for g in goals:name(g)
    for g,t in pairs:name(g);name(t)
    src='\n'.join('import '+x for x in sorted(set(stmt_imports)))+'\n\n'+'\n'.join('def '+g+' : Prop := ('+goals[g]+')' for g in sorted(goals))+'\n'
    with tempfile.TemporaryDirectory() as tmp:
        tmp=Path(tmp);(tmp/'OsgStmt.lean').write_text(src);(tmp/'pairs.txt').write_text(''.join(g+' '+t+'\n' for g,t in pairs))
        env=subprocess.run(['lake','env','printenv','LEAN_PATH'],cwd=project,capture_output=True,text=True,timeout=60,check=True).stdout.strip()
        r=subprocess.run(['lake','env','lean','--root='+str(tmp),'-o',str(tmp/'OsgStmt.olean'),str(tmp/'OsgStmt.lean')],cwd=project,capture_output=True,text=True,timeout=timeout)
        req(r.returncode==0,'Statement module did not compile: '+(r.stdout+r.stderr)[-300:])
        kp=tmp/'osg_kernel_check.lean';kp.write_text(KERNEL_PROGRAM.read_text())
        r=subprocess.run(['lake','env','sh','-c','LEAN_PATH="$LEAN_PATH:'+':'.join([str(tmp)]+[str(Path(x).resolve()) for x in extra_lean_path])+'" exec lean --run "$0" "$@"',str(kp),'OsgStmt',','.join(sorted(set(proof_modules))),str(tmp/'pairs.txt')],cwd=project,capture_output=True,text=True,timeout=timeout)
    out={}
    for line in r.stdout.splitlines():
        m=re.fullmatch(r'OSG_KERNEL_OK (\S+) (\S+) \[([^\]]*)\]',line)
        if m:
            ax=[x.strip() for x in m.group(3).split(',') if x.strip()]
            out[(m.group(1),m.group(2))]=(set(ax)<=ALLOWED_AXIOMS,ax if set(ax)<=ALLOWED_AXIOMS else 'Unexpected axiom dependency: '+','.join(ax));continue
        m=re.fullmatch(r'OSG_KERNEL_REJECTED (\S+) (\S+) (.*)',line)
        if m:out[(m.group(1),m.group(2))]=(False,m.group(3))
    for pr in pairs:out.setdefault(tuple(pr),(False,'no verdict from the kernel check: '+(r.stderr or r.stdout)[-200:]))
    ch=hashlib.sha256((src+'\n--kernel '+hashlib.sha256(KERNEL_PROGRAM.read_bytes()).hexdigest()+'\n'+'\n'.join(sorted(set(proof_modules)))+'\n'+'\n'.join(g+' '+t for g,t in pairs)).encode()).hexdigest()
    return out,ch
def run(project,task,proof_module,theorem):
    project=Path(project).resolve();name(proof_module);name(theorem)
    exact_keys(task,('id','version','statement','assumptions','imports','dependencies','pins','source_receipt'))
    req(task['version']=='osg-proof-task-v1' and task['id']==sha({k:v for k,v in task.items() if k!='id'}),'Task digest mismatch')
    p=pins(task['pins']);req((project/'lean-toolchain').read_text().strip()==p['lean_toolchain'],'Lean toolchain pin mismatch')
    manifest=project/'lake-manifest.json';raw=manifest.read_bytes();entries=json.loads(raw)['packages']
    for pkg,key in [('mathlib','mathlib_revision'),('leancert','leancert_revision')]:
        if key not in p:continue
        matches=[e for e in entries if e['name'].lower()==pkg]
        req(len(matches)==1 and matches[0].get('rev')==p[key],'Manifest package pin mismatch: '+pkg)
        # Local dependency checkout must actually match the declaration.
        path=project/'.lake'/'packages'/matches[0]['name']
        rev=subprocess.run(['git','-C',str(path),'rev-parse','HEAD'],capture_output=True,text=True,check=True,timeout=10).stdout.strip()
        dirty=subprocess.run(['git','-C',str(path),'status','--porcelain'],capture_output=True,text=True,check=True,timeout=10).stdout
        req(rev==p[key] and not dirty,'Dirty or mismatched dependency: '+pkg)
    req(type(task['assumptions']) is list and not task['assumptions'],'Checker requires complete theorem proposition including all assumptions')
    stmt=bounded_text(task['statement']);stmt_imports=sorted(set(name(x) for x in task['imports'])-{proof_module})
    # Statement isolation: the goal is compiled from the task statement alone, the proof module is imported as data, and the kernel
    # checks `theorem osgTaskCheck : goal := theorem` directly (see kernel_check). A proof module cannot redefine what the goal means.
    res,ch=kernel_check(project,stmt_imports,{'osgGoal':stmt},[proof_module],[('osgGoal',theorem)],timeout=120)
    ok,info=res[('osgGoal',theorem)]
    req(ok,'Kernel check failed: '+str(info))
    axioms=info
    req(manifest.read_bytes()==raw,'Lean manifest changed')
    return {'status':'local_checker_passed','task_id':task['id'],'theorem':theorem,'proof_module':proof_module,'pins':p,'axioms':axioms,'manifest_sha256':hashlib.sha256(raw).hexdigest(),'check_source_sha256':ch,'portable_verified':False,'trust':'operator_trusted_project_and_compiled_imports'}
def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--project',required=True);ap.add_argument('--task',required=True);ap.add_argument('--proof-module',required=True);ap.add_argument('--theorem',required=True);ap.add_argument('--trusted-isolated-project',action='store_true',required=True);a=ap.parse_args()
    try:
        with open(a.task,'rb') as f:raw=f.read(65537)
        req(len(raw)<=65536,'Task too large');print(canonical(run(a.project,json.loads(raw),a.proof_module,a.theorem)))
    except (Fault,OSError,ValueError,subprocess.SubprocessError) as e:raise SystemExit(str(e))
if __name__=='__main__':main()
