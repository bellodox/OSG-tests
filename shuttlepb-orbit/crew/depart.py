#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew flies from an Earth parking orbit into orbit around the Moon and chooses every burn value itself.

Each flight starts at the same place in a 250 km circular orbit. Before each of the two burns the crew rehearses it:
it chooses values, OSG Compute flies them forward from the ship's state at that moment, and the result is scored.
Both burns are rehearsed before leaving the Earth: a departure counts only if the crew also finds a braking burn for it.
Values are never copied from an old flight without a rehearsal, because the Moon has moved since. The values that
reach the goal in rehearsal are flown. Departure: when to burn (`lead`, degrees the Moon is ahead) and how hard
(`dv`). Braking: how long before the closest pass (`lead_s`) and how hard (`dv`). The orbit is read from the ship's
instruments after braking and again one revolution later. Who chooses: System 2 (Granite) gives the first values and
new ones when stuck; System 1 starts from what worked on the last flight and repeats a change that helped (reflex);
Laya picks the other changes and their size, always among at least two. Everything is stored in OSG Multi."""
import argparse, json, math, time
from pathlib import Path

import moon

# Set by code, not chosen: the parking orbit, the two burn directions, the goal, the limits, the menu and its units.
PARK_M, PARK_FUEL, PARK_LEAD = 250e3, 500.0, 180.0
PASS_KM, AIM_KM = (50.0, 1000.0), 300.0     # a pass worth flying
ORBIT_KM = (50.0, 1000.0)                   # the goal: low side over 50 km, peak under 1000 km
REHEARSED_PASS_KM = 150.0                   # a rehearsed pass this close to AIM_KM is flown
REHEARSED_ORBIT_KM = (80.0, 950.0)          # a rehearsed orbit within this is flown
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
SIZES = {"huge": 4.0, "large": 1.0, "medium": 0.25, "small": 0.06, "tiny": 0.015}
LIMIT = {"departure": 400, "braking": 150}  # rehearsals of one burn before giving up on the best values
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
    return f"{seq} 0 0 1 90 {main} 0 {max(0.01, seconds):.3f} 0 0 0 0 -100000 {mode} 0 0 0 0 0 0 {warp}"


def orbit_error(low_km, peak_km, ecc, left_over, limits=ORBIT_KM):
    """0 for the goal's orbit; otherwise how far off, and far larger while the Moon does not hold the ship."""
    if ecc >= 1:
        return 1e6 + left_over
    return min(9e5, max(0.0, limits[0] - low_km) + max(0.0, peak_km - limits[1]))


def too_fast(height_m, speed):
    """Speed at the closest pass beyond what the hardest braking can take off and still reach the goal's orbit."""
    low, peak = (moon.MOON_RADIUS + 1000 * k for k in REHEARSED_ORBIT_KM)
    r = moon.MOON_RADIUS + min(peak - moon.MOON_RADIUS, max(low - moon.MOON_RADIUS, height_m))
    return max(0.0, speed - PHASES["braking"]["high"][1] - math.sqrt(2 * moon.GM_MOON * peak / (r * (r + peak))))


def left_over_speed(distance_m, speed):
    """The speed left after leaving the Moon: the same wherever it is measured."""
    return math.sqrt(max(0.0, speed ** 2 - 2 * moon.GM_MOON / distance_m))


def neighbours(best, phase, tried, scale):
    """The open changes to the best values: {change: {size: values}}, only changes with two sizes or more to pick."""
    p = PHASES[phase]
    out = {}
    for name, move in zip(names(p), MOVES):
        sizes = {}
        for size, factor in SIZES.items():
            v = [best[i] + move[i] * p["unit"][i] * factor * scale for i in (0, 1)]
            v = [v[0] % 360 if phase == "departure" else v[0], v[1]]
            if all(p["low"][i] <= v[i] <= p["high"][i] for i in (0, 1)) and spot(v) not in tried:
                sizes[size] = v
        if len(sizes) > 1:
            out[name] = sizes
    return out


