#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew works out the departure for the Moon by trying. Each attempt starts in the same parking orbit, waits until
the Moon is `lead` degrees ahead, burns along the path by `dv` m/s, and is scored by how close the ship then passes the
Moon (forecast with OSG Compute, then flown for the good ones). Every attempt is stored in OSG Multi; System 1 (a reflex
on what just worked, else Laya) chooses the next change from the best attempt stored."""
import argparse, json, math, random, time
from pathlib import Path

import moon

# Set by code, not learned: the parking orbit, the first guess, the step sizes and the list of changes.
PARK_M, PARK_FUEL = 250e3, 500.0
FIRST = (90.0, 3000.0)                  # lead in degrees, burn in m/s
STEP = (16.0, 80.0)
CHANGES = {"earlier": (1, 0), "later": (-1, 0), "harder": (0, 1), "softer": (0, -1), "earlier harder": (1, 1),
           "earlier softer": (1, -1), "later harder": (-1, 1), "later softer": (-1, -1)}
PASS_KM = (50.0, 1000.0)                # the goal's orbit heights, to brake into later
AIM_KM = 300.0
EMPTY, VEX, MAIN = 500.0, 5e4, 3e4


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def unit(a):
    n = math.sqrt(dot(a, a))
    return [x / n for x in a]


def lead(obs):
    """Degrees the Moon is ahead of the ship, measured along the ship's motion."""
    r, v, m = obs["r"], obs["v"], obs["tgt_r"]
    n = unit(cross(r, v))
    inplane = [m[i] - dot(m, n) * n[i] for i in range(3)]
    return math.degrees(math.atan2(dot(cross(r, inplane), n), dot(r, inplane))) % 360


def parking(obs, ahead):
    """A circular orbit in the Moon's own orbital plane, with the Moon `ahead` degrees ahead: position and speed."""
    m = obs["tgt_r"]
    n, x = unit(cross(m, obs["tgt_v"])), unit(m)
    y = cross(n, x)
    a = math.radians(-ahead)
    out = [math.cos(a) * x[i] + math.sin(a) * y[i] for i in range(3)]
    radius = 6371010.0 + PARK_M
    speed = math.sqrt(moon.GM_EARTH / radius)
    forward = cross(n, out)
    return [radius * c for c in out], [speed * c for c in forward]


def restore_line(obs, ahead):
    r, v = parking(obs, ahead)
    return " ".join(str(x) for x in (obs["seq"], 2, 0.0, *r, *v, PARK_FUEL))


def command(seq, seconds, main=0, mode=3, warp=1):
    # seq, pitch x2, ramp, heading, main, hover, max s, until alt/ap/pe, max pressure, min climb, autopilot, bank,
    # RCS x3, until apoapsis time, live, time acceleration
    return f"{seq} 0 0 1 90 {main} 0 {max(0.2, seconds):.3f} 0 0 0 0 -100000 {mode} 0 0 0 0 0 0 {warp}"


def burn_seconds(dv, fuel):
    return (EMPTY + fuel) * (1 - math.exp(-dv / VEX)) * VEX / MAIN


def score(height_km):
    return abs(height_km - AIM_KM)


def find(tries, lead_, dv):
    return next((t for t in tries if abs(t["lead"] - lead_) < 1e-3 and abs(t["dv"] - dv) < 1e-3), None)


def choose(tries, laya=None, rng=random):
    """The next attempt from all stored ones: (lead, dv, who chose, change, step)."""
    if not tries:
        return (*FIRST, "first guess", "", STEP)
    best = min(tries, key=lambda t: score(t["miss_km"]))
    step = STEP
    while True:
        spots = {name: (best["lead"] + a * step[0], best["dv"] + b * step[1]) for name, (a, b) in CHANGES.items()}
        open_ = {name: s for name, s in spots.items() if not find(tries, *s)}
        if open_:
            break
        step = (step[0] / 2, step[1] / 2)
    if best is tries[-1] and best["change"] in open_:                  # reflex: that change just paid off
        return (*open_[best["change"]], "reflex", best["change"], step)
    names = list(open_)
    if laya and len(names) > 1:
        shown = {}
        for name in names[:6]:
            past = [t for t in tries if t["change"] == name]
            gain = sum(t["gained"] for t in past)
            shown[name] = f"{name}: tried {len(past)} times, improved {gain}"
        state = (f"Departure for the Moon. Best so far passes {best['miss_km']:.0f} km from its surface; wanted "
                 f"{AIM_KM:.0f} km. Last attempt passed at {tries[-1]['miss_km']:.0f} km.")
        q = {"a": {"type": "choice", "instructions": "Which change to the best departure should be tried next?",
                   "criteria": shown}}
        p = laya.predict(state, q)["answers"]["a"]["probabilities"]
        name = max(shown, key=lambda k: p.get(k, 0))
        return (*open_[name], "laya", name, step)
    name = rng.choice(names)
    return (*open_[name], "chance", name, step)


