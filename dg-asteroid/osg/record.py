"""Record one finished case (two identical legs) in an OSG Compute proof ledger.

usage: record.py <runtime dir> <case> <leg1 result dir> <leg2 result dir> <out dir>
The OSG Compute runtime is not part of this repository; pass its tools/compute-runtime directory.

Entities: DG (glider centre of mass) and asteroid-face (foot point of that centre on the wall plane,
so their distance is the exact distance to the plane). One segment per 1 ms frame interval.
"""
import datetime
import hashlib
import json
import math
import os
import sys
import tarfile
import tempfile
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
from normalize import canonical, read_vtk  # noqa: E402

runtime, case, leg1, leg2, out = sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]), Path(sys.argv[5])
sys.path.insert(0, runtime)
from client import Client  # noqa: E402

MASS = 11000.0
SHIFT_X = 1000.0      # the checker needs |p| > 0; the decks have no gravity
NOSE_GAP = 0.05       # wall distance ahead of the nose in the deck (make_model.py)
CONSTANTS = {"mu": "1/1000000000", "ve": "1", "f_max": "1", "m_empty": "11000", "dt_cap": "1/500",
             "tol_v": "1/1000", "tol_p": "1/1000", "delta": "1/1000000000"}


def q(x):
    f = Fraction(format(x, ".9f"))
    return str(f.numerator) if f.denominator == 1 else f"{f.numerator}/{f.denominator}"