def spot(v):
    return tuple(round(x, 4) for x in v)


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
    worked = {}                 # the values last flown with success, per burn: where the next rehearsals start
    for p in PHASES:
        good = [json.loads(n["text"]) for n in crew.notes(p + "_flown", 10 ** 6)]
        good = [g for g in good if g["ok"]]
        if good:
            worked[p] = [good[-1][k] for k in PHASES[p]["keys"]]
    helped = {p: {} for p in PHASES}        # change or size -> [rehearsed, better]
    for n in crew.notes("rehearsals", 10 ** 6):
        for p, counts in json.loads(n["text"])["helped"].items():
            for name, (n_tried, n_better) in counts.items():
                c = helped[p].setdefault(name, [0, 0])
                c[0], c[1] = c[0] + n_tried, c[1] + n_better
    stats = {"goal": "moon-orbit", "flights": 0, "departures": 0, "brakings": 0, "orbits": 0, "in_a_row": 0,
             "best_in_a_row": 0, "rehearsals": 0, "granite": 0, "laya": 0, "reflex": 0,
             "stored_before": {"worked": dict(worked)}}

    def compute(name, args):
        """Every OSG Compute call goes into the full log with its input and output."""
        began = time.time()
        out = crew.compute.call(name, args)
        crew.record("compute", name, "pilot", args, out, round(time.time() - began, 3))
        return out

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

    def rehearse_departure(obs, found):
        """Values -> what the forecast gives for them, from the ship's present state. `found` gets the braking burn
        rehearsed for a departure that counts."""
        now, call = lead(obs), compute
        at = moon.ahead(call, moon.state_of(obs))

        def run(v):
            wait = (now - v[0]) % 360 / 360 * obs["period_s"]
            if wait < 60:                                       # too late for this time round
                wait += obs["period_s"]
            before = at(wait)
            after, burnt = moon.burn(call, before, v[1], obs["fuel_kg"])
            best = moon.coast(call, after, 6 * 86400.0, stop_past_moon=True)[1]
            miss, fast = best["height_m"] / 1000, too_fast(best["height_m"], best["speed_m_s"])
            score, start = abs(miss - AIM_KM) + fast, obs["t"] + wait
            text = f"passes {miss:.0f} km from the Moon's surface"
            if fast:
                return score, False, text + f", {fast:.0f} m/s too fast for any braking", start
            if abs(miss - AIM_KM) > REHEARSED_PASS_KM:
                return score, False, text, start
            # this departure would do: now rehearse the braking that follows it
            braking = plan("braking", rehearse_braking(after, start + burnt["seconds"], burnt["fuel_kg"]),
                           found.get("braking") or worked.get("braking"), ahead=True)
            if not braking:
                return score + 200.0, False, text + ", no braking found", start
            found["braking"] = [braking[k] for k in PHASES["braking"]["keys"]]
            return score, True, text, start
        return run

    def rehearse_braking(state, t, fuel):
        """The same for the braking burn, from a state of the ship at time t: flown now, or forecast."""
        call = compute
        closest = moon.coast(call, state, 3 * 86400.0, stop_past_moon=True)[1]["in_s"]
        at = moon.ahead(call, state)

        def run(v):
            wait = closest - v[0]
            if wait < 200:
                return 2e6 + v[0], False, "too early to get ready", t
            before = at(wait)
            after = moon.burn(call, before, v[1], fuel, against_moon=True)[0]
            low, peak, ecc = moon.orbit(call, after)
            speed = math.dist(after[3:6], after[9:12])
            score = orbit_error(low / 1000, (peak or 0) / 1000, ecc,
                                left_over_speed(math.dist(after[0:3], after[6:9]), speed), REHEARSED_ORBIT_KM)
            text = f"orbit {low / 1000:.0f} by {peak / 1000:.0f} km" if ecc < 1 else (
                f"flies past, {score - 1e6:.0f} m/s too fast to stay")
            return score, score == 0, text, t + wait
        return run

    def plan(phase, run, first=None, ahead=False):
        """The crew rehearses until a burn reaches the goal, beginning with the values `first` if there are any.
        Returns the burn with the time to start it, or None. With `ahead` the burn is only a rehearsal for later:
        none found within the limit gives None."""
        keys = PHASES[phase]["keys"]
        tried, best, repeat, scale, dry, counts = set(), None, None, 1.0, 0, {}
        began, last, chosen = time.time(), "", {"granite": 0, "laya": 0, "reflex": 0}
        count = 0
        while time.time() < deadline:
            count += 1
            if count > LIMIT[phase]:
                if ahead:
                    return None
                if phase == "braking":                          # the Moon will not wait: fly the best found
                    v, start, last = best[1], best[2], best[3]
                    who = "reflex"
                    break
                best, repeat, scale, dry, count = None, None, 1.0, 0, 0     # departure: begin again
                first = None
            change = size = ""
            if best is None and first:
                v, who = first, "reflex"                        # start from what worked last
            elif best is None or dry >= STUCK:
                why = "Nothing has been tried yet." if best is None else (
                    f"{STUCK} rehearsals brought no gain. Best: {best[3]}, with "
                    + ", ".join(f"{k} {x:.1f}" for k, x in zip(keys, best[1])) + ".")
                (v, who), dry = granite(phase, why, obs), 0
            else:
                open_ = neighbours(best[1], phase, tried, scale)
                while len(open_) < 2:                           # too few left to choose from: finer steps
                    scale = scale / 3 if scale > 1e-3 else 3.0     # all tried nearby: finer, then wider
                    open_ = neighbours(best[1], phase, tried, scale)
                if repeat and repeat[1] in open_.get(repeat[0], {}):
                    (change, size), who = repeat, "reflex"
                else:
                    def told(options):
                        return {o: "tried {} better {}".format(*helped[phase].get(o, (0, 0))) for o in options}
                    about = f"{phase.capitalize()} for the Moon. Best: {best[3]}. Last: {last}."
                    change = pick(about + " Which change to the best next?", told(open_))
                    size, who = pick(about + f" How big a step {change}?", told(open_[change])), "laya"
                v = open_[change][size]
            tried.add(spot(v))
            score, reached, last, start = run(v)
            better = best is None or score < best[0]
            for name in (change, size):
                if name:
                    for table in (helped[phase], counts):
                        c = table.setdefault(name, [0, 0])
                        c[0], c[1] = c[0] + 1, c[1] + better
            repeat = (change, size) if better and change else None
            dry = 0 if better else dry + 1
            if better:
                best, scale = (score, v, start, last), 1.0
            stats[who] += 1
            stats["rehearsals"] += 1
            chosen[who] += 1
            say({"rehearsal": phase, **{k: round(x, 3) for k, x in zip(keys, v)}, "by": who, "change": change,
                 "size": size, "result": last, "better": int(better)})
            if reached:
                break
        else:
            return None
        made = {keys[0]: v[0], keys[1]: v[1], "by": who, "start_t": start, "rehearsed": last}
        crew.note("pilot", "rehearsals", json.dumps({"burn": phase, **made, "ahead": ahead, "chosen": chosen, "run": a.run,
                                                     "seconds": round(time.time() - began, 1), "helped": {phase: counts}}))
        return made

    def learn(phase, made, ok, result, more):
        done = {**made, "ok": ok, "result": result, "run": a.run, **more}
        if ok:
            worked[phase] = [made[k] for k in PHASES[phase]["keys"]]
        crew.note("pilot", phase + "_flown", json.dumps(done), "success" if ok else "failure")
        stats[phase + "s"] += 1
        say({phase: done})

    seen, phase, deadline, heard = 0, "start", time.time() + a.minutes * 60, time.time()
    flight = depart = brake = passed = None

    def over(ok, why, obs):
        nonlocal phase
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
        phase = "start"

    def wrong(obs):
        return orbit_error(obs["tgt_pe_km"], obs["tgt_ap_km"], obs["tgt_ecc"],
                           left_over_speed(1000 * obs["tgt_dist_km"], obs["tgt_speed"]))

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
            _, best = moon.coast(compute, moon.state_of(obs), 6 * 86400.0, stop_past_moon=True)
            miss = best["height_m"] / 1000.0
            ok = PASS_KM[0] <= miss <= PASS_KM[1]
            learn("departure", depart, ok, f"passes {miss:.0f} km from the Moon's surface",
                  {"miss_km": round(miss, 1), "pass_in_h": round(best["in_s"] / 3600, 2),
                   "speed_past_m_s": round(best["speed_m_s"])})
            passed, brake = miss, None
            phase = "coast" if ok else "start"
        if phase == "braking" and obs.get("event") == "heartbeat":
            error = wrong(obs)
            shape = (f"orbit {obs['tgt_pe_km']:.0f} by {obs['tgt_ap_km']:.0f} km" if obs["tgt_ecc"] < 1
                     else f"flew past at {obs['tgt_speed']:.0f} m/s")
            learn("braking", brake, error == 0, shape, {"pass_km": round(passed, 1),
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
            over(wrong(obs) == 0, "orbit one revolution after braking", obs)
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
                    brake = plan("braking", rehearse_braking(moon.state_of(obs), obs["t"], obs["fuel_kg"]),
                                 depart.get("braking") or worked.get("braking"))
                    heard = time.time()
                    if brake is None:
                        break                                   # time is up
                left = brake["start_t"] - obs["t"] - 120
                if left > 1:
                    span = max(1.0, min(600.0, 0.8 * left))
                    send(command(seen, span, mode=0, warp=100 if span > 30 else 10 if span > 5 else 1))
                    continue
                phase = "align"
        if phase == "align":                                    # nose against the motion relative to the Moon
            left = brake["start_t"] - obs["t"]
            if left > 0.02:
                send(command(seen, max(0.02, min(left, 30.0)), mode=8))
                continue
            phase = "braking"
            send(command(seen, moon.burn(compute, moon.state_of(obs), brake["dv"], obs["fuel_kg"], True)[1]["seconds"], main=1, mode=8))
            continue
        if phase == "start":
            send(restore_line(obs, PARK_LEAD), "restore.txt")
            phase, asked = "restoring", obs["attempt"]
            send(command(seen, 0.2))
        elif phase == "restoring":
            if obs["attempt"] != asked:
                phase, flight = "waiting", obs["attempt"]
                found = {}
                depart = plan("departure", rehearse_departure(obs, found), worked.get("departure"))
                heard = time.time()
                if depart is None:
                    break                                       # time is up
                depart.update(found)
            else:
                send(command(seen, 0.2))
        if phase == "waiting":
            left = depart["start_t"] - obs["t"]
            if left > 0.02:
                send(command(seen, min(left if left < 20 else left - 15, 600.0), warp=10 if left >= 20 else 1))
            else:
                phase, left_at = "burning", obs["t"]
                send(command(seen, moon.burn(compute, moon.state_of(obs), depart["dv"], obs["fuel_kg"])[1]["seconds"], main=1))
    stats["mastered"] = stats["in_a_row"] >= wanted
    stats["osg_notes_total"] = crew.osg.ask({"op": "notes", "limit": 1})["total"]
    (crew.out / "summary.json").write_text(json.dumps(stats, indent=1))
    say(stats)


if __name__ == "__main__":
    main()
