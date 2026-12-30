#!/bin/sh
# Runs inside the OpenCourant image. usage: run_case.sh <case> <mpi processes>; cwd holds the decks.
set -eu
case_name=$1
np=$2
export OMP_NUM_THREADS=1
starter -i "${case_name}_0000.rad" -np "$np" > starter.log 2>&1 || { tail -40 starter.log; exit 1; }
mpiexec --bind-to none --oversubscribe -np "$np" engine_ompi -i "${case_name}_0001.rad" > engine.log 2>&1 || { tail -40 engine.log; exit 1; }
grep -q "NORMAL TERMINATION" engine.log || { tail -40 engine.log; exit 1; }
for f in "${case_name}"A[0-9]*; do
  anim_to_vtk_linux64_gf "$f" > "$f.vtk" 2>/dev/null || anim_to_vtk_linuxa64_gf "$f" > "$f.vtk"
done
th_to_csv_linux64_gf "${case_name}T01" >/dev/null 2>&1 || th_to_csv_linuxa64_gf "${case_name}T01" >/dev/null
