#!/usr/bin/env python3
"""Bounded local MCP stdio server implementing the 2025-11-25 handshake subset.
No network listeners, credentials, subprocess execution or cloud mutation.
"""
import argparse
import json
import sys
import os
# Avoid oversubscription on many tiny numerical contractions. Override with
# OSG_COMPUTE_THREADS only in a controlled deployment.
for _k in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'):os.environ[_k]=os.environ.get('OSG_COMPUTE_THREADS','1')
from service import Service,tool_list
MAX_LINE=1_048_576
SUPPORTED=('2025-11-25','2025-06-18','2025-03-26','2024-11-05')

def no_duplicate(pairs):
    d={}
    for k,v in pairs:
        if k in d:raise ValueError('duplicate key')
        d[k]=v
    return d

def parse(line):return json.loads(line.decode('utf-8'),object_pairs_hook=no_duplicate,parse_constant=lambda x:(_ for _ in ()).throw(ValueError('nonfinite number')))
def send(obj):
    sys.stdout.write(json.dumps(obj,separators=(',',':'),ensure_ascii=True,allow_nan=False)+'\n');sys.stdout.flush()
def error(id,code,msg):send({'jsonrpc':'2.0','id':id,'error':{'code':code,'message':msg}})
def result(id,value):send({'jsonrpc':'2.0','id':id,'result':value})

def serve(service):
    phase='new';version=SUPPORTED[0]
    while True:
        line=sys.stdin.buffer.readline(MAX_LINE+1)
        if not line:break
        if len(line)>MAX_LINE or not line.endswith(b'\n'):
            error(None,-32600,'Frame exceeds limit or lacks newline');break
        try:m=parse(line)
        except (ValueError,UnicodeError,RecursionError):error(None,-32700,'Parse error');continue
        if type(m) is not dict or m.get('jsonrpc')!='2.0' or type(m.get('method')) is not str:
            error(None,-32600,'Invalid request');continue
        id=m.get('id');method=m['method'];params=m.get('params',{})
        if 'id' not in m:
            if method=='notifications/initialized' and phase=='negotiated':phase='ready'
            # No asynchronous tasks, progress or subscriptions are advertised.
            continue
        if type(id) not in (int,str) or type(params) is not dict:
            error(None,-32600,'Invalid request ID or params');continue
        if method=='ping':result(id,{});continue
        if method=='initialize':
            if phase!='new':error(id,-32600,'Already initialized');continue
            v=params.get('protocolVersion');client=params.get('clientInfo')
            if type(v) is not str or type(client) is not dict or type(params.get('capabilities')) is not dict:
                error(id,-32602,'Missing initialization parameters');continue
            version=v if v in SUPPORTED else SUPPORTED[0];phase='negotiated'
            result(id,{'protocolVersion':version,'capabilities':{'tools':{'listChanged':False}},'serverInfo':{'name':'osg-compute','version':'0.4.0-compute.20'},'instructions':'Bounded exact mathematics and numerical computational families. Prefer verified capabilities; circuit outputs are numeric, not exact. Local publication is explicit and requires expected_head. No OSG Cloud writes.'});continue
        if phase!='ready':error(id,-32002,'Initialize and send notifications/initialized first');continue
        if method=='tools/list':
            if params.get('cursor') is not None:error(id,-32602,'No additional tool page');continue
            result(id,{'tools':tool_list()});continue
        if method=='tools/call':
            name=params.get('name');args=params.get('arguments',{})
            if type(name) is not str or type(args) is not dict:error(id,-32602,'Invalid tool call');continue
            value=service.call(name,args)
            response={'content':[{'type':'text','text':json.dumps(value,separators=(',',':'),ensure_ascii=True,allow_nan=False)}],'isError':not value['ok']}
            if version in ('2025-11-25','2025-06-18'):response['structuredContent']=value
            result(id,response);continue
        error(id,-32601,'Method not found')

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--store',required=True,help='Separate local SQLite registry, not an OSG native store');p.add_argument('--allow-publish',action='store_true',help='Enable explicit local capability publication (default off)')
    a=p.parse_args();s=Service(a.store,a.allow_publish)
    try:serve(s)
    finally:s.close()
if __name__=='__main__':main()
