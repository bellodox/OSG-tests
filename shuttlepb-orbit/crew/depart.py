#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew flies from an Earth parking orbit into orbit around the Moon and chooses every burn value itself.

Each flight starts in a 250 km circular orbit. Departure: when to burn (`lead`, degrees the Moon is ahead) and how
hard (`dv`). The pass by the Moon is forecast with OSG Compute; a pass of 50 to 1000 km is flown. Braking: how long
before the closest pass to burn (`lead_s`) and how hard (`dv`). The orbit around the Moon is read after the burn and
again one revolution later. Who chooses: System 2 (Granite) gives the first values and new ones when stuck; System 1
repeats what worked (reflex) or else Laya picks the next change and its size. Everything is stored in OSG Multi."""
import argparse, json, math, time
from pathlib import Path

import moon

# Set by code, not chosen: the parking orbit, the two burn directions, the goal, the limits, the menu and its units.
PARK_M, PARK_FUEL = 250e3, 500.0
PASS_KM, AIM_KM = (50.0, 1000.0), 300.0     # a pass worth flying
ORBIT_KM = (50.0, 1000.0)                   # the goal: low side over 50 km, peak under 1000 km
EMPTY, VEX, MAIN = 500.0, 5e4, 3e4
PHASES = {
    "departure": {"keys": ("lead", "dv"), "unit": (16.0, 80.0), "low": (0.0, 2000.0), "high": (360.0, 4500.0),
                  "what": {"lead": "degrees the Moon is ahead of the ship when the burn starts",
                           "dv": "m/s gained by burning along the direction of motion"},
                  "knobs": ("earlier", "later", "harder", "softer")},
    "braking": {"keys": ("lead_s", "dv"), "unit": (120.0, 100.0), "low": (0.0, 100.0), "high": (3000.0, 2500.0),
                "what": {"lead_s": "seconds before the closest pass of the Moon when the burn starts",
                         "dv": "m/s lost by burning against the motion relative to the Moon"},
                "knobs": ("sooner", "nearer", "harder", "softer")},
}
MOVES = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
SIZES = {"large": 4.0, "medium": 1.0, "small": 0.25}
STUCK = 40                                  # attempts without a gain before Granite is asked for new values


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


def pass_score(height_km):
    return abs(height_km - AIM_KM)


def orbit_error(obs):
    """0 for the goal's orbit; otherwise how far off, and far larger while the Moon does not hold the ship."""
    if obs["tgt_ecc"] >= 1:       # the speed left over after leaving the Moon: the same wherever it is measured
        r = 1738000.0 + 1000.0 * obs["tgt_alt_km"]
        return 1e6 + math.sqrt(max(0.0, obs["tgt_speed"] ** 2 - 2 * moon.GM_MOON / r))
    return min(9e5, max(0.0, ORBIT_KM[0] - obs["tgt_pe_km"]) + max(0.0, obs["tgt_ap_km"] - ORBIT_KM[1]))


def spot(t, keys):
    return tuple(round(t[k], 3) for k in keys)


