#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Convert canonical exact journals; math validation before output."""
import argparse
from pathlib import Path
from engine import canonical,Budget
from compute6 import unpack,pack,MAX_JOURNAL
from compute5 import replay
p=argparse.ArgumentParser();p.add_argument('mode',choices=['pack','unpack']);p.add_argument('source');p.add_argument('destination');a=p.parse_args()
with Path(a.source).open('rb') as f:raw=f.read(MAX_JOURNAL+1)
rows=unpack(raw.decode('ascii'));b=Budget({'max_work':30_000_000,'max_ms':10000})
seen=set()
for r in rows:
    if r['id'] in seen:raise ValueError('Duplicate receipt')
    replay(r,b);seen.add(r['id'])
out=pack(rows) if a.mode=='pack' else ''.join(canonical(r)+'\n' for r in rows)
with Path(a.destination).open('x',encoding='ascii') as f:f.write(out)
print(f'{len(rows)} verified by local kernel; {len(raw)} -> {len(out)} bytes')
