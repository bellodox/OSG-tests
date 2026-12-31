#!/usr/bin/env python3
"""Minimal example AI-side MCP stdio client and single-call CLI.
Uses a locally owned subprocess only; no cloud credentials or HTTP bypass.
"""
from __future__ import annotations
import argparse,json,pathlib,subprocess,sys,time
ROOT=pathlib.Path(__file__).resolve().parent
class Client:
    def __init__(self,store,allow_publish=False):
        argv=[sys.executable,str(ROOT/'server.py'),'--store',str(store)]
        if allow_publish:argv.append('--allow-publish')
        self.proc=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=None,text=True,encoding='utf-8',bufsize=1);self.request_id=0
        self.info=self.request('initialize',{'protocolVersion':'2025-11-25','capabilities':{},'clientInfo':{'name':'osg-compute-example-client','version':'0.1.0'}})
        self.send({'jsonrpc':'2.0','method':'notifications/initialized'})
    def send(self,message):self.proc.stdin.write(json.dumps(message,separators=(',',':'),ensure_ascii=True)+'\n');self.proc.stdin.flush()
    def request(self,method,params=None):
        self.request_id+=1;self.send({'jsonrpc':'2.0','id':self.request_id,'method':method,'params':params or {}});line=self.proc.stdout.readline()
        if not line:raise RuntimeError('Compute subprocess stopped')
        res=json.loads(line)
        if res.get('id')!=self.request_id:raise RuntimeError('Unexpected response identifier')
        if 'error' in res:raise RuntimeError(res['error'])
        return res['result']
    def call(self,name,args):
        reply=self.request('tools/call',{'name':name,'arguments':args});out=json.loads(reply['content'][0]['text'])
        if reply.get('structuredContent',out)!=out or reply['isError']!= (not out['ok']):raise RuntimeError('Inconsistent MCP result')
        return out
    def close(self):
        if self.proc.stdin:self.proc.stdin.close()
        try:self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:self.proc.kill();self.proc.wait(timeout=5)
        if self.proc.stdout:self.proc.stdout.close()
    def __enter__(self):return self
    def __exit__(self,*args):self.close()

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--store',required=True);p.add_argument('--allow-publish',action='store_true');p.add_argument('--list',action='store_true');p.add_argument('--tool');p.add_argument('--input',default='-',help='JSON argument file or - for stdin');a=p.parse_args()
    if not a.list and not a.tool:p.error('Supply --list or --tool')
    with Client(a.store,a.allow_publish) as c:
        if a.list:r=c.request('tools/list')
        else:
            text=sys.stdin.read() if a.input=='-' else pathlib.Path(a.input).read_text(encoding='utf-8');r=c.call(a.tool,json.loads(text))
        print(json.dumps(r,indent=2));sys.exit(1 if r.get('ok') is False else 0)
if __name__=='__main__':main()
