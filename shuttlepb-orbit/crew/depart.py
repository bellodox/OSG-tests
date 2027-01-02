#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew flies from an Earth parking orbit into orbit around the Moon and chooses every burn itself: its
direction, when it starts and how hard it is.

Four kinds of burn: departure, correction (on the way, when a new forecast says the ship will miss), braking, and
trim (in orbit round the Moon). Each is rehearsed before it is flown, several at once, every number computed by OSG
Compute (`osg_flight`). A departure counts only if a braking burn is found for it. System 1 searches: it recalls from
OSG which burns reached the goal in the most similar situations, picks the next changes from the moves OSG holds, and
learns from what they gave. System 2 (Granite) is asked only when there is nothing to start from, there is no gain, or
System 1 asks. System 0 (here and in the plugin) waits, turns the ship and burns. Flights are flown one after another;
each leaves a lesson, its burns and its path in OSG Multi. The rules (goal, vehicle, kinds, moves, limits) are read
from OSG."""
import argparse, json, math, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import moon


def unit(a):
    n = math.sqrt(sum(x * x for x in a))
    return [x / n for x in a]


def cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


# ---- placing the ship at the start of a flight (the task, not the crew's flying) ----
def restore_line(obs, ahead, start=None):
    """A circular orbit in the Moon's own orbital plane with the Moon `ahead` degrees ahead, as a restore command."""
    start = start or json.loads((Path(__file__).parent / "rules.json").read_text(encoding="utf-8"))["start"]
    n, x = unit(cross(obs["tgt_r"], obs["tgt_v"])), unit(obs["tgt_r"])
    y, a = cross(n, x), math.radians(-ahead)
    out = [math.cos(a) * x[i] + math.sin(a) * y[i] for i in range(3)]
    radius = moon.EARTH_RADIUS + start["height_m"]
    speed, forward = math.sqrt(moon.GM_EARTH / radius), cross(n, out)
    return " ".join(str(v) for v in (obs["seq"], 2, 0.0, *(radius * c for c in out), *(speed * c for c in forward),
                                     start["fuel_kg"]))


def command(seq, seconds, main=0, mode=3, warp=1, hover=0, rcs=(0, 0, 0), live=2):
    # seq, pitch x2, ramp, heading, main, hover, max s, until alt/ap/pe, max pressure, min climb, autopilot, bank,
    # RCS x3, until apoapsis time, live, time acceleration
    return (f"{seq} 0 0 1 90 {main} {hover} {max(0.01, seconds):.3f} 0 0 0 0 -100000 {mode} 0 "
            f"{rcs[0]} {rcs[1]} {rcs[2]} 0 {live} {warp}")


def outside(value, limits):
    return max(0.0, limits[0] - value, value - limits[1])


def orbit_error(low_km, peak_km, ecc, left_over, limits):
    """0 for the goal's orbit; otherwise how far off, and far larger while the Moon does not hold the ship."""
    if ecc >= 1:
        return 1e6 + left_over
    return min(9e5, max(0.0, limits[0] - low_km) + max(0.0, peak_km - limits[1]))


def spot(v):
    return (v[0], round(v[1], 4), round(v[2], 4))


