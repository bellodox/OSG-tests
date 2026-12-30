"""Build the DeltaGlider crash decks from the render mesh. Run once; the output is committed.

The render mesh is not a structural model, so this builds a closed shell around it:
voxelize, fill, take an offset iso-surface, decimate. Units: kg, m, s. Nose is +z.
"""
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pymeshlab
import trimesh
from scipy import ndimage
from skimage import measure

from cleanup import clean
from msh import read_groups

VOXEL = 0.08          # m
ISO = 0.75            # offset of the surface from the filled voxels, in voxels
EDGE = 0.25           # m, target element size
MIN_ALTITUDE = 0.06   # m, sets the explicit time step
MASS = 11000.0        # kg, EMPTY_MASS in DeltaGlider.h
DENSITY = 2700.0      # aluminium
WALL_GAP = 0.05       # m in front of the nose
SPEEDS = {"v005": 5.0, "v050": 50.0}
T_END = 0.2           # s

model = Path(__file__).resolve().parent.parent / "model"


def surface_voxels(groups):
    rng_points = []
    for v, t in groups:
        for tri in v[t]:
            a, b, c = tri
            edge = max(np.linalg.norm(b - a), np.linalg.norm(c - a), np.linalg.norm(c - b))
            n = int(edge / (VOXEL / 3)) + 2
            i, j = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
            keep = i + j <= n
            u, w = i[keep] / n, j[keep] / n
            rng_points.append(a + np.outer(u, b - a) + np.outer(w, c - a))
    return np.vstack(rng_points)


def shell():
    groups = read_groups(model / "deltaglider_ns.msh")
    pts = surface_voxels(groups)
    origin = pts.min(0) - 6 * VOXEL
    idx = np.rint((pts - origin) / VOXEL).astype(int)
    grid = np.zeros(idx.max(0) + 7, bool)
    grid[tuple(idx.T)] = True
    grid = ndimage.binary_closing(grid, iterations=1) | grid
    solid = ndimage.binary_fill_holes(grid)
    labels, n = ndimage.label(solid, structure=np.ones((3, 3, 3)))
    solid = labels == (np.argmax(np.bincount(labels.ravel())[1:]) + 1)
    dist = ndimage.gaussian_filter(ndimage.distance_transform_edt(~solid), 0.6)
    verts, faces, _, _ = measure.marching_cubes(dist, level=ISO)
    verts = verts * VOXEL + origin
    ms = pymeshlab.MeshSet()
    ms.add_mesh(pymeshlab.Mesh(verts.astype(np.float64), faces.astype(np.int32)))
    for check in (True, False, False):
        ms.meshing_isotropic_explicit_remeshing(iterations=8, targetlen=pymeshlab.PureValue(EDGE),
            checksurfdist=check, maxsurfdist=pymeshlab.PureValue(VOXEL))
    verts, faces = clean(ms.current_mesh().vertex_matrix(), ms.current_mesh().face_matrix(), MIN_ALTITUDE)
    mesh = trimesh.Trimesh(verts, faces, process=True)
    parts = mesh.split(only_watertight=False)
    mesh = max(parts, key=lambda m: m.area)
    mesh.fix_normals()
    info = {"voxel_components": int(n), "surface_parts": len(parts),
            "watertight": bool(mesh.is_watertight)}
    return mesh, info


def card(*values, w=20):
    return "".join(f"{v:>{w}}" for v in values)