def main():
    from crew import Crew

    class Departure(Crew):
        def llm(self, *_a, **_k):          # Granite takes no part in the departure: no model server is called
            return None
    ap = argparse.ArgumentParser()
    for name in ("io", "out", "data", "multi", "compute", "run"):
        ap.add_argument("--" + name, required=True)
    ap.add_argument("--minutes", type=float, default=10)
    a = ap.parse_args()
    crew = Departure(a)
    obs_path = crew.io / "obs.json"

    def send(text, name="cmd.txt"):
        tmp = crew.io / (name + ".tmp")
        tmp.write_text(text)
        end = time.time() + 30
        while True:                                 # the plugin may hold the old file for a moment
            try:
                return tmp.replace(crew.io / name)
            except PermissionError:
                if time.time() > end:
                    raise
                time.sleep(0.001)

    tries = [json.loads(n["text"]) for n in crew.notes("departure1", 10 ** 6)]
    stats = {"goal": "moon-departure", "attempts": 0, "stored_before": len(tries), "reflex": 0, "laya": 0,
             "flown_to_the_moon": 0, "reached": 0}
    seen, phase, plan, near, deadline = 0, "start", None, None, time.time() + a.minutes * 60
    while time.time() < deadline and not stats["reached"]:
        try:
            obs = json.loads(obs_path.read_text())
        except (OSError, ValueError):
            time.sleep(0.01)
            continue
        if obs["seq"] == seen:
            time.sleep(0.001)
            continue
        seen = obs["seq"]
        if phase == "burning" and obs.get("event") == "heartbeat":
            state = moon.state_of(obs)
            _, best = moon.coast(crew.compute.call, state, 5 * 86400.0, stop_past_moon=True)
            miss = best["height_m"] / 1000.0
            before = min((score(t["miss_km"]) for t in tries), default=math.inf)
            done = {"lead": plan[0], "dv": plan[1], "by": plan[2], "change": plan[3], "miss_km": round(miss, 1),
                    "pass_in_h": round(best["in_s"] / 3600, 2), "speed_past_m_s": round(best["speed_m_s"]),
                    "fuel_kg": obs["fuel_kg"], "gained": int(score(miss) < before), "run": a.run}
            tries.append(done)
            crew.note("pilot", "departure1", json.dumps(done))
            stats["attempts"] += 1
            stats["best_miss_km"] = min(tries, key=lambda t: score(t["miss_km"]))["miss_km"]
            print(json.dumps(done), flush=True)
            if PASS_KM[0] <= miss <= PASS_KM[1]:       # good enough: fly it and see
                phase, near = "coast", math.inf
                stats["flown_to_the_moon"] += 1
            else:
                phase = "start"
        if phase == "coast":
            near = min(near, obs["tgt_alt_km"])
            if obs["tgt_climb"] > 0 and obs["tgt_alt_km"] > near + 2000 or obs["tgt_alt_km"] <= 0 or obs["attempt"] != plan[4]:
                reached = PASS_KM[0] <= near <= PASS_KM[1]
                stats["reached"] += int(reached)
                with open(crew.out / "keep_attempts.txt", "a") as f:      # keep this flight's replay
                    f.write(f"{plan[4]}\n")
                crew.note("pilot", "departure_flown", json.dumps({"lead": plan[0], "dv": plan[1],
                          "nearest_km": round(near, 1), "reached": reached, "run": a.run}))
                print(json.dumps({"flown_nearest_km": near, "reached": reached}), flush=True)
                phase = "start"
            else:
                span = max(5.0, min(3600.0, 0.05 * obs["tgt_dist_km"] / max(0.1, obs["tgt_speed"] / 1000.0)))
                send(command(seen, span, mode=0, warp=1000))
                continue
        if phase == "start":
            plan = choose(tries, crew.laya)
            stats["reflex"] += plan[2] == "reflex"
            stats["laya"] += plan[2] == "laya"
            send(restore_line(obs, plan[0] + 40), "restore.txt")
            phase, asked = "restoring", obs["attempt"]
            send(command(seen, 0.2))
        elif phase == "restoring":
            if obs["attempt"] != asked:
                phase, plan = "waiting", (*plan[:4], obs["attempt"])
            else:
                send(command(seen, 0.2))
        if phase == "waiting":
            left = (lead(obs) - plan[0] + 180) % 360 - 180      # degrees still to close
            rate = 360.0 / max(obs["period_s"], 60.0)
            if left > 0.02:
                send(command(seen, min(left / rate, 60.0), warp=10 if left > 3 else 1))
            else:
                phase = "burning"
                send(command(seen, burn_seconds(plan[1], obs["fuel_kg"]), main=1))
    stats["osg_notes_total"] = crew.osg.ask({"op": "notes", "limit": 1})["total"]
    (crew.out / "summary.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
