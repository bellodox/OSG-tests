"""Certify what Metaverse Simulator did (last 100 ms of approach + replayed crash) in an OSG Compute proof ledger.

usage: record_sim.py <runtime dir> <case> <sim result dir> <solver ledger> <out dir>
Built from dg-asteroid/osg/record.py (same checks and constants). Rows come from sim.csv, one per 1 ms.
The OSG Compute runtime is not part of this repository.
"""
import csv
import datetime
import hashlib
import json
import math
import os
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

runtime, case, sim = sys.argv[1], sys.argv[2], Path(sys.argv[3])
solver, out = Path(sys.argv[4]), Path(sys.argv[5])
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



def main():
    first = next(json.loads(l) for l in solver.open() if '"trajectory_segment"' in l)["body"]["content"]
    com0 = [float(Fraction(x)) for x in first["p0"]]
    com0[0] -= SHIFT_X
    srep = json.loads(solver.with_name(f"{case}.report.json").read_text())
    nose = com0[2] + srep["nose_ahead_of_com_m"]
    check = json.loads((sim / "check.json").read_text())
    frames = check["frames"]
    rows = []
    for r in csv.DictReader((sim / "sim.csv").open()):
        t = round(float(r["simt"]) - 0.001, 3)          # physics time: 0 = approach start, 1 = first touch frame
        if int(r["phase"]) > 1 or t < 0.9 - 1e-9 or t > 1 + (frames - 1) * 0.001 + 1e-9:
            continue
        rows.append((t, [com0[k] + float(r[n]) for k, n in enumerate(("rx", "ry", "rz"))],
                     [float(r[n]) for n in ("vx", "vy", "vz")]))
    out.mkdir(parents=True, exist_ok=True)
    certs = out / "certs"
    certs.mkdir(exist_ok=True)
    ledger = out / f"{case}.ledger"
    ledger.unlink(missing_ok=True)
    os.environ["OSG_PROOF_LEDGER"] = str(ledger.resolve())
    os.environ.pop("OSG_LEAN_ROOTS", None)
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    face = nose + NOSE_GAP
    radius = q(nose - com0[2])                # nose length ahead of the centre of mass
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
        receipt = (f"case={case} source=metaverse-v0.1.6a sim_csv_sha256="
                   f"{hashlib.sha256((sim / 'sim.csv').read_bytes()).hexdigest()} solver_ledger_head={srep['ledger_head']}")
        if hit is not None:
            t0, t1, segs = windows[hit]
            bubble = {"entities": ["DG", "asteroid-face"], "radius": radius, "t0": t0, "t1": t1,
                      "segments": segs, "recorded_at": now}
            opened = append("interaction_bubble", {**bubble, "outcome": "open"})
            append("interaction_bubble", {**bubble, "outcome": "collided", "closes": opened,
                                          "resolution": receipt})
        verify = call("osg_proof_ledger", {"action": "verify"})

    rejected = [i for i, s in enumerate(steps) if not s["free_flight"]]
    crash = [i - 100 for i in rejected if i >= 100]
    want = []
    k = 0
    for line in solver.open():
        e = json.loads(line)
        if e["kind"] == "cert_check" and e["body"]["cert_kind"] == "plausibility_step":
            if not e["body"]["outcome"]["ok"]:
                want.append(k)
            k += 1
    report = {
        "case": case,
        "windows": len(steps),
        "approach_windows": 100,
        "approach_certified_free_flight": sum(s["free_flight"] for s in steps[:100]),
        "approach_certified_clear_of_face": sum(s["clear_of_face"] for s in steps[:100]),
        "crash_windows": len(steps) - 100,
        "crash_rejected": len(crash),
        "crash_rejected_same_windows_as_solver": crash == want,
        "solver_rejected": len(want),
        "nose_reaches_face_window": next((i - 100 for i, s in enumerate(steps) if not s["clear_of_face"]), None),
        "ledger_head": head,
        "verify": verify,
    }
    (out / f"{case}.report.json").write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "verify"}), verify["ok"])


main()
