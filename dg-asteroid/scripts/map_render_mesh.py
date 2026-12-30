"""Move the DeltaGlider render-mesh vertices by the crash displacement and hash them (numbers only).

usage: map_render_mesh.py <first.vtk> <last.vtk> <deltaglider_ns.msh> <out.json>
"""
import hashlib
import json
import sys

import numpy as np

from msh import read_groups
from normalize import read_vtk


def nodes(path):
    v = read_vtk(path)
    ids = np.array(v["arrays"][("POINT_DATA", "NODE_ID")], int)
    xyz = np.array([p.split() for p in v["points"]], float)
    order = np.argsort(ids, kind="stable")
    used = np.zeros(len(ids), bool)
    for cell in v["cells"]:
        used[[int(k) for k in cell]] = True
    order = order[used[order]]                      # drop the rigid-wall outline points
    return ids[order], xyz[order]


ids0, start = nodes(sys.argv[1])
ids1, end = nodes(sys.argv[2])
common, a, b = np.intersect1d(ids0, ids1, return_indices=True)
start, move = start[a], end[b] - start[a]
render = np.vstack([v for v, _ in read_groups(sys.argv[3])])
moved = []
for chunk in np.array_split(render, 64):
    d = np.linalg.norm(chunk[:, None, :] - start[None, :, :], axis=2)
    near = np.argpartition(d, 4, axis=1)[:, :4]
    w = 1.0 / (np.take_along_axis(d, near, 1) + 1e-6)
    moved.append(chunk + (move[near] * (w / w.sum(1, keepdims=True))[..., None]).sum(1))
moved = np.vstack(moved)
shift = np.linalg.norm(moved - render, axis=1)
json.dump({"render_vertices": len(render), "moved_sha256": hashlib.sha256(np.round(moved, 5).tobytes()).hexdigest(),
           "max_shift_m": round(float(shift.max()), 3), "median_shift_m": round(float(np.median(shift)), 3),
           "length_before_m": round(float(np.ptp(render[:, 2])), 3),
           "length_after_m": round(float(np.ptp(moved[:, 2])), 3)}, open(sys.argv[4], "w"), indent=1)