def choose(tries, phase, pick):
    """The next change to the best stored attempt: (values, who chose, change, size). `pick(question, options)`
    is Laya. Later results for the same values replace earlier ones."""
    p = PHASES[phase]
    keys = p["keys"]
    latest = {spot(t, keys): t for t in tries}
    base = p["unit"]
    # around the best stored attempt, in steps that halve when every neighbour is tried; then around the next best
    for best in sorted(latest.values(), key=lambda t: t["score"])[:20]:
        for halvings in range(7):
            open_ = {}
            for name, move in zip(names(p), MOVES):
                for size, factor in SIZES.items():
                    step = [base[i] * factor / 2 ** halvings for i in (0, 1)]
                    v = [min(p["high"][i], max(p["low"][i], best[keys[i]] + move[i] * step[i])) for i in (0, 1)]
                    if phase == "departure":
                        v[0] = (best[keys[0]] + move[0] * step[0]) % 360
                    if tuple(round(x, 3) for x in v) not in latest:
                        open_[name, size] = v
            if open_:
                break
        if open_:
            break
    else:
        t = tries[-1]
        return [t[k] for k in keys], "only one left", "", ""
    last = tries[-1]
    if last.get("gained") and spot(last, keys) == spot(best, keys) and (last["change"], last["size"]) in open_:
        return open_[last["change"], last["size"]], "reflex", last["change"], last["size"]
    about = (f"{phase.capitalize()} for the Moon. Best so far: {best['result']}. Last attempt: {last['result']}.")

    def told(options, index):
        return {o: f"tried {sum(t.get(index) == o for t in tries)} better "
                   f"{sum(t.get(index) == o and t.get('gained', 0) for t in tries)}" for o in options}
    directions = list(dict.fromkeys(name for name, _ in open_))
    name, who = (directions[0], "only one left") if len(directions) == 1 else (
        pick(about + " Which change to the best attempt next?", told(directions, "change")), "laya")
    sizes = [s for n, s in open_ if n == name]
    size = sizes[0] if len(sizes) == 1 else pick(about + f" How big a step {name}?", told(sizes, "size"))
    return open_[name, size], who, name, size


def names(p):
    a, b, c, d = p["knobs"]
    return [a, b, c, d, f"{a} {c}", f"{a} {d}", f"{b} {c}", f"{b} {d}"]