def dumps(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def states(frames_dir):
    """(time, centre of mass, velocity) per frame, with area-lumped nodal masses from frame 1."""
    frames = sorted(frames_dir.glob(f"{case}A*.vtk"))
    mass, rows, per_frame, nose, kinetic = None, [], [], None, 0.0
    for path in frames:
        v = read_vtk(path)
        per_frame.append(hashlib.sha256(canonical(v)).hexdigest())
        pts = [tuple(map(float, p.split())) for p in v["points"]]
        ids = [int(x) for x in v["arrays"][("POINT_DATA", "NODE_ID")]]
        vel = [tuple(map(float, s.split())) for s in v["arrays"][("POINT_DATA", "Velocity")]]
        if mass is None:
            area = {}
            for cell, eid in zip(v["cells"], v["arrays"][("CELL_DATA", "ELEMENT_ID")]):
                if int(eid) == 0:                  # the wall and its marker, not the glider
                    continue
                cell = cell[:3]                    # triangles are written as degenerate quads
                a, b, c = (pts[int(i)] for i in cell)
                u = [b[k] - a[k] for k in range(3)]
                w = [c[k] - a[k] for k in range(3)]
                t = 0.5 * math.sqrt((u[1] * w[2] - u[2] * w[1]) ** 2 + (u[2] * w[0] - u[0] * w[2]) ** 2
                                    + (u[0] * w[1] - u[1] * w[0]) ** 2)
                for i in cell:
                    area[ids[int(i)]] = area.get(ids[int(i)], 0.0) + t / 3
            total = sum(area.values())
            mass = {i: MASS * a / total for i, a in area.items()}
            nose = max(p[2] for p, i in zip(pts, ids) if i in mass)
        com = [sum(mass.get(i, 0) * p[k] for p, i in zip(pts, ids)) / MASS for k in range(3)]
        vcm = [sum(mass.get(i, 0) * s[k] for s, i in zip(vel, ids)) / MASS for k in range(3)]
        kinetic = 0.5 * sum(mass.get(i, 0) * sum(c * c for c in s) for s, i in zip(vel, ids))
        rows.append((float(v["time"].split()[0]), com, vcm))
    digest = hashlib.sha256("".join(per_frame).encode()).hexdigest()
    return rows, digest, nose, kinetic


def main():
    r1 = json.loads((leg1 / "result.json").read_text())
    r2 = json.loads((leg2 / "result.json").read_text())
    same = {k: r1[k] == r2[k] for k in ("frames_sha256", "time_history_sha256", "energy")}
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(leg1 / "frames.tar.gz") as tar:
            tar.extractall(tmp, filter="data")
        rows, digest, nose, kinetic = states(Path(tmp))
    if digest != r1["frames_sha256"]:
        sys.exit("frames do not match the recorded hash of leg 1")
    if not all(same.values()):
        sys.exit(f"legs differ: {same}")

    out.mkdir(parents=True, exist_ok=True)
    certs = out / "certs"
    certs.mkdir(exist_ok=True)
    ledger = out / f"{case}.ledger"
    ledger.unlink(missing_ok=True)
    os.environ["OSG_PROOF_LEDGER"] = str(ledger.resolve())
    os.environ.pop("OSG_LEAN_ROOTS", None)
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    face = nose + NOSE_GAP
    radius = q(nose - rows[0][1][2])          # nose length ahead of the centre of mass
    import pl_physics as PH

    with tempfile.TemporaryDirectory() as tmp, Client(Path(tmp) / "reg.sqlite", allow_publish=True) as c:
        head = "ROOT"

        def call(tool, args):
            res = c.call(tool, args)
            if not res["ok"]:
                sys.exit(f"{tool}: {res}")
            return res

        def append(kind, body):
            nonlocal head
            res = call("osg_proof_ledger", {"action": "append", "kind": kind, "body": body,
                                            "publish": True, "expected_head": head})
            head = res["appended"]["head"]
            return res["appended"]["id"]

        def check(cert):
            res = call("osg_cert_check", {"certificate": cert})["check"]
            (certs / (res["input_sha256"] + ".json")).write_text(dumps(cert))
            body = {"cert_kind": res["cert_kind"], "input_sha256": res["input_sha256"],
                    "checker_version": res["checker_version"], "recorded_at": now,
                    "outcome": {k: v for k, v in res.items()
                                if k not in ("cert_kind", "input_sha256", "checker_version")}}
            return res, append("cert_check", body)

        def segment(entity, a, b, pa, va, pb, vb, mass, prev):
            content = {"entity": entity, "t0": q(a), "t1": q(b), "p0": [q(x) for x in pa],
                       "v0": [q(x) for x in va], "p1": [q(x) for x in pb], "v1": [q(x) for x in vb],
                       "m0": q(mass), "m1": q(mass)}
            norm, _ = PH.normalize_segment(content)
            return norm, append("trajectory_segment", {"content": norm, "content_sha256": PH.segment_digest(norm),
                                                       "prev": prev, "recorded_at": now})

        prev_dg = prev_face = None
        steps, windows = [], []
        for (ta, pa, va), (tb, pb, vb) in zip(rows, rows[1:]):
            sa = [pa[0] + SHIFT_X, pa[1], pa[2]]
            sb = [pb[0] + SHIFT_X, pb[1], pb[2]]
            dg, prev_dg = segment("DG", ta, tb, sa, va, sb, vb, MASS, prev_dg)
            wall, prev_face = segment("asteroid-face", ta, tb, [sa[0], sa[1], face], [va[0], va[1], 0.0],
                                      [sb[0], sb[1], face], [vb[0], vb[1], 0.0], 1.0, prev_face)
            r = {"r0": q(math.dist(sa, (0, 0, 0))), "r1": q(math.dist(sb, (0, 0, 0)))}
            step, cid = check({"kind": "plausibility_step", "constants": CONSTANTS, "segment": dg, "radius": r})
            if step["ok"]:
                append("physics_fact", {"fact": "plausibility_step", "segments": [prev_dg], "cert_check": cid,
                                        "constants_sha256": step["constants_sha256"], "recorded_at": now})
            sep, cid = check({"kind": "segment_separation", "segments": [dg, wall], "radius": radius, "depth": 3})
            if sep["ok"]:
                append("physics_fact", {"fact": "segment_separation", "segments": [prev_dg, prev_face],
                                        "cert_check": cid, "radius": sep["radius"], "recorded_at": now})
            steps.append({"t0": ta, "t1": tb, "free_flight": step["ok"], "failed": step["failed"],
                          "clear_of_face": sep["ok"]})
            windows.append((q(ta), q(tb), [prev_dg, prev_face]))

        hit = next((i for i, s in enumerate(steps) if not (s["free_flight"] and s["clear_of_face"])), None)
        receipt = (f"case={case} legs_identical=yes frames_sha256={r1['frames_sha256']} "
                   f"history_sha256={r1['time_history_sha256']} cpu1={r1['cpu']} cpu2={r2['cpu']} "
                   f"image={r1['image'].split('@')[1]}")
        if hit is not None:
            t0, t1, segs = windows[hit]
            bubble = {"entities": ["DG", "asteroid-face"], "radius": radius, "t0": t0, "t1": t1,
                      "segments": segs, "recorded_at": now}
            opened = append("interaction_bubble", {**bubble, "outcome": "open"})
            append("interaction_bubble", {**bubble, "outcome": "collided", "closes": opened,
                                          "resolution": receipt})
        verify = call("osg_proof_ledger", {"action": "verify"})

    bad = [s for s in steps if not s["free_flight"]]
    report = {
        "case": case,
        "legs": same,
        "segments_per_entity": len(steps),
        "free_flight_certified": len(steps) - len(bad),
        "free_flight_rejected": len(bad),
        "first_rejected_window_s": [bad[0]["t0"], bad[0]["t1"]] if bad else None,
        "rejection_reasons": sorted({f for s in bad for f in s["failed"]}),
        "clear_of_face_certified": sum(s["clear_of_face"] for s in steps),
        "first_not_clear_window_s": next(([s["t0"], s["t1"]] for s in steps if not s["clear_of_face"]), None),
        "nose_ahead_of_com_m": float(Fraction(radius)),
        "speed_start_m_s": math.dist(rows[0][2], (0, 0, 0)),
        "com_velocity_end_m_s": rows[-1][2],
        "kinetic_from_frames_end_J": kinetic,
        "kinetic_solver_end_J": r1["energy"]["final_kinetic_J"],
        "ledger_head": head,
        "verify": verify,
        "constants": CONSTANTS,
    }
    (out / f"{case}.report.json").write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k not in ("verify", "constants")}, indent=1))
    print(json.dumps(verify)[:600])


main()
