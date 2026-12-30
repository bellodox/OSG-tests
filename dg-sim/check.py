"""Check one simulator run against the solver record. usage: check.py <case> <replay .bin> <run dir> <OSGSim dir>"""
import json
import re
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np

case, bin_path, out, osgsim = sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]).resolve()
b = open(bin_path, "rb").read()
_, _, nf, ng, nose, gap, speed, dt = struct.unpack_from("<4sIIIdddd", b, 0)
n = sum(struct.unpack_from(f"<{ng}I", b, 48))
offset = 48 + 4 * ng + 20 * n
frames = [struct.unpack_from("<7d", b, offset + i * (56 + 12 * n)) for i in range(nf)]
com = np.array([f[1:4] for f in frames])
vcm = np.array([f[4:7] for f in frames])
events = (out / "sim.events.txt").read_text()
rows = np.genfromtxt(out / "sim.csv", delimiter=",", names=True)
r = {"case": case, "frames": nf}


def found(pattern):
    m = re.search(pattern, events)
    return m.groups() if m else None


r["mesh_template_match"] = bool(found(r"mesh template matches replay: (1)"))
hand = found(r"handover simt \S+ position_error_m (\S+) (\S+) (\S+)")
r["approach_error_m"] = round(float(np.linalg.norm([float(x) for x in hand])), 6) if hand else None
crash = rows[rows["phase"] == 1]
k = crash["frame"].astype(int)
rel = np.stack([crash["rx"], crash["ry"], crash["rz"]], 1)
r["frames_replayed"] = int(len(set(k)))
r["replay_max_dev_m"] = round(float(np.abs(rel - com[k]).max()), 6) if len(k) else None
r["max_nose_past_face_m"] = round(float((com[k, 2] + crash["mesh_maxz"] - nose - gap).max()), 4) if len(k) else None
back = found(r"readback frame \d+ max_diff_m (\S+) mesh_length_m (\S+)")
r["mesh_readback_max_diff_m"], r["mesh_length_end_m"] = (float(back[0]), float(back[1])) if back else (None, None)
thr = found(r"disabled thrusters (\d+) docks_left (\d+)")
r["thrusters_disabled"], r["docks_left"] = (int(thr[0]), int(thr[1])) if thr else (None, None)
force = np.sqrt(rows["tx"] ** 2 + rows["ty"] ** 2 + rows["tz"] ** 2)
for phase, name in ((3, "disabled_jets_thrust_N"), (4, "healthy_jet_thrust_N")):
    sel = force[rows["phase"] == phase]
    r[name] = round(float(sel.max()), 3) if len(sel) else None

flight = out / "flight" / "GL-01.pos"
r["flight_recorder_rows"] = 0
if flight.exists():
    js = ("import {readFileSync} from 'node:fs';const {parsePosition}=await import(process.argv[1]);"
          "console.log(parsePosition(readFileSync(process.argv[2],'utf8')).samples.length)")
    p = subprocess.run(["node", "--input-type=module", "-e", js,
                        (osgsim / "packages/recorder/index.mjs").as_uri(), str(flight)],
                       capture_output=True, text=True)
    r["flight_recorder_rows"] = int(p.stdout) if p.returncode == 0 else 0
    r["flight_parser_error"] = p.stderr.strip()[-300:] or None

# second witness: DG to AST distance from the OSGSim stream against the plugin's own log
pos = {}
stream = out / "witness" / "samples.ndjson"
for line in stream.read_text().splitlines() if stream.exists() else []:
    s = json.loads(line)
    if s.get("type") == "PHYSICS_SAMPLE":
        pos.setdefault(round(s["simTime"], 4), {})[s["entityId"][-5:]] = np.array(s["position"])
mine = {round(float(x["simt"]), 4): np.linalg.norm([x["rx"], x["ry"], x["rz"] - nose - gap - 4.0]) for x in rows}
diffs = []
for t, p in pos.items():
    dg = next((v for key, v in p.items() if key.endswith("GL-01")), None)
    ast = next((v for key, v in p.items() if key.endswith("ST-01")), None)
    if dg is not None and ast is not None and t in mine:
        diffs.append(abs(np.linalg.norm(dg - ast) - mine[t]))
r["witness_steps"] = len(diffs)
r["witness_max_diff_m"] = round(float(max(diffs)), 6) if diffs else None
status = out / "witness" / "status.json"
r["witness_errors"] = json.loads(status.read_text()).get("errors") if status.exists() else ["no status"]

log = (out / "SpaceXpanse.log").read_text(errors="replace")
r["vessel_modules_loaded"] = "Could not load vessel module" not in log
ok = {
    "modules": r["vessel_modules_loaded"],
    "mesh": r["mesh_template_match"] and r["mesh_readback_max_diff_m"] is not None and r["mesh_readback_max_diff_m"] < 1e-4,
    "approach": r["approach_error_m"] is not None and r["approach_error_m"] <= speed * 0.002 + 0.002,
    "replay": r["frames_replayed"] == nf and r["replay_max_dev_m"] < 0.002,
    "thrusters": r["thrusters_disabled"] is not None and (r["healthy_jet_thrust_N"] or 0) > 0
                 and (not r["thrusters_disabled"] or r["disabled_jets_thrust_N"] == 0),
    "recorder": r["flight_recorder_rows"] > 1,
    "witness": r["witness_steps"] > nf and r["witness_max_diff_m"] < 0.01,
}
r["checks"] = ok
(out / "check.json").write_text(json.dumps(r, indent=1) + "\n")
print(json.dumps(r, indent=1))
sys.exit(0 if all(ok.values()) else 1)
