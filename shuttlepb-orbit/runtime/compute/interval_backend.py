# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Explicit local Julia candidate execution; independent rational fallback.
The MCP server never spawns this process. Operator owns the Julia project.
"""
import argparse,json,subprocess,hashlib
from pathlib import Path
from fractions import Fraction
from engine import Budget,canonical,req,Fault
from compute5 import interval,parse_fraction
def run(project,problem):
    project=Path(project).resolve()
    manifest=project/'Manifest.toml';req(manifest.is_file() and (project/'Project.toml').is_file(),'Pinned Julia Project.toml and Manifest.toml required')
    exact=interval(problem,Budget({'max_ms':10000,'max_work':30000000}))
    body=exact['receipt']['body'];fmt=lambda x:'/'.join(x)
    arguments=[*map(fmt,body['domain']),str(body['parts']),*map(fmt,body['coefficients'])]
    before=hashlib.sha256(manifest.read_bytes()).hexdigest()
    result=subprocess.run(['julia','--startup-file=no','--history-file=no','--project='+str(project),str(Path(__file__).with_name('julia_interval.jl').resolve()),*arguments],capture_output=True,text=True,timeout=120,check=True)
    req(hashlib.sha256(manifest.read_bytes()).hexdigest()==before,'Julia manifest changed')
    vals=result.stdout.strip().split();req(len(vals)==2,'Unexpected Julia output')
    # Compare the actual IEEE binary64 endpoint, not the rounded decimal value.
    lo,hi=map(lambda s:Fraction.from_float(float(s)),vals)
    a,z=[Fraction(int(n),int(d)) for n,d in body['bounds']]
    return {'exact':exact,'julia':{'bounds':vals,'manifest_sha256':before,'contains_exact_horner_enclosure':lo<=a<=z<=hi,'verification':'candidate_only; independent exact receipt is authoritative'}}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--project',required=True);p.add_argument('--problem',required=True);a=p.parse_args()
    try:
        with open(a.problem,'rb') as f:raw=f.read(65537)
        req(len(raw)<=65536,'Problem too large');print(canonical(run(a.project,json.loads(raw))))
    except (Fault,OSError,ValueError,subprocess.SubprocessError) as e:raise SystemExit(str(e))
if __name__=='__main__':main()
