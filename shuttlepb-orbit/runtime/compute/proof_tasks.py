# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Data-only proof task preparation and a selective pinned theorem catalog.
Never executes model-supplied Lean code in the MCP process.
"""
from pathlib import Path
import json
import re
from engine import req, exact_keys, sha, capid, canonical

NAME=re.compile(r'[A-Za-z_][A-Za-z0-9_.\x27]{0,255}')
REV=re.compile(r'[0-9a-f]{40}')

def name(x):
    req(type(x) is str and NAME.fullmatch(x),'Invalid Lean name');return x

def bounded_text(x,limit=8192):
    req(type(x) is str and 0<len(x.encode('utf-8'))<=limit and '\x00' not in x,'Invalid text');return x

def pins(x):
    exact_keys(x,('lean_toolchain','mathlib_revision'),('leancert_revision',))
    bounded_text(x['lean_toolchain'],128)
    req(re.fullmatch(r'leanprover/lean4:v[0-9]+\.[0-9]+\.[0-9]+(?:-rc[0-9]+)?',x['lean_toolchain']),'Require pinned Lean release')
    for k in ('mathlib_revision','leancert_revision'):
        if k in x:req(type(x[k]) is str and REV.fullmatch(x[k]),'Require exact git revision')
    return dict(x)

def task(a,b):
    p=pins(a['pins']);statement=bounded_text(a['statement']);assumptions=a.get('assumptions',[])
    req(type(assumptions) is list and len(assumptions)<=32,'Assumption limit')
    assumptions=[bounded_text(x,2048) for x in assumptions]
    imports=sorted(set(name(x) for x in a.get('imports',[])))
    deps=sorted(set(name(x) for x in a.get('dependencies',[])))
    b.charge('proof_task',1+len(deps)+len(imports))
    body={'version':'osg-proof-task-v1','statement':statement,'assumptions':assumptions,'imports':imports,'dependencies':deps,'pins':p,'source_receipt':a.get('source_receipt')}
    if body['source_receipt'] is not None:capid(body['source_receipt'])
    return {'task':{'id':sha(body),**body},'status':'unproved','verification':'none','proof_location':'external_operator_controlled','instructions':'Prove the complete statement under listed assumptions in the pinned environment; check theorem type and transitive axioms. The task ID is not proof evidence.'}

class Catalog:
    def __init__(self,path=None):
        self.entries=[];self.pins=None;self.digest=None
        if path is None:return
        with Path(path).open('rb') as f:raw=f.read(8*1024*1024+1)
        req(len(raw)<=8*1024*1024,'Catalog size cap','SIZE_LIMIT')
        d=json.loads(raw);exact_keys(d,('version','pins','entries'));req(d['version']=='osg-mathlib-index-v1','Unsupported index')
        self.pins=pins(d['pins']);entries=d['entries'];req(type(entries) is list and len(entries)<=10000,'Catalog entry limit')
        seen=set()
        for e in entries:
            exact_keys(e,('name','module','statement','dependencies','source_sha256'))
            name(e['name']);name(e['module']);bounded_text(e['statement']);capid(e['source_sha256'])
            req(type(e['dependencies']) is list and len(e['dependencies'])<=128,'Dependency limit')
            for dep in e['dependencies']:name(dep)
            req(e['name'] not in seen,'Duplicate declaration');seen.add(e['name'])
            self.entries.append(e)
        self.digest=sha(d)
    def find(self,a,b):
        req(self.pins is not None,'No configured local Mathlib catalog','NOT_FOUND')
        if 'catalog_id' in a:req(a['catalog_id']==self.digest,'Catalog version changed','STALE_HEAD')
        terms=bounded_text(a['query'],256).casefold().split();req(bool(terms),'Empty query')
        matches=[]
        for e in self.entries:
            b.charge('mathlib_index_scan')
            t=(e['name']+' '+e['module']+' '+e['statement']).casefold()
            if all(k in t for k in terms):matches.append(e)
        matches.sort(key=lambda e:e['name']);offset=a.get('offset',0);limit=a.get('limit',20)
        req(offset<=len(matches),'Invalid offset')
        return {'catalog_id':self.digest,'pins':self.pins,'matches':matches[offset:offset+limit],'next_offset':offset+limit if offset+limit<len(matches) else None,'verification':'operator_supplied_metadata_not_kernel_checked'}
