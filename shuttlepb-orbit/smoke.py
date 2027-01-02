#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Scripted check of the plugin, without agents: lift off, pitch over, cut engines, restart."""
import json, math, sys, time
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

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent / "crew"))
import moon


from harness import Compute   # the real OSG Compute, as the crew uses it

exact = Compute(Path(__file__).parent / "runtime" / "compute", Path(sys.argv[1]) / "compute.sqlite").call


# The forecast's Moon against the simulator's Moon: carried from the first observation to the last before the restart.
before = [o for o in log if o["attempt"] == 1]
span = before[-1]["t"] - before[0]["t"]
probe = moon.state_of(before[0])
probe[0:6] = [4.0e7, 0, 0, 0, 3157.0, 0]      # the ship stands on the pad: a far orbit stands in for it
end, _best = moon.coast(exact, probe, span)
miss = math.dist(end[6:9], before[-1]["tgt_r"]) / 1000.0
print(f"Moon forecast over {span:.0f} simulated s: {miss:.2f} km from the simulator's Moon")

# A departure as the crew flies it (parking orbit, burn), then three days at 1000 times: simulator against forecast.
import depart


def observe():
    global seen
    stop = time.time() + 60
    while time.time() < stop:
        try:
            o = json.loads((io / "obs.json").read_text())
            if o["seq"] != seen:
                seen = o["seq"]
                return o
        except (OSError, ValueError):
            pass
        time.sleep(0.01)
    raise SystemExit("FAIL the plugin stopped answering")


def fly(seconds, **k):
    (io / "cmd.txt").write_text(depart.command(seen, seconds, live=0, **k))
    return observe()


o = dict(last, seq=seen)
attempt = o["attempt"]
(io / "restore.txt").write_text(depart.restore_line(o, 130))
for _ in range(20):
    o = fly(0.2)
    if o["attempt"] != attempt:
        break
parked = o
print(json.dumps(parked))
# Which way the "normal" autopilot pushes, against the forecast's r x v: the crew's forecasts rely on it.
o = fly(90, mode=5)
r, v0 = o["r"], o["v"]
o = fly(2, main=1, mode=5)
across = [r[1] * v0[2] - r[2] * v0[1], r[2] * v0[0] - r[0] * v0[2], r[0] * v0[1] - r[1] * v0[0]]
gained = [o["v"][i] - v0[i] for i in range(3)]
normal_sign = sum(a * b for a, b in zip(across, gained)) / (math.hypot(*across) * math.hypot(*gained))
print(f"normal autopilot burn against r x v: cosine {normal_sign:+.3f}")
o = fly(600, warp=10)
o = fly(moon.burn(exact, moon.state_of(o), 3100, o["fuel_kg"])[1]["seconds"], main=1)
burnt = o
print(json.dumps(burnt))
o = fly(1.5, mode=0)                                  # leave the ship turning, then accelerate time at once
spun = o["rate"]
print(f"turning at {spun} rad/s when the long coast is asked for")
goal_t, worst = burnt["t"] + 3 * 86400, burnt["tgt_alt_km"]
while o["t"] < goal_t - 1 and o["attempt"] == burnt["attempt"]:
    o = fly(min(3600, goal_t - o["t"]), mode=0, warp=1000)
print(json.dumps(o))
end, best = moon.coast(exact, moon.state_of(burnt), o["t"] - burnt["t"])
drift = math.dist(end[0:3], o["r"]) / 1000.0
print(f"long coast: {(o['t'] - burnt['t']) / 3600:.1f} h; ship {drift:.0f} km from the forecast, "
      f"Moon {math.dist(end[6:9], o['tgt_r']) / 1000.0:.1f} km")
o = fly(90, mode=8)                                   # turn against the motion relative to the Moon
before = o["tgt_speed"]
o = fly(10, main=1, mode=8)
print(f"mode 8 burn: speed relative to the Moon {before:.0f} -> {o['tgt_speed']:.0f} m/s, time to closest {o.get('tgt_pet_s')} s")


def waited(live):
    """Simulated seconds that pass while nobody answers for 5 real seconds."""
    (io / "cmd.txt").write_text(depart.command(seen, 0.2, mode=0, live=live))
    first = observe()
    time.sleep(5)
    return fly(0.2, mode=0)["t"] - first["t"]


running, held = waited(2), waited(0)
print(f"5 real s unanswered: {running:.1f} simulated s after a timed command, {held:.1f} s after a held one")
long_checks = {
    "the simulator runs on while System 1 thinks": 4 < running < 8,
    "the simulator is held while System 2 thinks": held < 1,
    "normal burn points the way the forecast assumes": normal_sign > 0.9,
    "a turning ship survives time acceleration": spun > 0.005 and math.isfinite(o["rate"]) and math.isfinite(o["fuel_kg"]),
    "burning against the Moon-relative motion slows the ship": before - o["tgt_speed"] > 200 and "tgt_pet_s" in o,
    "parking orbit restored": abs(parked["pe_km"] - 250) < 30 and abs(parked["ap_km"] - 250) < 30
        and abs(parked["fuel_kg"] - 500) < 1,
    "departure burn raises the orbit towards the Moon": burnt["ap_km"] > 100000 or burnt["ecc"] > 0.9,
    "three-day coast matches the forecast within 3000 km": drift < 3000 and o["attempt"] == burnt["attempt"],
}
for name, ok in long_checks.items():
    print("PASS" if ok else "FAIL", name)
assert all(len(p.split()) in (18, 19, 20) for p in PLAN) and len(LIVE.split()) == 19 and len(FAST.split()) == 20
checks = {
    "time acceleration of 10 on a live coast": 6 < rate < 12.5,
    "Moon forecast matches the simulator": miss < max(5.0, 0.002 * span),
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
checks.update(long_checks)
for name, ok in checks.items():
    if name not in long_checks:
        print("PASS" if ok else "FAIL", name)
sys.exit(0 if all(checks.values()) else 1)