def main():
    from harness import Computers, Memory, Record, Simulator, http_json
    from agent import System1, System2

    ap = argparse.ArgumentParser()
    for name in ("io", "out", "data", "multi", "compute", "run"):
        ap.add_argument("--" + name, required=True)
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--llm", default="http://127.0.0.1:8080")
    a = ap.parse_args()
    out, data = Path(a.out), Path(a.data)
    out.mkdir(parents=True, exist_ok=True)
    (data / "compute").mkdir(parents=True, exist_ok=True)

    record = Record(out / "calls.jsonl")

    def log(entry):
        with open(out / "crew.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def say(entry):
        print(json.dumps(entry), flush=True)
        log(entry)

    memory = Memory(a.multi, data, record, a.run)
    R = memory.rules()
    moon.use(R)
    memory.seed(R["guide"])
    goal, KINDS, LIMIT, T, S = R["goal"], R["kinds"], R["limits"], R["timing"], R["scales"]
    horizon = T["forecast_days"] * 86400.0
    together = LIMIT["together"]
    compute = Computers(Path(a.compute), data / "compute" / "shared.sqlite", together, record)
    pool = ThreadPoolExecutor(together)
    mind = System1(data, out, record, log, LIMIT["train_after"])
    sim = Simulator(a.io)
    stats = {"flights": 0, "departure": 0, "correction": 0, "braking": 0, "trim": 0, "orbits": 0, "in_a_row": 0,
             "best_in_a_row": 0, "rehearsals": 0, "memory": 0, "granite": 0, "laya": 0, "reflex": 0, "trainings": 0}
    helped = {k: {} for k in KINDS}                     # change -> [rehearsed, better], from all runs
    for r in memory.recall("rehearsals", 10 ** 6):
        for name, (tried_n, better_n) in r.get("helped", {}).items():
            c = helped[r["burn"]].setdefault(name, [0, 0])
            c[0], c[1] = c[0] + tried_n, c[1] + better_n
    deadline = time.time() + a.minutes * 60

    def fly_by_hand(c):
        """The commander's own hands on the controls."""
        sim.send(command(sim.seq, min(600.0, max(0.1, float(c.get("seconds", 1)))), main=float(c.get("main", 0)),
                         mode=int(c.get("mode", 0)), hover=float(c.get("hover", 0)),
                         rcs=tuple(float(c.get(k, 0)) for k in ("rcs_forward", "rcs_up", "rcs_right"))))
        return sim.read()

    commander = System2(a.llm, memory, compute, record, log, R, fly_by_hand, say)
    http_json(a.llm + "/v1/chat/completions", {"messages": [{"role": "system", "content": commander.system},
              {"role": "user", "content": "Reply OK."}], "max_tokens": 4, "cache_prompt": True}, 900)

    def flown(kind):
        return [g for g in memory.recall(kind + "_flown", 10 ** 6) if isinstance(g, dict) and "direction" in g]

    def burn_of(g, kind):
        return (g["direction"], g[KINDS[kind]["x"]], g["dv"])

    def limited(kind, v):
        k = KINDS[kind]
        return (v[0], *(min(k["high"][i], max(k["low"][i], v[i + 1])) for i in (0, 1)))

    def ask_commander(kind, why, read):
        k = KINDS[kind]
        answer = commander.command(
            f"{why} Choose the {kind} burn: {k['means']}; x from {k['low'][0]:g} to {k['high'][0]:g}, dv from "
            f"{k['low'][1]:g} to {k['high'][1]:g}. System 1 read this in OSG memory: {json.dumps(read)[:900]}", sim.obs)
        return limited(kind, answer) if answer and answer[0] in moon.MODES else None

    def situation(kind, state, fuel):
        """What a burn is chosen in, as OSG Compute gives it: used to find similar cases in OSG Multi."""
        if kind == "departure":
            return [moon.orbit(compute, state)["distance_m"] / S["distance_m"], moon.angle(compute, state)[0] / 360,
                    fuel / S["fuel_kg"]]
        best = moon.coast(compute, state, horizon, stop_past_moon=True)[1]
        return [max(0.0, best["height_m"]) / S["pass_height_m"], best["speed_m_s"] / S["pass_speed_m_s"],
                fuel / S["fuel_kg"]]

    # ---- rehearsal ----
    def rehearsal(kind, state, t, fuel):
        """A function: burn -> what OSG Compute says comes of it. Safe to call several at once."""
        at = moon.ahead(compute, state)
        angle, period = moon.angle(compute, state) if kind == "departure" else (None, None)
        closest = (moon.coast(compute, state, horizon, stop_past_moon=True)[1]["in_s"]
                   if kind == "braking" else None)

        def run(v):
            direction, x, dv = v
            if kind == "departure":
                wait = (angle - x) % 360 / 360 * period
                wait += period if wait < 2 * T["min_wait_s"] else 0
            else:
                wait = closest - x if kind == "braking" else x
            if wait < T["ready_s" if kind == "braking" else "min_wait_s"]:
                return {"score": 2e6 + x, "text": "too early to get ready", "start": t}
            before = at(wait)
            near = math.dist(before[0:3], before[6:9]) < T["near_moon_km"] * 1000
            after, burnt = moon.burn(compute, before, dv, fuel, direction, kind in ("braking", "trim") or near)
            if kind in ("departure", "correction"):
                best = moon.coast(compute, after, horizon, stop_past_moon=True)[1]
                miss = best["height_m"] / 1000
                return {"score": outside(miss, goal["rehearsed_pass_km"]), "start": t + wait,
                        "text": f"passes {miss:.0f} km from the Moon's surface", "after": after,
                        "after_t": t + wait + burnt["seconds"], "fuel": burnt["fuel_kg"]}
            o = moon.orbit(compute, after)
            peak = (o["peak_m"] or 0) / 1000
            return {"score": orbit_error(o["low_m"] / 1000, peak, o["ecc"], o["excess_m_s"], goal["rehearsed_orbit_km"]),
                    "start": t + wait, "text": f"orbit {o['low_m'] / 1000:.0f} by {peak:.0f} km" if o["ecc"] < 1
                    else f"flies past, {o['excess_m_s']:.0f} m/s too fast to stay"}
        return run

    def proposals(kind, best, last, tried, repeat, scale, may_ask, found):
        """System 1: the next burns to rehearse, from the moves OSG holds. Returns [(burn, by, change, size, asked)]."""
        k, batch = KINDS[kind], []
        while True:
            open_ = {}
            for name, move in R["moves"].items():
                sizes = {}
                for size, factor in R["sizes"].items():
                    x, dv = (best[i + 1] + move[i] * k["unit"][i] * factor * scale for i in (0, 1))
                    x = x % 360 if kind == "departure" else x
                    v = (best[0], x, dv)
                    if all(k["low"][i] <= v[i + 1] <= k["high"][i] for i in (0, 1)) and spot(v) not in tried:
                        sizes[size] = v
                if sizes:
                    open_[name] = sizes
            for d in moon.MODES:
                if d != best[0] and spot((d, best[1], best[2])) not in tried:
                    open_["point " + d] = {"same": (d, best[1], best[2])}
            if len(open_) >= 2:
                break
            scale = scale / 3 if scale > 1e-3 else 3.0          # all tried nearby: finer, then wider
        if repeat and repeat[1] in open_.get(repeat[0], {}):
            batch.append((open_[repeat[0]].pop(repeat[1]), "reflex", repeat[0], repeat[1], None))
            if not open_[repeat[0]]:
                del open_[repeat[0]]
        options = {o: "tried {} better {}".format(*helped[kind].get(o, (0, 0))) for o in open_}
        if may_ask:
            options["ask the commander"] = "System 2 thinks it over with its tools: slow"
        changes, q = mind.pick(f"{kind} burn. Best: {found}. Last: {last}. Which change next?", options,
                               together - len(batch))
        for change in changes:
            if change == "ask the commander":
                batch.append((None, "granite", "", "", [(q, change)]))
                continue
            size, asked = next(iter(open_[change])), [(q, change)]
            if len(open_[change]) > 1:
                (size,), how = mind.pick(f"{kind} burn. How big a step {change}? Best: {found}.",
                                         dict.fromkeys(open_[change], change))
                asked.append((how, size))
            batch.append((open_[change][size], "laya", change, size, asked))
        return batch

    def spread(kind, tried):
        """Nothing is known and the commander gave nothing: System 1 picks from evenly spread burns."""
        k = KINDS[kind]
        n = R["spread_points"]
        grid = [(d, *(k["low"][m] + (k["high"][m] - k["low"][m]) * i / (n + 1) for m, i in enumerate((i, j))))
                for d in moon.MODES for i in range(1, n + 1) for j in range(1, n + 1)]
        fresh = [v for v in grid if spot(v) not in tried]
        sample = fresh[len(tried) % 7::7][:8] or fresh[:8]
        names = {f"{d} x={x:.0f} dv={dv:.0f}": (d, x, dv) for d, x, dv in sample}
        chosen, _ = mind.pick(f"{kind} burn with nothing known. Which to try?", dict.fromkeys(names, "untried"), together)
        return [(names[n], "laya", "", "", None) for n in chosen]

    def plan(kind, state, t, fuel, ahead=False, why=""):
        """The crew rehearses until a burn reaches the goal. Returns it with the time to start it, or None."""
        began = time.time()
        run, sit = rehearsal(kind, state, t, fuel), situation(kind, state, fuel)
        tried, best, repeat, scale, dry, counts, cases = set(), None, None, 1.0, 0, {}, []
        last, count, asked, done = "", 0, False, False
        # System 1 recalls: burns that reached the goal in the most similar situations, and what else to read.
        records = flown(kind)
        failed = {spot(burn_of(g, kind)) for g in records if not g["ok"]}
        near = memory.ask({"op": "nearest", "burn": kind, "sit": sit, "n": 12}).get("items", [])
        known = [(c["direction"], c["x"], c["dv"]) for c in near if c["score"] == 0]
        known += [burn_of(g, kind) for g in reversed(records) if g["ok"]]
        known = list({spot(v): limited(kind, v) for v in known if spot(v) not in failed}.values())
        (what,), _ = mind.pick(f"{kind} burn to plan. Which OSG memory helps most?", R["memory"])
        read = memory.recall(what, 2) + memory.recall("lesson", 2)
        while not done and time.time() < deadline:
            if count >= LIMIT[kind]:
                if kind == "braking" and not ahead and best:        # the Moon will not wait: fly the best found
                    break
                return None
            batch, known = [(v, "memory", "", "", None) for v in known[:together]], known[together:]
            if not batch and not ahead and (best is None or dry >= LIMIT["stuck"]):
                why_now = why or ("Nothing in memory to start from." if best is None else
                                  f"{LIMIT['stuck']} rehearsals brought no gain. Best: {best[3]} with {best[1]}.")
                v, dry = ask_commander(kind, why_now, read), 0
                batch = [(v, "granite", "", "", None)] if v else []
            if not batch and best is not None:
                may_ask = dry >= LIMIT["ask_after"] and not asked and not ahead
                batch = proposals(kind, best[1], last, tried, repeat, scale, may_ask, best[3])
                for i, (v, who, change, size, q) in enumerate(batch):
                    if v is None:                                   # System 1 escalates
                        asked = True
                        v = ask_commander(kind, f"System 1 escalates. Best: {best[3]} with {best[1]}.", read)
                        batch[i] = (v, who, change, size, q)
                batch = [b for b in batch if b[0] is not None]
            if not batch:
                batch = spread(kind, tried)
            if not batch:
                return None
            results = list(pool.map(lambda b: run(b[0]), batch))
            good = {}                                       # question put to System 1 -> what its picks gave
            for (v, who, change, size, q), res in zip(batch, results):
                tried.add(spot(v))
                count += 1
                score, text, braking = res["score"], res["text"], None
                if kind == "departure" and score == 0:      # it would do: now the braking that follows it
                    braking = plan("braking", res["after"], res["after_t"], res["fuel"], ahead=True)
                    if not braking:
                        score, text = 200.0, text + ", no braking found"
                better = best is None or score < best[0]
                for question, choice in q or ():
                    entry = good.setdefault(question["a"]["instructions"], (question, {}))[1]
                    entry[choice] = entry.get(choice, False) or better
                if change:
                    for table in (helped[kind], counts):
                        c = table.setdefault(change, [0, 0])
                        c[0], c[1] = c[0] + 1, c[1] + better
                repeat = (change, size) if better and change else None if better else repeat
                dry, last = 0 if better else dry + 1, text
                if better:
                    best, scale = (score, v, res["start"], text, braking), 1.0
                stats[who] += 1
                stats["rehearsals"] += 1
                cases.append({"direction": v[0], "x": v[1], "dv": v[2], "score": round(score, 3), "text": text, "by": who})
                say({"rehearsal": kind, "direction": v[0], KINDS[kind]["x"]: round(v[1], 3), "dv": round(v[2], 3),
                     "by": who, "change": change, "size": size, "result": text, "better": int(better)})
                if score == 0:
                    done = True
                    break
            for question, picks in good.values():
                mind.learned(question, picks)
            mind.train()                                    # System 1 learns while the crew goes on
        if best is None:
            return None
        v = best[1]
        memory.note("pilot", "cases", json.dumps({"burn": kind, "sit": [round(s, 4) for s in sit], "run": a.run,
                    "cases": sorted(cases, key=lambda c: c["score"])[:10]}, separators=(",", ":")))
        memory.note("pilot", "rehearsals", json.dumps({"burn": kind, "direction": v[0], "x": v[1], "dv": v[2],
                    "rehearsed": best[3], "ahead": ahead, "count": count, "helped": counts, "run": a.run,
                    "seconds": round(time.time() - began, 1)}))
        made = {"kind": kind, "direction": v[0], KINDS[kind]["x"]: v[1], "dv": v[2], "start_t": best[2],
                "rehearsed": best[3]}
        if best[4]:
            made["braking_ahead"] = best[4]
        return made

    # ---- flying: one simulator, one flight after another ----
    flight = {"attempt": None, "phase": "start", "burns": [], "man": None, "checked": 0.0, "until": 0.0,
              "fixes": 0, "left_at": 0.0}

    def learn(ok, result, more):
        man = flight["man"]
        done = {**{k: v for k, v in man.items() if k != "braking_ahead"}, "ok": ok, "result": result, "run": a.run, **more}
        flight["burns"].append(done)
        memory.note("pilot", man["kind"] + "_flown", json.dumps(done), "success" if ok else "failure")
        stats[man["kind"]] += 1
        say({man["kind"]: done})

    def over(ok, why):
        """The flight has ended. What it taught is stored for the next one, whether it reached the goal or not."""
        obs = sim.obs
        sim.store_path(memory)
        stats["flights"] += 1
        stats["orbits"] += int(ok)
        stats["in_a_row"] = stats["in_a_row"] + 1 if ok else 0
        stats["best_in_a_row"] = max(stats["best_in_a_row"], stats["in_a_row"])
        burns = "; ".join(f"{b['kind']} {b['direction']} {KINDS[b['kind']]['x']} {b[KINDS[b['kind']]['x']]:.1f} "
                          f"dv {b['dv']:.1f} gave: {b['result']}" for b in flight["burns"])
        memory.note("pilot", "lesson", f"Moon crossing {'succeeded' if ok else 'FAILED'}: {why}. Moon "
                    f"{obs['tgt_dist_km']:.0f} km from the ship at the end. Burns: {burns or 'none flown'}.",
                    "success" if ok else "failure", "ShuttlePB Earth orbit to Moon orbit")
        done = {"orbit": ok, "why": why, "burns": flight["burns"], "in_a_row": stats["in_a_row"],
                "pe_km": obs.get("tgt_pe_km"), "ap_km": obs.get("tgt_ap_km"), "run": a.run}
        memory.note("pilot", "crossing2", json.dumps(done), "success" if ok else "failure")
        say({"flight": done})
        with open(out / "keep_attempts.txt", "a") as f:     # keep this flight's replay
            f.write(f"{flight['attempt']}\n")
        flight["phase"] = "start"

    def take(man):
        flight["man"], flight["phase"] = man, "wait"

    def repair(why):
        """The orbit is not the goal's: rehearse a trim from where the ship really is."""
        obs = sim.obs
        if flight["fixes"] < LIMIT["repairs"] and obs["fuel_kg"] > 5:
            flight["fixes"] += 1
            man = plan("trim", moon.state_of(obs), obs["t"], obs["fuel_kg"], why=why)
            if man:
                return take(man)
        over(False, why)

    def shape(obs):
        return (f"orbit {obs['tgt_pe_km']:.0f} by {obs['tgt_ap_km']:.0f} km" if obs["tgt_ecc"] < 1
                else f"flew past at {obs['tgt_speed']:.0f} m/s")

    def reached(obs):
        return orbit_error(obs["tgt_pe_km"], obs["tgt_ap_km"], obs["tgt_ecc"], obs["tgt_speed"], goal["orbit_km"]) == 0

    def forecast_miss(obs):
        best = moon.coast(compute, moon.state_of(obs), horizon, stop_past_moon=True)[1]
        return best["height_m"] / 1000.0, best

    def evaluate():
        """What the burn just flown really did, by the instruments and a fresh forecast."""
        kind, obs = flight["man"]["kind"], sim.obs
        if kind in ("departure", "correction"):
            miss, best = forecast_miss(obs)
            learn(not outside(miss, goal["pass_km"]), f"passes {miss:.0f} km from the Moon's surface",
                  {"miss_km": round(miss, 1), "pass_in_h": round(best["in_s"] / 3600, 2),
                   "speed_past_m_s": round(best["speed_m_s"])})
            flight["phase"], flight["checked"] = "coast", 0.0       # a miss is seen and corrected from here
            return
        learn(reached(obs), shape(obs), {"pe_km": obs["tgt_pe_km"], "ap_km": obs["tgt_ap_km"], "ecc": obs["tgt_ecc"]})
        if reached(obs):                                            # it must still be there one revolution later
            axis = moon.MOON_RADIUS + 500.0 * (obs["tgt_pe_km"] + obs["tgt_ap_km"])
            flight["phase"], flight["until"] = "holding", obs["t"] + 2 * math.pi * math.sqrt(axis ** 3 / moon.GM_MOON)
        else:
            repair(f"After {kind}: {shape(obs)}.")

    def step():
        """System 0: the next command for the ship, and the decisions that are due."""
        obs, phase = sim.obs, flight["phase"]
        if phase not in ("start", "restoring") and obs["attempt"] != flight["attempt"]:
            over(False, "the simulator restarted the flight: " + obs.get("restart", ""))
        if flight["phase"] == "burning" and obs.get("event") == "heartbeat":
            evaluate()
        obs = sim.obs
        if flight["phase"] == "holding":
            if obs["t"] < flight["until"] - 1:
                return command(sim.seq, min(600.0, flight["until"] - obs["t"]), mode=0, warp=100)
            if reached(obs):
                over(True, "orbit one revolution after braking")
            else:
                repair(f"One revolution later: {shape(obs)}.")
        obs = sim.obs
        if flight["phase"] == "coast":
            if obs["tgt_alt_km"] <= 0:
                over(False, "hit the Moon")
            elif obs["t"] - flight["left_at"] > T["lost_days"] * 86400:
                over(False, "never came near the Moon")
            elif obs["tgt_dist_km"] > T["braking_zone_km"]:
                if obs["t"] - flight["checked"] >= T["reassess_h"] * 3600:        # reassess: where will the ship really pass?
                    flight["checked"] = obs["t"]
                    miss = forecast_miss(obs)[0]
                    say({"reassess": f"now passes {miss:.0f} km from the Moon's surface"})
                    if outside(miss, goal["pass_km"]) and flight["fixes"] < LIMIT["repairs"]:
                        flight["fixes"] += 1
                        man = plan("correction", moon.state_of(obs), obs["t"], obs["fuel_kg"],
                                   why=f"The ship will now pass {miss:.0f} km from the Moon's surface.")
                        if man:
                            take(man)
                if flight["phase"] == "coast":
                    obs = sim.obs
                    span = (obs["tgt_dist_km"] - T["braking_zone_km"]) / max(0.1, obs["tgt_speed"] / 1000.0)
                    return command(sim.seq, max(60.0, min(3600.0, 0.5 * span)), mode=0, warp=1000)
            else:
                before = flight.get("braking_ahead")
                man = plan("braking", moon.state_of(obs), obs["t"], obs["fuel_kg"],
                           why=f"Rehearsed before leaving: {before}." if before else "")
                if man:
                    take(man)
                else:
                    repair("No braking burn found.")
        obs = sim.obs
        if flight["phase"] == "start":
            flight.update(burns=[], man=None, fixes=0, checked=0.0, braking_ahead=None)
            sim.send(restore_line(obs, R["start"]["moon_ahead_deg"], R["start"]), "restore.txt")
            flight["phase"], flight["attempt"] = "restoring", obs["attempt"]
            return command(sim.seq, 0.2)
        if flight["phase"] == "restoring":
            if obs["attempt"] == flight["attempt"]:
                return command(sim.seq, 0.2)
            flight["attempt"] = obs["attempt"]
            man = plan("departure", moon.state_of(obs), obs["t"], obs["fuel_kg"])
            if not man:
                flight["phase"] = "start"
                return command(sim.seq, 0.2)
            flight["braking_ahead"] = man.get("braking_ahead")
            take(man)
        obs = sim.obs
        if flight["phase"] == "wait":
            man, left = flight["man"], flight["man"]["start_t"] - obs["t"]
            mode = moon.MODES[man["direction"]]
            if left > T["warp_100_above_s"]:
                return command(sim.seq, min(3600.0, 0.5 * left), mode=0, warp=100)
            if left > T["warp_10_above_s"]:
                return command(sim.seq, min(600.0, left - T["warp_10_above_s"] + 10), mode=0, warp=10)
            if left > 0.02:                                     # turn the ship with the autopilot
                return command(sim.seq, max(0.02, min(left, 30.0)), mode=mode)
            seconds = moon.burn(compute, moon.state_of(obs), man["dv"], obs["fuel_kg"], man["direction"],
                                obs["tgt_dist_km"] < T["near_moon_km"])[1]["seconds"]
            flight["phase"] = "burning"
            if man["kind"] == "departure":
                flight["left_at"] = obs["t"]
            return command(sim.seq, seconds, main=1, mode=mode)
        return command(sim.seq, 0.2)

    while time.time() < deadline and stats["in_a_row"] < goal["in_a_row"]:
        sim.read()
        sim.send(step())

    sim.store_path(memory)
    mind.train(wait=True)                                   # a training still running is finished and kept
    mind.save()
    stats["trainings"] = mind.trainings
    stats["granite_calls"] = commander.calls
    stats["mastered"] = stats["in_a_row"] >= goal["in_a_row"]
    stats["osg_notes_total"] = memory.ask({"op": "notes", "limit": 1})["total"]
    (out / "summary.json").write_text(json.dumps(stats, indent=1))
    say(stats)


if __name__ == "__main__":
    main()
