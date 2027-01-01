#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew flies from an Earth parking orbit into orbit around the Moon and chooses every burn itself: its
direction, when it starts and how hard it is.

Four kinds of burn: departure, correction (on the way, when a new forecast says the ship will miss), braking, and
trim (in orbit round the Moon, when the orbit is not the goal's). Each is rehearsed before it is flown: every forecast
is computed by OSG Compute (`osg_flight`) from the ship's state. A departure counts only if a braking burn is found
for it. System 1 (Laya and a reflex) starts from what OSG memory says worked, picks the next change and which memory
to read. It escalates to System 2 (Granite), which calls OSG memory, OSG Compute and the ship's controls itself, only
when there is nothing to start from, it is stuck, or System 1 asks. System 0 (this code and the plugin) waits, turns
the ship and burns. After every flight, failed ones too, a lesson is stored in OSG Multi, and System 1's decision
layers are trained on what its choices led to."""
import argparse, json, math, subprocess, sys, time
from pathlib import Path

import moon

# The task, set by code: where each flight starts and what counts as reached. Everything flown is the crew's choice.
PARK_M, PARK_FUEL, PARK_LEAD = 250e3, 500.0, 180.0
PASS_KM = (50.0, 1000.0)                    # a pass of the Moon worth flying
ORBIT_KM = (50.0, 1000.0)                   # the goal: low side over 50 km, peak under 1000 km
REHEARSED_PASS_KM = (150.0, 700.0)          # margins kept in rehearsal
REHEARSED_ORBIT_KM = (80.0, 950.0)
DIRECTIONS = tuple(moon.MODES)
# x and dv of each kind of burn: range to search and the unit of one step.
KINDS = {
    "departure": {"x": "lead", "unit": (16.0, 80.0), "low": (0.0, 0.0), "high": (360.0, 6000.0),
                  "means": "x = degrees the Moon is ahead of the ship when the burn starts; dv in m/s"},
    "correction": {"x": "wait_s", "unit": (3600.0, 10.0), "low": (60.0, 0.0), "high": (86400.0, 2000.0),
                   "means": "x = seconds from now until the burn starts; dv in m/s"},
    "braking": {"x": "lead_s", "unit": (120.0, 100.0), "low": (0.0, 0.0), "high": (3000.0, 10000.0),
                "means": "x = seconds before the closest pass of the Moon when the burn starts; dv in m/s"},
    "trim": {"x": "wait_s", "unit": (600.0, 30.0), "low": (60.0, 0.0), "high": (40000.0, 3000.0),
             "means": "x = seconds from now until the burn starts; dv in m/s"},
}
MOVES = {"earlier or less x": (-1, 0), "later or more x": (1, 0), "softer": (0, -1), "harder": (0, 1),
         "less x and softer": (-1, -1), "less x and harder": (-1, 1), "more x and softer": (1, -1),
         "more x and harder": (1, 1)}
SIZES = {"huge": 4.0, "large": 1.0, "medium": 0.25, "small": 0.06, "tiny": 0.015}
LIMIT = {"departure": 400, "correction": 60, "braking": 150, "trim": 100}   # rehearsals before giving up
STUCK = 40                                  # rehearsals without a gain before System 2 is asked


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def unit(a):
    n = math.sqrt(dot(a, a))
    return [x / n for x in a]


def parking(obs, ahead):
    """The start of each flight: a circular orbit in the Moon's own orbital plane, the Moon `ahead` degrees ahead."""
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


def command(seq, seconds, main=0, mode=3, warp=1, hover=0, rcs=(0, 0, 0)):
    # seq, pitch x2, ramp, heading, main, hover, max s, until alt/ap/pe, max pressure, min climb, autopilot, bank,
    # RCS x3, until apoapsis time, live, time acceleration
    return (f"{seq} 0 0 1 90 {main} {hover} {max(0.01, seconds):.3f} 0 0 0 0 -100000 {mode} 0 "
            f"{rcs[0]} {rcs[1]} {rcs[2]} 0 0 {warp}")


def orbit_error(low_km, peak_km, ecc, left_over, limits=ORBIT_KM):
    """0 for the goal's orbit; otherwise how far off, and far larger while the Moon does not hold the ship."""
    if ecc >= 1:
        return 1e6 + left_over
    return min(9e5, max(0.0, limits[0] - low_km) + max(0.0, peak_km - limits[1]))


def outside(value, limits):
    return max(0.0, limits[0] - value, value - limits[1])


def spot(v):
    return (v[0], round(v[1], 4), round(v[2], 4))


def neighbours(best, kind, tried, scale):
    """The open changes to the best burn: {change: {size: burn}}."""
    k, out = KINDS[kind], {}
    for name, move in MOVES.items():
        sizes = {}
        for size, factor in SIZES.items():
            x, dv = (best[i + 1] + move[i] * k["unit"][i] * factor * scale for i in (0, 1))
            if kind == "departure":
                x %= 360
            v = (best[0], x, dv)
            if all(k["low"][i] <= v[i + 1] <= k["high"][i] for i in (0, 1)) and spot(v) not in tried:
                sizes[size] = v
        if len(sizes) > 1:
            out[name] = sizes
    for d in DIRECTIONS:
        v = (d, best[1], best[2])
        if d != best[0] and spot(v) not in tried:
            out["point " + d] = {"same": v}
    return out


def main():
    from crew import Crew
    from agent import Mind, MEMORY
    goals = json.loads((Path(__file__).parent / "goals.json").read_text(encoding="utf-8"))
    wanted = goals["moon-orbit"]["live_successes"]      # orbits in a row

    class Crossing(Crew):
        def shared_prompt(self):
            return ("You are the commander of the spacecraft ShuttlePB. It flies from a circular orbit 250 km above "
                    "the Earth to an orbit around the Moon. Answer only with JSON.")

    ap = argparse.ArgumentParser()
    for name in ("io", "out", "data", "multi", "compute", "run"):
        ap.add_argument("--" + name, required=True)
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--llm", default="http://127.0.0.1:8080")
    a = ap.parse_args()
    crew = Crossing(a)
    if not crew.laya:
        raise SystemExit("System 1 (Laya) did not load")
    data = Path(a.data)
    heads, examples_file = data / "laya_heads.safetensors", data / "laya_examples.jsonl"
    if heads.exists():                                  # what System 1 learned in earlier runs
        try:
            import laya, learn_laya
            crew.laya = laya.load(str(learn_laya.merge(heads, crew.out / "laya_carried")))
        except Exception as e:
            crew.log({"laya_error": repr(e)})
    obs_path = crew.io / "obs.json"
    stats = {"goal": "moon-orbit", "flights": 0, "departure": 0, "correction": 0, "braking": 0, "trim": 0,
             "orbits": 0, "in_a_row": 0, "best_in_a_row": 0, "rehearsals": 0, "granite": 0, "laya": 0, "reflex": 0}
    helped = {k: {} for k in KINDS}                     # change -> [rehearsed, better]
    for n in crew.notes("rehearsals", 10 ** 6):
        r = json.loads(n["text"])
        for name, (n_tried, n_better) in r.get("helped", {}).items():
            c = helped.get(r.get("burn"), {}).setdefault(name, [0, 0])
            c[0], c[1] = c[0] + n_tried, c[1] + n_better
    deadline, now = time.time() + a.minutes * 60, {"obs": None, "seq": 0}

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

    def read():
        """The next observation from the simulator."""
        heard = time.time()
        while True:
            try:
                obs = json.loads(obs_path.read_text())
            except (OSError, ValueError):
                obs = None
            if obs and obs["seq"] != now["seq"]:
                now["obs"], now["seq"] = obs, obs["seq"]
                return obs
            if time.time() - heard > 600:
                raise SystemExit("the simulator sent nothing readable for ten minutes")
            time.sleep(0.001)

    def fly_by_hand(c):
        """The commander's own hands on the controls."""
        send(command(now["seq"], min(600.0, max(0.1, float(c.get("seconds", 1)))), main=float(c.get("main", 0)),
                     mode=int(c.get("mode", 0)), hover=float(c.get("hover", 0)),
                     rcs=tuple(float(c.get(k, 0)) for k in ("rcs_forward", "rcs_up", "rcs_right"))))
        return read()

    mind = Mind(crew, compute, fly_by_hand, say)

    def flown(kind):
        return [g for g in mind.recall(kind + "_flown", 10 ** 6) if isinstance(g, dict) and "direction" in g]

    def burn_of(g, kind):
        return (g["direction"], g[KINDS[kind]["x"]], g["dv"])

    def command_burn(kind, why, read_now):
        """System 2 is asked for a burn."""
        k = KINDS[kind]
        question = (f"{why} Choose the {kind} burn: {k['means']}; x from {k['low'][0]:g} to {k['high'][0]:g}, dv from "
                    f"{k['low'][1]:g} to {k['high'][1]:g}. System 1 read this in OSG memory: {json.dumps(read_now)[:900]}")
        answer = mind.command(question, now["obs"])
        if not answer or answer[0] not in moon.MODES:
            return None
        return (answer[0], *(min(k["high"][i], max(k["low"][i], answer[i + 1])) for i in (0, 1)))

    # ---- rehearsals: every number comes from OSG Compute ----
    def approach(state, direction, dv, fuel, about_moon=False):
        """A burn, then the flight until the Moon is passed: state and burn after it, and the closest pass."""
        after, burnt = moon.burn(compute, state, dv, fuel, direction, about_moon)
        return after, burnt, moon.coast(compute, after, 6 * 86400.0, stop_past_moon=True)[1]

    def rehearse(kind, state, t, fuel, found):
        """A function: burn -> (score, reached, what happens, when to start)."""
        at = moon.ahead(compute, state)
        if kind == "departure":
            angle, period = moon.angle(compute, state)
        if kind == "braking":
            closest = moon.coast(compute, state, 6 * 86400.0, stop_past_moon=True)[1]["in_s"]

        def run(v):
            direction, x, dv = v
            if kind == "departure":
                wait = (angle - x) % 360 / 360 * period
                wait += period if wait < 60 else 0
            else:
                wait = closest - x if kind == "braking" else x
            if wait < (200 if kind == "braking" else 30):
                return 2e6 + x, False, "too early to get ready", t
            about_moon = kind in ("braking", "trim") or math.dist(at(wait)[0:3], at(wait)[6:9]) < 6e7
            if kind in ("departure", "correction"):
                after, burnt, best = approach(at(wait), direction, dv, fuel, about_moon)
                miss = best["height_m"] / 1000
                score = outside(miss, REHEARSED_PASS_KM)
                text = f"passes {miss:.0f} km from the Moon's surface"
                if score or kind == "correction":
                    return score, score == 0, text, t + wait
                # this departure would do: rehearse the braking that follows it
                braking = plan("braking", after, t + wait + burnt["seconds"], burnt["fuel_kg"], ahead=True)
                if not braking:
                    return 200.0 + best.get("capture_dv_m_s", 0) / 100, False, text + ", no braking found", t + wait
                found["braking"] = braking
                return 0.0, True, text, t + wait
            after = moon.burn(compute, at(wait), dv, fuel, direction, True)[0]
            o = moon.orbit(compute, after)
            peak = (o["peak_m"] or 0) / 1000
            score = orbit_error(o["low_m"] / 1000, peak, o["ecc"], o["excess_m_s"], REHEARSED_ORBIT_KM)
            text = (f"orbit {o['low_m'] / 1000:.0f} by {peak:.0f} km" if o["ecc"] < 1
                    else f"flies past, {o['excess_m_s']:.0f} m/s too fast to stay")
            return score, score == 0, text, t + wait
        return run

    def plan(kind, state, t, fuel, ahead=False, why=""):
        """The crew rehearses until a burn reaches the goal. Returns it with the time to start it, or None."""
        found = {}
        run = rehearse(kind, state, t, fuel, found)
        tried, best, repeat, scale, dry, counts = set(), None, None, 1.0, 0, {}
        began, last, chosen, count, asked = time.time(), "", {"granite": 0, "laya": 0, "reflex": 0}, 0, False
        # System 1 recalls: which memory to read for this, and where to start from.
        what = mind.pick(f"{kind} burn to plan. Which OSG memory helps most?", MEMORY)
        read_now = mind.recall(what, 2) + mind.recall("lesson", 2)
        records = flown(kind)
        failed = {spot(burn_of(g, kind)) for g in records if not g["ok"]}
        starts = [burn_of(g, kind) for g in records if g["ok"] and spot(burn_of(g, kind)) not in failed]
        first = starts[-1] if starts else None
        while time.time() < deadline:
            count += 1
            if count > LIMIT[kind]:
                if kind == "braking" and not ahead and best:        # the Moon will not wait: fly the best found
                    v, start, last, who = best[1], best[2], best[3], "reflex"
                    break
                return None
            change = size = ""
            laya_chose = False
            if first:
                v, who, first = first, "reflex", None               # start from what worked last
            else:
                if not ahead and (best is None or dry >= STUCK):
                    why_now = why or ("Nothing in memory to start from." if best is None else
                                      f"{STUCK} rehearsals brought no gain. Best: {best[3]} with {best[1]}.")
                    v, who, dry = command_burn(kind, why_now, read_now), "granite", 0
                else:
                    v = None
                if v is None and best is not None:
                    open_ = neighbours(best[1], kind, tried, scale)
                    while len(open_) < 2:                           # all tried nearby: finer, then wider
                        scale = scale / 3 if scale > 1e-3 else 3.0
                        open_ = neighbours(best[1], kind, tried, scale)
                    if repeat and repeat[1] in open_.get(repeat[0], {}):
                        (change, size), who = repeat, "reflex"
                    else:
                        options = {o: "tried {} better {}".format(*helped[kind].get(o, (0, 0))) for o in open_}
                        if dry >= 10 and not asked and not ahead:
                            options["ask the commander"] = "System 2 thinks it over with its tools: slow"
                        change = mind.pick(f"{kind} burn. Best: {best[3]}. Last: {last}. Which change next?", options)
                        if change == "ask the commander":
                            asked, change = True, ""
                            v, who = command_burn(kind, f"System 1 escalates. Best: {best[3]} with {best[1]}.", read_now), "granite"
                            if v is None:
                                continue
                        else:
                            laya_chose, who = True, "laya"
                            size = (mind.pick(f"{kind} burn. How big a step {change}?", dict.fromkeys(open_[change], change))
                                    if len(open_[change]) > 1 else next(iter(open_[change])))
                    if change:
                        v = open_[change][size]
                if v is None:       # System 2 gave nothing to start from: System 1 picks from evenly spread burns
                    k = KINDS[kind]
                    spread = {f"{d} x={k['low'][0] + (k['high'][0] - k['low'][0]) * i / 5:.0f} "
                              f"dv={k['low'][1] + (k['high'][1] - k['low'][1]) * j / 5:.0f}":
                              (d, k["low"][0] + (k["high"][0] - k["low"][0]) * i / 5,
                               k["low"][1] + (k["high"][1] - k["low"][1]) * j / 5)
                              for d in DIRECTIONS for i in range(1, 5) for j in range(1, 5)}
                    open_spread = [o for o in spread if spot(spread[o]) not in tried]
                    options = {o: "untried" for o in open_spread[count % 7::7][:8] or open_spread[:8]}
                    v, who = spread[mind.pick(f"{kind} burn with nothing known. Which to try?", options)], "laya"
            tried.add(spot(v))
            score, reached, last, start = run(v)
            better = best is None or score < best[0]
            if laya_chose:
                mind.learned(better)
            if change:
                for table in (helped[kind], counts):
                    c = table.setdefault(change, [0, 0])
                    c[0], c[1] = c[0] + 1, c[1] + better
            repeat = (change, size) if better and change else None
            dry = 0 if better else dry + 1
            if better:
                best, scale = (score, v, start, last), 1.0
            stats[who] += 1
            stats["rehearsals"] += 1
            chosen[who] += 1
            say({"rehearsal": kind, "direction": v[0], KINDS[kind]["x"]: round(v[1], 3), "dv": round(v[2], 3),
                 "by": who, "change": change, "size": size, "result": last, "better": int(better)})
            if reached:
                break
        else:
            return None
        made = {"kind": kind, "direction": v[0], KINDS[kind]["x"]: v[1], "dv": v[2], "by": who, "start_t": start,
                "rehearsed": last}
        if "braking" in found:
            made["braking_ahead"] = found["braking"]
        crew.note("pilot", "rehearsals", json.dumps({"burn": kind, **{k: made[k] for k in ("direction", "dv", "by")},
                  "x": v[1], "rehearsed": last, "ahead": ahead, "chosen": chosen, "helped": counts, "run": a.run,
                  "seconds": round(time.time() - began, 1)}))
        return made

    # ---- flying ----
    flight = {"attempt": None, "phase": "start", "burns": [], "man": None, "checked": 0.0, "until": 0.0, "fixes": 0}

    def learn(ok, result, more):
        man = flight["man"]
        done = {**{k: v for k, v in man.items() if k != "braking_ahead"}, "ok": ok, "result": result, "run": a.run, **more}
        flight["burns"].append(done)
        crew.note("pilot", man["kind"] + "_flown", json.dumps(done), "success" if ok else "failure")
        stats[man["kind"]] += 1
        say({man["kind"]: done})

    def over(ok, why, obs):
        """The flight has ended. What it taught is stored for the next one, whether it reached the goal or not."""
        crew.ingest()                               # the flight's path goes into OSG Multi
        stats["flights"] += 1
        stats["orbits"] += int(ok)
        stats["in_a_row"] = stats["in_a_row"] + 1 if ok else 0
        stats["best_in_a_row"] = max(stats["best_in_a_row"], stats["in_a_row"])
        burns = "; ".join(f"{b['kind']} {b['direction']} {KINDS[b['kind']]['x']} {b[KINDS[b['kind']]['x']]:.1f} "
                          f"dv {b['dv']:.1f} gave: {b['result']}" for b in flight["burns"])
        lesson = (f"Moon crossing {'succeeded' if ok else 'FAILED'}: {why}. Start date: Moon "
                  f"{obs['tgt_dist_km']:.0f} km from the ship at the end. Burns: {burns or 'none flown'}.")
        r = crew.osg.ask({"op": "note", "run": a.run, "actor": "pilot", "kind": "lesson", "text": lesson,
                          "outcome": "success" if ok else "failure", "task": "ShuttlePB Earth orbit to Moon orbit"})
        if not r["ok"]:
            crew.log({"osg_error": r["error"]})
        done = {"orbit": ok, "why": why, "burns": flight["burns"], "in_a_row": stats["in_a_row"],
                "pe_km": obs.get("tgt_pe_km"), "ap_km": obs.get("tgt_ap_km"), "run": a.run}
        crew.note("pilot", "crossing2", json.dumps(done), "success" if ok else "failure")
        say({"flight": done})
        with open(crew.out / "keep_attempts.txt", "a") as f:      # keep this flight's replay
            f.write(f"{flight['attempt']}\n")
        flight["phase"] = "start"

    def take(man):
        flight["man"], flight["phase"] = man, "wait"

    def repair(obs, why):
        """The orbit is not the goal's: rehearse a trim from where the ship really is."""
        if flight["fixes"] < 5 and obs["fuel_kg"] > 5:
            flight["fixes"] += 1
            man = plan("trim", moon.state_of(obs), obs["t"], obs["fuel_kg"], why=why)
            if man:
                return take(man)
        over(False, why, now["obs"])

    def shape(obs):
        return (f"orbit {obs['tgt_pe_km']:.0f} by {obs['tgt_ap_km']:.0f} km" if obs["tgt_ecc"] < 1
                else f"flew past at {obs['tgt_speed']:.0f} m/s")

    def reached(obs):
        return orbit_error(obs["tgt_pe_km"], obs["tgt_ap_km"], obs["tgt_ecc"], obs["tgt_speed"]) == 0

    def forecast_pass(obs):
        return moon.coast(compute, moon.state_of(obs), 6 * 86400.0, stop_past_moon=True)[1]

    def evaluate(obs):
        """What the burn just flown really did, by the instruments and a fresh forecast."""
        kind = flight["man"]["kind"]
        if kind in ("departure", "correction"):
            best = forecast_pass(obs)
            miss = best["height_m"] / 1000.0
            learn(not outside(miss, PASS_KM), f"passes {miss:.0f} km from the Moon's surface",
                  {"miss_km": round(miss, 1), "pass_in_h": round(best["in_s"] / 3600, 2),
                   "speed_past_m_s": round(best["speed_m_s"])})
            flight["phase"], flight["checked"] = "coast", 0.0       # a miss is seen and corrected from here
            return
        learn(reached(obs), shape(obs), {"pe_km": obs["tgt_pe_km"], "ap_km": obs["tgt_ap_km"], "ecc": obs["tgt_ecc"]})
        if reached(obs):                                            # it must still be there one revolution later
            axis = 1738000.0 + 500.0 * (obs["tgt_pe_km"] + obs["tgt_ap_km"])
            flight["phase"], flight["until"] = "holding", obs["t"] + 2 * math.pi * math.sqrt(axis ** 3 / moon.GM_MOON)
        else:
            repair(obs, f"After {kind}: {shape(obs)}.")

    def step(obs):
        """System 0: the next command for the ship, and the decisions that are due."""
        phase = flight["phase"]
        if phase not in ("start", "restoring") and obs["attempt"] != flight["attempt"]:
            over(False, "the simulator restarted the flight: " + obs.get("restart", ""), obs)
            phase = flight["phase"]
        if phase == "burning" and obs.get("event") == "heartbeat":
            evaluate(obs)
            obs, phase = now["obs"], flight["phase"]
        if phase == "holding":
            if obs["t"] < flight["until"] - 1:
                return command(obs["seq"], min(600.0, flight["until"] - obs["t"]), mode=0, warp=100)
            if reached(obs):
                over(True, "orbit one revolution after braking", obs)
            else:
                repair(obs, f"One revolution later: {shape(obs)}.")
            obs, phase = now["obs"], flight["phase"]
        if phase == "coast":
            if obs["tgt_alt_km"] <= 0:
                over(False, "hit the Moon", obs)
            elif obs["t"] - flight["left_at"] > 8 * 86400:
                over(False, "never came near the Moon", obs)
            elif obs["tgt_dist_km"] > 30000:
                if obs["t"] - flight["checked"] >= 6 * 3600:        # reassess: where will the ship really pass?
                    flight["checked"] = obs["t"]
                    miss = forecast_pass(obs)["height_m"] / 1000.0
                    say({"reassess": f"now passes {miss:.0f} km from the Moon's surface"})
                    if outside(miss, PASS_KM) and flight["fixes"] < 5:
                        flight["fixes"] += 1
                        man = plan("correction", moon.state_of(obs), obs["t"], obs["fuel_kg"],
                                   why=f"The ship will now pass {miss:.0f} km from the Moon's surface.")
                        if man:
                            take(man)
                if flight["phase"] == "coast":
                    obs = now["obs"]
                    span = (obs["tgt_dist_km"] - 30000) / max(0.1, obs["tgt_speed"] / 1000.0)
                    return command(obs["seq"], max(60.0, min(3600.0, 0.5 * span)), mode=0, warp=1000)
            else:
                ahead = flight.get("braking_ahead")
                man = plan("braking", moon.state_of(obs), obs["t"], obs["fuel_kg"],
                           why=f"Rehearsed before leaving: {ahead}." if ahead else "")
                if man:
                    take(man)
                else:
                    repair(obs, "No braking burn found.")
            obs, phase = now["obs"], flight["phase"]
        if phase == "start":
            flight.update(burns=[], man=None, fixes=0, checked=0.0)
            flight.pop("braking_ahead", None)
            send(restore_line(obs, PARK_LEAD), "restore.txt")
            flight["phase"], flight["attempt"] = "restoring", obs["attempt"]
            return command(obs["seq"], 0.2)
        if phase == "restoring":
            if obs["attempt"] == flight["attempt"]:
                return command(obs["seq"], 0.2)
            flight["attempt"] = obs["attempt"]
            man = plan("departure", moon.state_of(obs), obs["t"], obs["fuel_kg"])
            if not man:
                flight["phase"] = "start"
                return command(now["seq"], 0.2)
            flight["braking_ahead"] = man.get("braking_ahead")
            take(man)
            obs, phase = now["obs"], flight["phase"]
        if phase == "wait":
            man, left = flight["man"], flight["man"]["start_t"] - obs["t"]
            mode = moon.MODES[man["direction"]]
            if left > 900:
                return command(obs["seq"], min(3600.0, 0.5 * left), mode=0, warp=100)
            if left > 130:
                return command(obs["seq"], min(600.0, left - 120), mode=0, warp=10)
            if left > 0.02:                                     # turn the ship with the autopilot
                return command(obs["seq"], max(0.02, min(left, 30.0)), mode=mode)
            about_moon = obs["tgt_dist_km"] < 60000
            seconds = moon.burn(compute, moon.state_of(obs), man["dv"], obs["fuel_kg"], man["direction"],
                                about_moon)[1]["seconds"]
            flight["phase"] = "burning"
            flight.setdefault("left_at", obs["t"])
            if man["kind"] == "departure":
                flight["left_at"] = obs["t"]
            return command(obs["seq"], seconds, main=1, mode=mode)
        return command(obs["seq"], 0.2)

    while time.time() < deadline and stats["in_a_row"] < wanted:
        obs = read()
        send(step(now["obs"] if obs["seq"] != now["seq"] else obs))

    crew.ingest()
    stats["mastered"] = stats["in_a_row"] >= wanted
    stats["osg_notes_total"] = crew.osg.ask({"op": "notes", "limit": 1})["total"]
    rows = {}
    if examples_file.exists():
        rows = {json.dumps(r["state"]): r for r in map(json.loads, examples_file.read_text().splitlines())}
    rows.update({json.dumps(r["state"]): r for r in mind.examples})
    examples_file.write_text("".join(json.dumps(r) + "\n" for r in list(rows.values())[-400:]))
    (crew.out / "summary.json").write_text(json.dumps(stats, indent=1))
    say(stats)
    if len(rows) >= 20:                                 # System 1 learns from what its choices led to
        batch = crew.out / "train.jsonl"
        batch.write_text("".join(json.dumps(r) + "\n" for r in list(rows.values())[-120:]))
        began = time.time()
        with open(crew.out / "training.log", "a") as log:
            code = subprocess.run([sys.executable, str(Path(__file__).parent / "learn_laya.py"), str(batch),
                                   str(crew.out / "laya_trained"), str(heads)], stdout=log, stderr=log).returncode
        crew.record("system1", "training", "harness", {"examples": len(rows)}, {"code": code},
                    round(time.time() - began))


if __name__ == "__main__":
    main()