def main():
    from crew import Crew
    goals = json.loads((Path(__file__).parent / "goals.json").read_text(encoding="utf-8"))
    wanted = goals["moon-orbit"]["live_successes"]      # orbits in a row

    class Crossing(Crew):
        def shared_prompt(self):
            return ("You are the commander of the spacecraft ShuttlePB. It flies from a circular orbit 250 km above "
                    "the Earth to an orbit around the Moon. You choose the values of the burns. Answer only with JSON.")

    ap = argparse.ArgumentParser()
    for name in ("io", "out", "data", "multi", "compute", "run"):
        ap.add_argument("--" + name, required=True)
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--llm", default="http://127.0.0.1:8080")
    a = ap.parse_args()
    crew = Crossing(a)
    if not crew.laya:
        raise SystemExit("System 1 (Laya) did not load")
    obs_path = crew.io / "obs.json"
    kinds = {"departure": "departure2", "braking": "braking2"}
    tries = {p: [json.loads(n["text"]) for n in crew.notes(k, 10 ** 6)] for p, k in kinds.items()}
    stats = {"goal": "moon-orbit", "flights": 0, "departures": 0, "brakings": 0, "orbits": 0, "in_a_row": 0,
             "best_in_a_row": 0, "granite": 0, "laya": 0, "reflex": 0, "only one left": 0,
             "stored_before": {p: len(t) for p, t in tries.items()}}
    since_gain = {p: 0 for p in PHASES}

    def say(record):
        print(json.dumps(record), flush=True)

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

    def pick(question, options):
        q = {"a": {"type": "choice", "instructions": question, "criteria": options}}
        began = time.time()
        p = crew.laya.predict(question, q)["answers"]["a"]["probabilities"]
        choice = max(options, key=lambda o: p.get(o, 0))
        crew.record("system1", "laya", "pilot", q, {"probabilities": p, "flown": choice},
                    round(time.time() - began, 3))
        return choice

    def granite(phase, why, obs):
        """System 2 names the values. If it gives none, Laya picks from evenly spread ones."""
        p = PHASES[phase]
        keys = p["keys"]
        task = (f"{why} Choose the {phase} burn.\n" +
                "".join(f"{k}: {p['what'][k]}, between {p['low'][i]:g} and {p['high'][i]:g}.\n" for i, k in enumerate(keys)) +
                f"The Moon is {obs['tgt_dist_km']:.0f} km away; speed relative to it {obs['tgt_speed']:.0f} m/s.")
        schema = {"type": "object", "properties": {k: {"type": "number"} for k in keys}, "required": list(keys)}
        try:
            reply = json.loads(crew.llm(task, 200, False, schema))
            v = [min(p["high"][i], max(p["low"][i], float(reply[k]))) for i, k in enumerate(keys)]
            return v, "granite"
        except (ValueError, KeyError, TypeError, OSError) as e:
            crew.log({"granite_error": repr(e)})
        v = []
        for i, k in enumerate(keys):
            spread = [p["low"][i] + (p["high"][i] - p["low"][i]) * j / 7 for j in range(1, 7)]
            options = {f"{x:.0f}": k for x in spread}
            v.append(float(pick(f"{task}\nWhich value for {k}?", options)))
        return v, "laya"

    def plan(phase, obs, fresh_flight):
        stored = tries[phase]
        keys = PHASES[phase]["keys"]
        if not stored:
            v, who = granite(phase, "Nothing has been tried yet.", obs)
            change = size = ""
        else:
            best = min({spot(t, keys): t for t in stored}.values(), key=lambda t: t["score"])
            if fresh_flight and best["ok"]:                      # reflex: do again what worked
                v, who, change, size = [best[k] for k in keys], "reflex", "", ""
            elif since_gain[phase] >= STUCK:
                since_gain[phase] = 0
                v, who = granite(phase, f"{STUCK} attempts brought no gain. Best so far: {best['result']}, with "
                                 + ", ".join(f"{k} {best[k]:.0f}" for k in keys) + ".", obs)
                change = size = ""
            else:
                v, who, change, size = choose(stored, phase, pick)
        stats[who] += 1
        return {keys[0]: v[0], keys[1]: v[1], "by": who, "change": change, "size": size}

    def learn(phase, made, score, ok, result, more):
        stored = tries[phase]
        before = min((t["score"] for t in stored), default=math.inf)
        done = {**made, "score": round(score, 1), "ok": ok, "result": result, "gained": int(score < before),
                "run": a.run, **more}
        since_gain[phase] = 0 if done["gained"] else since_gain[phase] + 1
        stored.append(done)
        crew.note("pilot", kinds[phase], json.dumps(done))
        stats[phase + "s"] += 1
        say({phase: done})

    seen, phase, deadline, heard = 0, "start", time.time() + a.minutes * 60, time.time()
    flight = depart = brake = passed = None
    new_flight = True

    def over(ok, why, obs):
        nonlocal phase, new_flight
        stats["flights"] += 1
        stats["orbits"] += int(ok)
        stats["in_a_row"] = stats["in_a_row"] + 1 if ok else 0
        stats["best_in_a_row"] = max(stats["best_in_a_row"], stats["in_a_row"])
        done = {"orbit": ok, "why": why, "departure": depart, "braking": brake, "in_a_row": stats["in_a_row"],
                "pe_km": obs.get("tgt_pe_km"), "ap_km": obs.get("tgt_ap_km"), "run": a.run}
        crew.note("pilot", "crossing2", json.dumps(done), "success" if ok else "failure")
        say({"flight": done})
        if ok:
            with open(crew.out / "keep_attempts.txt", "a") as f:      # keep this flight's replay
                f.write(f"{flight}\n")
        phase, new_flight = "start", True

    while time.time() < deadline and stats["in_a_row"] < wanted:
        try:
            obs = json.loads(obs_path.read_text())
        except (OSError, ValueError):
            obs = None
        if not obs or obs["seq"] == seen:
            if time.time() - heard > 600:
                raise SystemExit("the simulator sent nothing readable for ten minutes")
            time.sleep(0.001)
            continue
        seen, heard = obs["seq"], time.time()
        if phase in ("coast", "align", "braking", "holding") and obs["attempt"] != flight:
            over(False, "the simulator restarted the flight: " + obs.get("restart", ""), obs)
        if phase == "burning" and obs.get("event") == "heartbeat":
            _, best = moon.coast(crew.compute.call, moon.state_of(obs), 6 * 86400.0, stop_past_moon=True)
            miss = best["height_m"] / 1000.0
            ok = PASS_KM[0] <= miss <= PASS_KM[1]
            learn("departure", depart, pass_score(miss), ok, f"passes {miss:.0f} km from the Moon's surface",
                  {"miss_km": round(miss, 1), "pass_in_h": round(best["in_s"] / 3600, 2),
                   "speed_past_m_s": round(best["speed_m_s"])})
            passed, brake = miss, None
            phase = "coast" if ok else "start"
            new_flight = False
        if phase == "braking" and obs.get("event") == "heartbeat":
            error = orbit_error(obs)
            shape = (f"orbit {obs['tgt_pe_km']:.0f} by {obs['tgt_ap_km']:.0f} km" if obs["tgt_ecc"] < 1
                     else f"flew past at {obs['tgt_speed']:.0f} m/s")
            learn("braking", brake, error, error == 0, shape, {"pass_km": round(passed, 1),
                  "pe_km": obs["tgt_pe_km"], "ap_km": obs["tgt_ap_km"], "ecc": obs["tgt_ecc"]})
            if error:
                over(False, shape, obs)
            else:                                   # it must still be there one revolution later
                axis = 1738000.0 + 500.0 * (obs["tgt_pe_km"] + obs["tgt_ap_km"])
                phase, until = "holding", obs["t"] + 2 * math.pi * math.sqrt(axis ** 3 / moon.GM_MOON)
        if phase == "holding":
            if obs["t"] < until - 1:
                send(command(seen, min(600.0, until - obs["t"]), mode=0, warp=100))
                continue
            over(orbit_error(obs) == 0, "orbit one revolution after braking", obs)
        if phase == "coast":
            if obs["tgt_alt_km"] <= 0:
                over(False, "hit the Moon", obs)
            elif obs["tgt_dist_km"] > 30000:
                if obs["t"] - left_at > 8 * 86400:
                    over(False, "never came near the Moon", obs)
                else:
                    span = (obs["tgt_dist_km"] - 30000) / max(0.1, obs["tgt_speed"] / 1000.0)
                    send(command(seen, max(60.0, min(3600.0, 0.5 * span)), mode=0, warp=1000))
                    continue
            else:
                if brake is None:
                    brake = plan("braking", obs, True)
                left = obs["tgt_pet_s"] - brake["lead_s"] - 90
                if left > 1 and obs["tgt_climb"] < 0:
                    span = max(1.0, min(600.0, 0.8 * left))
                    send(command(seen, span, mode=0, warp=1000 if span > 300 else 100 if span > 30 else 10 if span > 5 else 1))
                    continue
                phase = "align"
        if phase == "align":
            left = obs["tgt_pet_s"] - brake["lead_s"]
            if left > 0.5 and obs["tgt_climb"] < 0:
                send(command(seen, min(left, 30.0), mode=8))
                continue
            phase = "braking"
            send(command(seen, burn_seconds(brake["dv"], obs["fuel_kg"]), main=1, mode=8))
            continue
        if phase == "start":
            depart = plan("departure", obs, new_flight)
            send(restore_line(obs, depart["lead"] + 40), "restore.txt")
            phase, asked = "restoring", obs["attempt"]
            send(command(seen, 0.2))
        elif phase == "restoring":
            if obs["attempt"] != asked:
                phase, flight = "waiting", obs["attempt"]
            else:
                send(command(seen, 0.2))
        if phase == "waiting":
            left = (lead(obs) - depart["lead"] + 180) % 360 - 180      # degrees still to close
            rate = 360.0 / max(obs["period_s"], 60.0)
            if left > 0.02:
                send(command(seen, min(left / rate, 60.0), warp=10 if left > 3 else 1))
            else:
                phase, left_at = "burning", obs["t"]
                send(command(seen, burn_seconds(depart["dv"], obs["fuel_kg"]), main=1))
    stats["mastered"] = stats["in_a_row"] >= wanted
    stats["osg_notes_total"] = crew.osg.ask({"op": "notes", "limit": 1})["total"]
    (crew.out / "summary.json").write_text(json.dumps(stats, indent=1))
    say(stats)


if __name__ == "__main__":
    main()
