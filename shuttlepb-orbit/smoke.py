#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Scripted check of the plugin, without agents: lift off, pitch over, cut engines, restart."""
import json, sys, time
from pathlib import Path

io = Path(sys.argv[1])
# pitch0 pitch1 ramp_s heading main hover max_s until_alt until_ap until_pe max_dynp min_vs
# mode bank rcs_forward rcs_up rcs_right until_apt
LIFT = "0 0 1 90 0 1 60 300 0 0 0 -100000 0 0 0 0 0 0"
CLIMB = "45 45 1 90 1 0 10 0 0 0 0 -100000 0 0 0 0 0 0"
COAST = "45 45 1 90 0 0 20 0 0 0 0 -100000 0 0 0 0 0 0"
LEVEL = "0 0 1 90 0 0 10 0 0 0 0 -100000 2 0 0 0 0 0"      # autopilot button
LIVE = "0 0 1 90 0 0 1 0 0 0 0 -100000 2 0 0 0 0 0 1"    # fly for real: the simulator does not wait
UP = "80 80 1 90 1 0 120 105000 0 0 0 -100000 0 0 0 0 0 0"
FAST = "0 0 1 90 0 0 20 0 0 0 0 -100000 2 0 0 0 0 0 1 10"   # live with 10 times time acceleration, engines off
PLAN = [LIFT, CLIMB, CLIMB, LEVEL, LIVE, LIVE, LIVE, LIVE, LIVE, UP] + [FAST] * 4 + [COAST] * 60
seen, i, log, marks, end = 0, 0, [], [], time.time() + 600
while time.time() < end:
    try:
        o = json.loads((io / "obs.json").read_text())
    except (OSError, ValueError):
        time.sleep(0.2)
        continue
    if o["seq"] == seen:
        time.sleep(0.1)
        continue
    seen = o["seq"]
    log.append(o)
    print(json.dumps(o), flush=True)
    if o["attempt"] > 1:
        break
    p = PLAN[min(i, len(PLAN) - 1)]
    i += 1
    if p == LIVE:
        time.sleep(1.5)       # think slowly: in live flight the ship must keep flying meanwhile
    marks.append((time.time(), o["t"], p))
    (io / "cmd.txt").write_text(f"{seen} {p}")

assert log, "the plugin published nothing"
first, last = log[0], log[-1]
live = [m for m in marks if m[2] == LIVE]
flown = live[-1][1] - live[1][1] if len(live) > 2 else 0.0          # simulated seconds
clock = live[-1][0] - live[1][0] if len(live) > 2 else 1.0          # real seconds
print(f"live: {flown:.1f} simulated s in {clock:.1f} real s")
print(f"hover take-off: {log[1]['t'] - log[0]['t']:.1f} simulated s in {marks[1][0] - marks[0][0]:.1f} real s")
fast = [m for m in marks if m[2] == FAST]
rate = (fast[-1][1] - fast[1][1]) / max(1e-3, fast[-1][0] - fast[1][0]) if len(fast) > 2 else 0.0
print(f"time acceleration: {rate:.1f} simulated s per real s; Moon {first.get('tgt_dist_km', 0):.0f} km away")
assert all(len(p.split()) in (18, 19, 20) for p in PLAN) and len(LIVE.split()) == 19 and len(FAST.split()) == 20
checks = {
    "time acceleration of 10 on a live coast": 6 < rate < 12.5,
    "has the Moon instruments": 350000 < first.get("tgt_dist_km", 0) < 415000,
    "starts landed with full fuel": first["landed"] == 1 and abs(first["fuel_kg"] - 750) < 1,
    "climbs": max(o["alt_m"] for o in log) > first["alt_m"] + 100,
    "ends a policy on its condition": any(o["event"] == "altitude_reached" for o in log),
    "holds 45 deg pitch": any(abs(o["pitch"] - 45) < 10 and o["main"] > 0.9 for o in log),
    "flies east with the main engine": any(o["veast"] > 20 and o["main"] > 0.9 for o in log),
    "autopilot button works": any(o["navmode"] == 2 for o in log),
    "live flight keeps flying while the crew thinks": flown > 0.85 * clock,
    "live flight is not faster than the clock": 0 < flown < 1.1 * clock,
    "has the orbit instruments": all(k in first for k in ("inc_deg", "apt_s", "ecc", "lon", "mach")),
    "restarts": last["attempt"] == 2 and last["restart"] != "",
    "back on the pad with full fuel": last["landed"] == 1 and abs(last["fuel_kg"] - 750) < 1,
}
for name, ok in checks.items():
    print("PASS" if ok else "FAIL", name)
sys.exit(0 if all(checks.values()) else 1)
