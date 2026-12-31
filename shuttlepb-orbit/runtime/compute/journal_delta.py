# SPDX-License-Identifier: Apache-2.0
"""Byte-prefix transport for existing capability journals; not a proof format."""
import hashlib
import json
import os
import tempfile
from pathlib import Path
from engine import canonical,req
from native_bridge import MAX_FILE,verify_portable

VERSION='compute-capability-delta-v1'
MAX_HEADER=1024

def digest(data):return hashlib.sha256(data).hexdigest()

def read(path,limit=MAX_FILE):
    with Path(path).open('rb') as f:data=f.read(limit+1)
    req(len(data)<=limit,'Oversized journal','SIZE_LIMIT');return data

def stage(data,out,verify=False):
    out=Path(out);req(not out.exists(),'Output already exists','STORE_ERROR')
    fd,tmp=tempfile.mkstemp(prefix='.compute-delta-',dir=out.parent)
    try:
        with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        if verify:verify_portable(tmp)
        os.link(tmp,out)
    finally:os.unlink(tmp)

def create_delta(base,target,out):
    a=read(base);b=read(target)
    req(a and a.endswith(b'\n') and b.startswith(a),'Target must retain exact complete base prefix','VERIFY_FAILED')
    # Verify the exact staged bytes, not a mutable input pathname.
    with tempfile.TemporaryDirectory() as d:
        checked=Path(d)/'target.jsonl';checked.write_bytes(b);verify_portable(checked)
    manifest={'version':VERSION,'base_sha256':digest(a),'base_bytes':len(a),'target_sha256':digest(b),'target_bytes':len(b)}
    data=(canonical(manifest)+'\n').encode('ascii')+b[len(a):]
    stage(data,out)
    return {**manifest,'delta_bytes':len(data),'suffix_bytes':len(b)-len(a)}

def apply_delta(base,delta,out):
    a=read(base);data=read(delta,MAX_FILE+MAX_HEADER)
    header,sep,suffix=data.partition(b'\n')
    req(sep and len(header)<=MAX_HEADER,'Invalid delta header','VERIFY_FAILED')
    m=json.loads(header)
    req(type(m) is dict and set(m)=={'version','base_sha256','base_bytes','target_sha256','target_bytes'} and m['version']==VERSION and canonical(m).encode('ascii')==header,'Invalid delta manifest','VERIFY_FAILED')
    req(type(m['base_bytes']) is int and type(m['target_bytes']) is int,'Invalid byte lengths','VERIFY_FAILED')
    req(a and a.endswith(b'\n') and len(a)==m['base_bytes'] and digest(a)==m['base_sha256'],'Base mismatch','VERIFY_FAILED')
    b=a+suffix
    req(len(b)==m['target_bytes'] and len(b)<=MAX_FILE and digest(b)==m['target_sha256'],'Target mismatch','VERIFY_FAILED')
    stage(b,out,verify=True)
    return {**m,'delta_bytes':len(data),'suffix_bytes':len(suffix)}