def starter(mesh, thick, speed, name):
    v = np.round(mesh.vertices, 6)
    zwall = v[:, 2].max() + WALL_GAP
    out = ["#RADIOSS STARTER", "/BEGIN", name, card(2024, 0, w=10),
           card("kg", "m", "s"), card("kg", "m", "s"),
           "/TITLE", f"DeltaGlider nose impact on a rigid wall at {speed} m/s",
           "/MAT/PLAS_JOHNS/1", "Al 2024-T3", card(DENSITY, 0), card(73e9, 0.33),
           card(369e6, 684e6, 0.73, 0.18, 0), card(0, 0) + card(0, 0, w=10) + card(0),
           card(0, 0, 0, 0),
           "/PROP/SHELL/1", "skin", card(24, 0, 2, 0, w=10) + " " * 40 + card(0),
           card(0.01, 0.01, 0.01, 0, 0),
           card(3, 0, w=10) + card(f"{thick:.6f}", 0) + card(1, 1, w=10),
           "/PART/1", "DeltaGlider skin", card(1, 1, 0, w=10),
           "/NODE"]
    out += [card(i + 1, w=10) + card(*(f"{c:.6f}" for c in p)) for i, p in enumerate(v)]
    out.append("/SH3N/1")
    out += [card(e + 1, *(int(k) + 1 for k in f), w=10) for e, f in enumerate(mesh.faces)]
    out += ["/GRNOD/PART/1", "all nodes", card(1, w=10),
            "/SURF/PART/1", "all skin", card(1, w=10),
            "/INIVEL/TRA/1", "approach", card(0, 0, speed) + card(1, 0, w=10),
            "/INTER/TYPE7/1", "self contact",
            card(1, 1, 0, 0, 0, w=10) + " " * 10 + card(0, 0, 0, 0, w=10),
            card(0, 0, 0),
            card(0, 0, 0, 0) + card(0, 0, w=10),
            card(0, 0.2, 0.01, 0, 0),
            "       000" + " " * 20 + card(6, w=10) + card(0, 0, 0),
            card(0, 0, w=10) + card(0) + card(0, 0, 0, w=10) + card(0) + card(0, w=10),
            "/RWALL/PLANE/1", "asteroid surface",
            card(0, 0, 1, 0, w=10),
            card(100.0, 0.3, 0, 0) + card(0, w=10),
            card(0, 0, f"{zwall:.6f}"),
            card(0, 0, f"{zwall - 1:.6f}"),
            "/TH/PART/1", "skin", "DEF", card(1, w=10),
            "/TH/RWALL/2", "wall", "DEF", card(1, w=10),
            "/END", ""]
    return "\n".join(out)


def engine(name):
    return "\n".join([
        f"/RUN/{name}/1", str(T_END),
        "/VERS/2024",
        "/PARITH/ON",
        "/DT/SH3N/DEL", "0.9 2e-7",
        "/ANIM/DT", "0 0.001",
        "/ANIM/ELEM/EPSP",
        "/ANIM/VECT/VEL",
        "/TFILE/4", "0.0001",
        "/PRINT/-100",
        "",
    ])


mesh, info = shell()
area = float(mesh.area)
thick = MASS / (DENSITY * area)
files = {}
for name, speed in SPEEDS.items():
    d = model / name
    d.mkdir(exist_ok=True)
    (d / f"{name}_0000.rad").write_text(starter(mesh, thick, speed, name))
    (d / f"{name}_0001.rad").write_text(engine(name))
    for f in sorted(d.iterdir()):
        files[f"{name}/{f.name}"] = hashlib.sha256(f.read_bytes()).hexdigest()
np.save(model / "fe_nodes.npy", np.round(mesh.vertices, 6))
np.save(model / "fe_faces.npy", mesh.faces)
edges = mesh.edges_unique_length
tri = mesh.triangles
longest = np.max(np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2), axis=1)
info.update(altitude_min_m=round(float((2 * mesh.area_faces / longest).min()), 4))
info.update(nodes=len(mesh.vertices), triangles=len(mesh.faces), area_m2=round(area, 2),
            thickness_m=round(thick, 6), mass_kg=MASS, edge_min_m=round(float(edges.min()), 4),
            edge_median_m=round(float(np.median(edges)), 4),
            source_mesh_sha256=hashlib.sha256((model / "deltaglider_ns.msh").read_bytes()).hexdigest(),
            files=files)
(model / "model.json").write_text(json.dumps(info, indent=2) + "\n")
json.dump({k: v for k, v in info.items() if k != "files"}, sys.stdout)
