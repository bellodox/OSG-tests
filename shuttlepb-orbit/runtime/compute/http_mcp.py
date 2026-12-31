#!/usr/bin/env python3
"""Local authenticated MCP JSON-only HTTP transport (2025-11-25 subset).
Static separate read/publish bearer tokens, NOT MCP OAuth resource discovery.
Bind loopback only. Do not expose directly on the Internet. An authenticated
TLS/OAuth resource-server gateway is required for public/cloud integration.
"""
import argparse, hmac, json, os, re, secrets, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
for k in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'):os.environ[k]=os.environ.get('OSG_COMPUTE_THREADS','1')
from service import Service,tool_list
from server import parse,MAX_LINE
SUPPORTED=('2025-11-25','2025-06-18')
MAX_SESSIONS=32
SESSION_TTL=900

class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*args):pass  # Never log headers, bodies, tokens or user math.
    def setup(self):super().setup();self.connection.settimeout(12)
    def respond(self,status,payload=None,headers=None):
        raw=b'' if payload is None else json.dumps(payload,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('utf-8')
        self.send_response(status);self.send_header('Content-Length',str(len(raw)));self.send_header('Cache-Control','no-store');self.send_header('Connection','close');self.send_header('X-Content-Type-Options','nosniff')
        if payload is not None:self.send_header('Content-Type','application/json')
        for k,v in (headers or {}).items():self.send_header(k,v)
        self.end_headers();self.close_connection=True
        if raw:self.wfile.write(raw)
    def error(self,status,message):self.respond(status,{'error':message})
    def authenticate(self):
        # Local-only audience: deny spoofed DNS host and all unapproved browser origins.
        expected={'127.0.0.1:'+str(self.server.server_port),'localhost:'+str(self.server.server_port)}
        if len(self.headers.get_all('Host') or [])!=1 or self.headers.get('Host') not in expected:self.error(403,'Host rejected');return None
        origins=self.headers.get_all('Origin') or []
        if len(origins)>1 or (origins and origins[0] not in self.server.origins):self.error(403,'Origin rejected');return None
        if self.path!='/mcp':self.error(404,'Unknown endpoint');return None
        auth=self.headers.get_all('Authorization') or []
        if len(auth)==1 and auth[0].startswith('Bearer '):
            token=auth[0][7:];
            if self.server.publish_token and hmac.compare_digest(token.encode(),self.server.publish_token):return 'publish'
            if hmac.compare_digest(token.encode(),self.server.read_token):return 'read'
        self.respond(401,{'error':'Bearer authentication required'},{'WWW-Authenticate':'Bearer realm="osg-compute-local"'});return None
    def session(self,scope):
        now=time.monotonic();sessions=self.server.sessions
        for sid in list(sessions):
            if now-sessions[sid]['last']>SESSION_TTL:del sessions[sid]
        sid=self.headers.get('Mcp-Session-Id');v=sessions.get(sid)
        if not v or v['scope']!=scope:self.error(404,'Unknown or expired session');return None
        if self.headers.get('MCP-Protocol-Version',v['version'])!=v['version']:self.error(400,'Wrong protocol version');return None
        v['last']=now;return v
    def do_GET(self):
        if self.authenticate() is not None:self.respond(405,None,{'Allow':'POST, DELETE'})
    def do_DELETE(self):
        scope=self.authenticate()
        if scope is None:return
        if self.session(scope) is None:return
        del self.server.sessions[self.headers.get('Mcp-Session-Id')];self.respond(204)
    def do_POST(self):
        scope=self.authenticate()
        if scope is None:return
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length') or [])!=1:self.error(400,'Require one bounded Content-Length');return
        try:n=int(self.headers['Content-Length'])
        except (ValueError,TypeError):self.error(400,'Bad Content-Length');return
        if not 0<n<=MAX_LINE:self.error(413,'Request size limit');return
        if self.headers.get_content_type()!='application/json':self.error(415,'Require JSON');return
        accept=self.headers.get('Accept','')
        if 'application/json' not in accept or 'text/event-stream' not in accept:self.error(406,'Accept JSON and SSE');return
        try:m=parse(self.rfile.read(n))
        except (ValueError,UnicodeError,RecursionError,TimeoutError):self.error(400,'Invalid JSON');return
        if type(m) is not dict or m.get('jsonrpc')!='2.0' or type(m.get('method')) is not str or type(m.get('params',{})) is not dict:self.error(400,'Invalid JSON-RPC request');return
        method=m['method'];p=m.get('params',{});id=m.get('id');rpc=lambda value:{'jsonrpc':'2.0','id':id,'result':value}
        if 'id' in m and type(id) not in (str,int):self.error(400,'Invalid request ID');return
        if method=='initialize':
            if 'id' not in m or 'Mcp-Session-Id' in self.headers or type(p.get('protocolVersion')) is not str or type(p.get('clientInfo')) is not dict or type(p.get('capabilities')) is not dict:self.error(400,'Invalid initialization');return
            now=time.monotonic()
            for sid in list(self.server.sessions):
                if now-self.server.sessions[sid]['last']>SESSION_TTL:del self.server.sessions[sid]
            if len(self.server.sessions)>=MAX_SESSIONS:self.error(429,'Session capacity');return
            v=p['protocolVersion'] if p['protocolVersion'] in SUPPORTED else SUPPORTED[0];sid=secrets.token_urlsafe(24);self.server.sessions[sid]={'version':v,'scope':scope,'last':now,'ready':False}
            self.respond(200,rpc({'protocolVersion':v,'capabilities':{'tools':{'listChanged':False}},'serverInfo':{'name':'osg-compute','version':'0.4.0-compute.17'},'instructions':'Local bounded computation; exact and numeric results distinguished. Publish requires authorized scope and expected HEAD.'}),{'Mcp-Session-Id':sid});return
        session=self.session(scope)
        if session is None:return
        if 'id' not in m:
            if method=='notifications/initialized':session['ready']=True
            self.respond(202);return
        if method=='ping':self.respond(200,rpc({}));return
        if not session['ready']:self.error(400,'Complete initialization');return
        if method=='tools/list' and p.get('cursor') is None:self.respond(200,rpc({'tools':tool_list()}));return
        if method=='tools/call':
            if type(p.get('name')) is not str or type(p.get('arguments',{})) is not dict:self.error(400,'Invalid tool call');return
            # Scope is determined by the authenticated token on every request.
            self.server.service.allow_publish=(scope=='publish')
            try:r=self.server.service.call(p['name'],p.get('arguments',{}))
            finally:self.server.service.allow_publish=False
            self.respond(200,rpc({'content':[{'type':'text','text':json.dumps(r,separators=(',',':'),ensure_ascii=True,allow_nan=False)}],'structuredContent':r,'isError':not r['ok']}));return
        self.respond(200,{'jsonrpc':'2.0','id':id,'error':{'code':-32601,'message':'Method not found'}})

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--store',required=True);p.add_argument('--port',type=int,default=8766);p.add_argument('--allow-origin',action='append',default=[]);a=p.parse_args()
    r=os.environ.get('OSG_COMPUTE_READ_TOKEN','').encode();w=os.environ.get('OSG_COMPUTE_PUBLISH_TOKEN','').encode()
    if len(r)<32 or (w and (len(w)<32 or hmac.compare_digest(r,w))):p.error('Set distinct operator-generated tokens (at least 32 bytes); publish token is optional')
    server=HTTPServer(('127.0.0.1',a.port),Handler);server.read_token=r;server.publish_token=w;server.origins=set(a.allow_origin);server.sessions={};server.service=Service(a.store,False)
    # Emit only loopback endpoint for local harness discovery (no credentials).
    print(f'http://127.0.0.1:{server.server_port}/mcp',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.service.close();server.server_close()
if __name__=='__main__':main()
