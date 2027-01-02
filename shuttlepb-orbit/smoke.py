#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Scripted check of the plugin, without agents: the controls through the crew's own command lines, a restart, a
restore, burns and a three-day coast against the OSG Compute forecast. It flies nothing for the crew."""
import json, math, sys, time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent / "crew"))
import far, moon
from harness import Compute, Simulator     # the crew's own link to the plugin and the real OSG Compute

io = Path(sys.argv[1])
sim = Simulator(io)
exact = Compute(Path(__file__).parent / "runtime" / "compute", io / "compute.sqlite").call
log = []


def look():
    log.append(sim.read())
    return log[-1]


def after(seconds):
    """The first instruments read after this much real time."""
    end = time.time() + seconds
    while True:
        o = look()
        if time.time() >= end:
            return o


def send(o, text):
    sim.send(f"{o['attempt']} {text}\n")


def press(o, text, seconds=1.0):
    send(o, text)
    return after(seconds)


def until(o, done, limit=120):
    end = time.time() + limit
    while not done(o) and time.time() < end:
        o = look()
    return o


def speed_of_time(o, seconds):
    """Simulated seconds per real second."""
    began = time.time()
    later = after(seconds)
    return later, (later["t"] - o["t"]) / (time.time() - began)


first = look()
print(json.dumps(first), flush=True)
o = press(first, "nonsense=1", 1)
o = press(o, "warp=10", 2)                              # on the pad: time acceleration
o, rate = speed_of_time(o, 4)
o = press(o, "warp=1", 2)
o = press(o, "hover=1", 3)                              # take off, then send nothing for a while
o, live = speed_of_time(o, 6)
o = press(o, "level=1", 2)
level_in = o["autopilot"] >> 1 & 1
o = press(o, "level=0", 1)
level_out = not o["autopilot"] >> 1 & 1
nose = o["pitch"]
o = press(o, "pitch=0.3", 2)
turned = o["pitch"] - nose
o = press(o, "pitch=0 main=0.5", 2)
pushed = o["main"] > 0.4
o = press(o, "main=0 hover=0", 1)                       # falls; the plugin puts the ship back
o = until(o, lambda x: x["attempt"] > 1)
o = after(3)
back = o
print(json.dumps(back), flush=True)

# The forecast's Moon against the simulator's Moon, over the first attempt.
before = [x for x in log if x["attempt"] == 1]
span = before[-1]["t"] - before[0]["t"]
probe = moon.state_of(before[0])
probe[0:6] = [4.0e7, 0, 0, 0, 3157.0, 0]      # the ship stands on the pad: a far orbit stands in for it
end = moon.state_from(moon.forecast(exact, probe, wait_s=span)["after"])
miss = math.dist(end[6:9], before[-1]["tgt_r"]) / 1000.0
print(f"Moon forecast over {span:.0f} simulated s: {miss:.2f} km from the simulator's Moon")

# Restored into the orbit part 2 starts from.
old = back["attempt"]
sim.send(f"{old} 2 " + " ".join(map(str, far.start_numbers(exact, back))) + "\n", "restore.txt")
parked = until(back, lambda x: x["attempt"] != old)
print(json.dumps(parked), flush=True)

# Which way the "normal" autopilot pushes, against the forecast's r x v: the crew's forecasts rely on it.
o = press(parked, "normal=1 warp=10", 10)
o = press(o, "warp=1", 3)
r, v0 = o["r"], o["v"]
o = press(o, "main=1", 2)
o = press(o, "main=0 normal=0", 1)
across = [r[1] * v0[2] - r[2] * v0[1], r[2] * v0[0] - r[0] * v0[2], r[0] * v0[1] - r[1] * v0[0]]
gained = [o["v"][i] - v0[i] for i in range(3)]
fall = sum(gained[i] * r[i] for i in range(3)) / sum(x * x for x in r)     # gravity, taken out
gained = [gained[i] - fall * r[i] for i in range(3)]
normal_sign = sum(a * b for a, b in zip(across, gained)) / max(1e-9, math.hypot(*across) * math.hypot(*gained))
print(f"normal autopilot burn against r x v: cosine {normal_sign:+.3f}")

# The departure burn, cut off by the forecast's time.
o = press(o, "prograde=1 warp=10", 10)
o = press(o, "warp=1", 3)
burn_s = moon.forecast(exact, moon.state_of(o), burn=moon.push(3100, o["fuel_kg"], "prograde"))["burn_s"]
start, attempt = o["t"], o["attempt"]
send(o, "main=1")
o = until(o, lambda x: x["t"] >= start + burn_s or x["attempt"] != attempt, 600)
burnt = press(o, "main=0 prograde=0", 2)
print(json.dumps(burnt), flush=True)

# Left turning, the ship is held to 10 times; stopped, it coasts three days at 1000 times.
o = press(burnt, "yaw=1", 1)
o = press(o, "yaw=0", 1)
spun = o["rate"]
o = press(o, "warp=1000", 4)
held = o["warp"]
print(f"turning at {spun} rad/s: time acceleration {held:.0f}")
o = press(o, "killrot=1 warp=10", 8)
send(o, "warp=1000")
o = until(o, lambda x: x["t"] >= burnt["t"] + 3 * 86400 or x["attempt"] != burnt["attempt"], 900)
o = press(o, "warp=1", 2)
print(json.dumps(o), flush=True)
end = moon.state_from(moon.forecast(exact, moon.state_of(burnt), wait_s=o["t"] - burnt["t"])["after"])
drift = math.dist(end[0:3], o["r"]) / 1000.0
print(f"long coast: {(o['t'] - burnt['t']) / 3600:.1f} h; ship {drift:.0f} km from the forecast, "
      f"Moon {math.dist(end[6:9], o['tgt_r']) / 1000.0:.1f} km")

taken = [json.loads(x) for x in (io / "samples.jsonl").read_text().splitlines()]
print(f"time acceleration: {rate:.1f}; live: {live:.2f} simulated s per real s")
checks = {
    "every command sent the crew's way is taken": all(s["ignored"] in ("", "nonsense=1") for s in taken),
    "an unknown command is reported": any(s["ignored"] == "nonsense=1" for s in taken),
    "has the cockpit screens, bodies and save point": all(k in first for k in ("screens", "bodies", "save")),
    "has the orbit instruments": all(k in first for k in ("inc_deg", "apt_s", "ecc", "lon", "mach")),
    "has the Moon instruments": 350000 < first.get("tgt_dist_km", 0) < 415000,
    "starts landed with full fuel": first["landed"] == 1 and abs(first["fuel_kg"] - 750) < 1,
    "time acceleration of 10 on the pad": 6 < rate < 12.5,
    "climbs on the hover engine": max(x["alt_m"] for x in before) > first["alt_m"] + 50,
    "keeps flying while the crew thinks": live > 0.85,
    "is not faster than the clock": live < 1.1,
    "autopilot button goes in and out": bool(level_in) and level_out,
    "the stick turns the nose": turned > 1,
    "the main engine lever works": pushed,
    "restarts": back["attempt"] == 2 and back["restart"] != "",
    "back on the pad with full fuel": back["landed"] == 1 and abs(back["fuel_kg"] - 750) < 1,
    "Moon forecast matches the simulator": miss < max(5.0, 0.002 * span),
    "parking orbit restored": abs(parked["pe_km"] - 250) < 30 and abs(parked["ap_km"] - 250) < 30
        and abs(parked["fuel_kg"] - 500) < 1,
    "normal burn points the way the forecast assumes": normal_sign > 0.9,
    "departure burn raises the orbit towards the Moon": burnt["ap_km"] > 100000 or burnt["ecc"] > 0.9,
    "a turning ship is held to 10 times time acceleration": spun > 0.005 and held <= 10,
    "three-day coast matches the forecast within 3000 km": drift < 3000 and o["attempt"] == burnt["attempt"],
}
for name, ok in checks.items():
    print("PASS" if ok else "FAIL", name)
sys.exit(0 if all(checks.values()) else 1)
