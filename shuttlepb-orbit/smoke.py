#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Scripted check of the plugin, without agents: lift off, pitch over, cut engines, restart."""
import json, sys, time
from pathlib import Path

io = Path(sys.argv[1])
# pitch, heading, main, hover, hold_s
PLAN = [(0, 90, 0, 1, 10), (0, 90, 0, 1, 10), (45, 90, 1, 0, 10), (45, 90, 1, 0, 10)] + [(45, 90, 0, 0, 20)] * 30
seen, i, log, end = 0, 0, [], time.time() + 600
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
    (io / "cmd.txt").write_text(f"{seen} {p[0]} {p[1]} {p[2]} {p[3]} {p[4]} 250 205")

assert log, "the plugin published nothing"
first, last = log[0], log[-1]
checks = {
    "starts landed with full fuel": first["landed"] == 1 and abs(first["fuel_kg"] - 750) < 1,
    "climbs": max(o["alt_m"] for o in log) > first["alt_m"] + 100,
    "holds 45 deg pitch": any(abs(o["pitch"] - 45) < 10 and o["main"] > 0.9 for o in log),
    "restarts": last["attempt"] == 2 and last["restart"] != "",
    "back on the pad with full fuel": last["landed"] == 1 and abs(last["fuel_kg"] - 750) < 1,
}
for name, ok in checks.items():
    print("PASS" if ok else "FAIL", name)
sys.exit(0 if all(checks.values()) else 1)
