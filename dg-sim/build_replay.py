"""Turn one finished OpenCourant leg into the replay file CrashReplay.dll reads.

usage: build_replay.py <case> <leg result dir> <deltaglider_ns.msh> <out .bin>
"""
import struct
import sys
import tarfile
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "dg-asteroid" / "scripts"))
from msh import read_groups  # noqa: E402
from normalize import read_vtk  # noqa: E402

MASS, GAP = 11000.0, 0.05
case, leg, msh, out = sys.argv[1], Path(sys.argv[2]), sys.argv[3], sys.argv[4]


def nums(rows):
    return np.array([r.split() for r in rows], float)


with tempfile.TemporaryDirectory() as tmp:
    with tarfile.open(leg / "frames.tar.gz") as tar:
        tar.extractall(tmp, filter="data")
    frames = []
    for path in sorted(Path(tmp).glob(f"{case}A*.vtk")):
        v = read_vtk(path)
        ids = np.array(v["arrays"][("POINT_DATA", "NODE_ID")], int)
        frames.append((float(v["time"].split()[0]), ids, nums(v["points"]),
                       nums(v["arrays"][("POINT_DATA", "Velocity")]), v))

_, ids0, pts0, _, v0 = frames[0]
# glider triangles only: element 0 is the wall quad and its marker
eid = np.array(v0["arrays"][("CELL_DATA", "ELEMENT_ID")], int)
tri = np.array([[int(k) for k in c[:3]] for c, e in zip(v0["cells"], eid) if e != 0])
nodes = np.unique(tri)
local = {n: i for i, n in enumerate(nodes)}
tri_l = np.vectorize(local.get)(tri)
a, b, c = (pts0[tri[:, k]] for k in range(3))
area = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
mass = np.zeros(len(nodes))
for k in range(3):
    np.add.at(mass, tri_l[:, k], area / 3)
mass *= MASS / mass.sum()
node_ids = ids0[nodes]


def pick(ids, arr):
    order = np.argsort(ids)
    return arr[order[np.searchsorted(ids[order], node_ids)]]


start = pick(ids0, pts0)
groups = [g for g, _ in read_groups(msh)]
render = np.vstack(groups)
# every render vertex follows its 4 nearest FE nodes (same weights as map_render_mesh.py)
near, weight = [], []
for chunk in np.array_split(render, 64):
    d = np.linalg.norm(chunk[:, None, :] - start[None, :, :], axis=2)
    n = np.argpartition(d, 4, axis=1)[:, :4]
    w = 1.0 / (np.take_along_axis(d, n, 1) + 1e-6)
    near.append(n)
    weight.append(w / w.sum(1, keepdims=True))
near, weight = np.vstack(near), np.vstack(weight)


def to_render(node_values):
    return (node_values[near] * weight.reshape(weight.shape + (1,) * (node_values.ndim - 1))).sum(1)


com0 = mass @ start / MASS
records = []
for t, ids, pts, vel, _ in frames:
    p = pick(ids, pts)
    com = mass @ p / MASS - com0
    records.append((t * 1.0, com, mass @ pick(ids, vel) / MASS, to_render(p - start) - com))

# permanent damage: what is left of the last frame after removing the rigid motion of the rear half
last = pick(frames[-1][1], frames[-1][2])
rear = start[:, 2] < 0
p0, p1 = start[rear].mean(0), last[rear].mean(0)
u, _, vt = np.linalg.svd((start[rear] - p0).T @ (last[rear] - p1))
rot = vt.T @ np.diag([1, 1, np.sign(np.linalg.det(vt.T @ u.T))]) @ u.T
residual = np.linalg.norm(last - ((start - p0) @ rot.T + p1), axis=1)
vf = frames[-1][4]
eps = np.array(vf["arrays"][("CELL_DATA", "2DELEM_Plastic_Strain")], float)
eidf = np.array(vf["arrays"][("CELL_DATA", "ELEMENT_ID")], int)
idsf = frames[-1][1]
plastic_by_id = {}
for c, e, s in zip(vf["cells"], eidf, eps):
    if e:
        for k in c[:3]:
            plastic_by_id[idsf[int(k)]] = max(plastic_by_id.get(idsf[int(k)], 0.0), s)
plastic = np.array([plastic_by_id.get(i, 0.0) for i in node_ids])

speed = abs(records[0][2][2])
frame_dt = (records[-1][0] - records[0][0]) / (len(records) - 1)
scale = 1e-3 if records[-1][0] > 1 else 1.0  # frame times may be written in ms
frame_dt *= scale
with open(out, "wb") as f:
    f.write(struct.pack("<4sIIIdddd", b"CRSH", 1, len(records), len(groups),
                        float(start[:, 2].max()), GAP, speed, frame_dt))
    f.write(struct.pack(f"<{len(groups)}I", *[len(g) for g in groups]))
    f.write(render.astype("<f4").tobytes())
    f.write(to_render(residual).astype("<f4").tobytes())
    f.write(plastic[near].max(1).astype("<f4").tobytes())
    for t, com, vcm, disp in records:
        f.write(struct.pack("<7d", t * scale, *com, *vcm))
        f.write(disp.astype("<f4").tobytes())
print(f"{case}: frames {len(records)} dt {frame_dt:.6f} s speed {speed:.4f} m/s nose {start[:, 2].max():.4f} "
      f"com_end {records[-1][1]} vcm_end {records[-1][2]} max_residual {residual.max():.4f} "
      f"max_plastic {plastic.max():.4f}")
