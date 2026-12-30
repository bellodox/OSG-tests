#!/bin/sh
# One solver run on the host. usage: one_run.sh <case> <mpi processes> <rep> <runner label> <image> <out dir>
set -eu
case_name=$1; np=$2; rep=$3; runner=$4; image=$5; out=$6
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
cp "$here/../model/$case_name/"*.rad "$here/run_case.sh" "$work/"
mkdir -p "$out"
start=$(date +%s)
docker run --rm -v "$work":/work -w /work "$image" ./run_case.sh "$case_name" "$np"
seconds=$(( $(date +%s) - start ))
python3 "$here/normalize.py" "$work" "$case_name" "$out/result.json"
first=$(ls "$work/$case_name"A[0-9]*.vtk | head -1)
last=$(ls "$work/$case_name"A[0-9]*.vtk | tail -1)
python3 "$here/map_render_mesh.py" "$first" "$last" "$here/../model/deltaglider_ns.msh" "$out/render_mesh.json"
CPU=$( (lscpu | sed -n 's/^Model name:[[:space:]]*//p' | head -1) ) \
CASE=$case_name NP=$np REP=$rep RUNNER=$runner IMAGE=$image SECONDS_RUN=$seconds OUT=$out python3 - <<'PY'
import json, os, platform
e = os.environ
p = e["OUT"] + "/result.json"
r = json.load(open(p))
r.update(case=e["CASE"], np=int(e["NP"]), rep=int(e["REP"]), runner=e["RUNNER"], image=e["IMAGE"],
         seconds=int(e["SECONDS_RUN"]), arch=platform.machine(), cpu=e["CPU"] or "unknown",
         render_mesh=json.load(open(e["OUT"] + "/render_mesh.json")))
json.dump(r, open(p, "w"), indent=1)
PY
# One full set of results per case is kept for viewing.
if [ "${KEEP_FRAMES:-0}" = 1 ]; then
  tar -C "$work" -czf "$out/frames.tar.gz" $(cd "$work" && ls "$case_name"A[0-9]*.vtk "$case_name"T01.csv "$case_name"_000[01].out)
fi
rm -rf "$work" 2>/dev/null || sudo rm -rf "$work"
