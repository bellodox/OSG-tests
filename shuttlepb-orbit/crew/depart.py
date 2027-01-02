#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew flies from an Earth parking orbit into orbit around the Moon and chooses every burn itself: its
direction, when it starts and how hard it is.

Four kinds of burn: departure, correction (on the way, when a new forecast says the ship will miss), braking, and
trim (in orbit round the Moon). Each is rehearsed before it is flown, several at once, every number computed by OSG
Compute (`osg_mission`). A departure counts only if a braking burn is found for it. System 1 searches: it recalls from
OSG which burns reached the goal in the most similar situations, picks the next changes from the moves OSG holds, and
learns from what they gave. System 2 (Granite) is asked only when there is nothing to start from, there is no gain, or
System 1 asks. System 0 (here and in the plugin) waits, turns the ship and burns. Flights are flown one after another;
each leaves a lesson, its burns and its path in OSG Multi. The rules (goal, vehicle, kinds, moves, limits) are read
from OSG."""
import argparse, json, os, threading, time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

import moon
import planning


# ---- placing the ship at the start of a flight (the task, not the crew's flying) ----
def restore_line(obs, ahead, place, start=None):
    """A circular orbit in the Moon's own orbital plane with the Moon `ahead` degrees ahead, as a restore command.
    place: OSG Compute's calculation of it."""
    start = start or json.loads((Path(__file__).parent / "rules.json").read_text(encoding="utf-8"))["start"]
    at = place({"tgt_r": obs["tgt_r"], "tgt_v": obs["tgt_v"], "ahead_deg": ahead, "gm": moon.GM_EARTH,
                "radius_m": moon.EARTH_RADIUS + start["height_m"]})
    return " ".join(str(v) for v in (obs["seq"], 2, 0.0, *at["r"], *at["v"], start["fuel_kg"]))


def command(seq, seconds, main=0, mode=3, warp=1, hover=0, rcs=(0, 0, 0), live=2):
    # seq, pitch x2, ramp, heading, main, hover, max s, until alt/ap/pe, max pressure, min climb, autopilot, bank,
    # RCS x3, until apoapsis time, live, time acceleration
    return (f"{seq} 0 0 1 90 {main} {hover} {max(0.01, seconds):.3f} 0 0 0 0 -100000 {mode} 0 "
            f"{rcs[0]} {rcs[1]} {rcs[2]} 0 {live} {warp}")


def step_now(steps, at, since, t, facts):
    """The plan's step in force: (number, since when) from step `at`. A step whose 'until' already holds is over."""
    while at < len(steps) and planning.met(steps[at], facts, t - since):
        at, since = at + 1, t
    return at, since


def after_burn(steps, at, kind):
    """The step after a burn of this kind has been flown."""
    return next((j + 1 for j in range(at, len(steps)) if steps[j]["action"] == kind), at)


def piece(left):
    """How long the next piece of a burn is. The last one is never under 2 s: the plugin's shortest command is 0.2 s."""
    return left if left <= 12.0 else 10.0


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
    memory.seed(R)
    learned = os.environ.get("ORBIT_LEARNED_ONLY") == "1"   # no System 2, no blind search: what OSG holds, adapted by System 1
    SC = R["score"]
    goal, KINDS, LIMIT, T, S = R["goal"], R["kinds"], R["limits"], R["timing"], R["scales"]
    horizon = T["forecast_days"] * 86400.0
    together = LIMIT["together"]
    compute = Computers(Path(a.compute), data / "compute" / "shared.sqlite", together, record)
    pool = ThreadPoolExecutor(together)
    thinker = ThreadPoolExecutor(1)                     # System 2 thinks beside System 1
    helper = ThreadPoolExecutor(1)                      # the crew prepares while the ship coasts
    preparing, enough = [None], threading.Event()
    mind = System1(data, memory, out, record, log, LIMIT["train_after"])
    sim = Simulator(a.io)
    stats = {"flights": 0, "departure": 0, "correction": 0, "braking": 0, "trim": 0, "orbits": 0, "in_a_row": 0,
             "best_in_a_row": 0, "rehearsals": 0, "memory": 0, "granite": 0, "laya": 0, "reflex": 0, "trainings": 0, "flight_times": []}
    helped = {k: {} for k in KINDS}                     # change -> [rehearsed, better], from all runs
    for r in memory.recall("rehearsals", 10 ** 6):
        counts = r.get("helped", {})                    # the first runs put them under the burn's name
        for name, (tried_n, better_n) in counts.get(r["burn"], counts).items():
            c = helped.setdefault(r["burn"], {}).setdefault(name, [0, 0])
            c[0], c[1] = c[0] + tried_n, c[1] + better_n
    stats["learned_only"] = learned                     # with this, runs on old and empty memory can be set side by side
    stats["memory_at_start"] = {"flown_burns": sum(len(memory.recall(k + "_flown", 10 ** 6)) for k in KINDS),
                                "case_records": len(memory.recall("cases", 10 ** 6))}
    deadline = time.time() + a.minutes * 60

    moved = [False]                                     # System 2 has used the controls since the last look

    def fly_by_hand(c):
        """The commander's own hands on the controls."""
        moved[0] = True
        sim.send(command(sim.seq, min(600.0, max(0.1, float(c.get("seconds", 1)))), main=float(c.get("main", 0)),
                         mode=int(c.get("mode", 0)), hover=float(c.get("hover", 0)),
                         rcs=tuple(float(c.get(k, 0)) for k in ("rcs_forward", "rcs_up", "rcs_right")), live=0))
        obs = sim.read()
        look()
        return obs

    commander = System2(a.llm, memory, compute, record, log, R, fly_by_hand, say)
    http_json(a.llm + "/v1/chat/completions", {"messages": [{"role": "system", "content": commander.system},
              {"role": "user", "content": "Reply OK."}], "max_tokens": 4, "cache_prompt": True}, 900)

    def flown(kind):
        first = KINDS[kind].get("first_direction")          # the first runs recorded none: it was fixed by the code
        return [{"direction": first, **g} for g in memory.recall(kind + "_flown", 10 ** 6)
                if isinstance(g, dict) and (first or "direction" in g)]

    def earlier(kind):
        """Trials the first Moon crew stored (departure2, braking2): no direction (the code fixed it) and no situation,
        so they are only starting points, rehearsed again before they count. Best first."""
        x, direction = KINDS[kind]["x"], KINDS[kind].get("first_direction")
        rows = memory.recall(kind + "2", 10 ** 6) if direction else []
        rows = [g for g in rows if isinstance(g, dict) and x in g and "dv" in g and g.get("score", 3e6) < 2 * SC["not_held"]]
        return [(direction, g[x], g["dv"]) for g in sorted(rows, key=lambda g: g["score"])]

    older = {k: earlier(k) for k in KINDS}              # read once: these records no longer change

    def burn_of(g, kind):
        return (g["direction"], g[KINDS[kind]["x"]], g["dv"])

    def limited(kind, v):
        k = KINDS[kind]
        return (v[0], *(min(k["high"][i], max(k["low"][i], v[i + 1])) for i in (0, 1)))

    held_s = [0.0]                                      # time System 2 took with the simulator held

    def look():
        """The last instruments of the flight under way: after a restart the simulator shows the next one's."""
        if sim.obs["attempt"] == flight["attempt"]:
            flight["last"] = sim.obs

    def sums(op, values):
        return moon.mission(compute, op, values=values)

    def clock(running):
        """The simulator runs on while System 1 thinks (True) and is held while System 2 thinks (False). Either way
        the instruments are read afresh."""
        sim.catch_up()
        sim.send(command(sim.seq, 0.02, mode=0, live=2 if running else 0))
        sim.read()
        look()

    def plan_step():
        """The plan's step now, or None: burns flown and steps whose 'until' holds are behind."""
        steps = planner.steps
        for burn in flight["burns"][flight["plan_burns"]:]:
            flight["plan_at"] = after_burn(steps, flight["plan_at"], burn["kind"])
            flight["plan_since"] = sim.obs["t"]
        flight["plan_burns"] = len(flight["burns"])
        if flight["facts"]:
            flight["plan_at"], flight["plan_since"] = step_now(steps, flight["plan_at"],
                                                               flight["plan_since"], sim.obs["t"], flight["facts"])
        at = flight["plan_at"]
        return (at, steps[at]) if at < len(steps) else None

    def plan_line():
        at = plan_step()
        return f" {planning.said(at[1], at[0] + 1, len(planner.steps))}" if at else ""

    def ask_commander(kind, why, facts, best):
        """System 1 asks over the radio; System 2 thinks on its own thread, the simulator held; System 1 goes on
        rehearsing meanwhile."""
        clock(False)
        tried = (best[1][0], f"{best[1][1]:.3f}", f"{best[1][2]:.3f}") if best else ("-", "-", "-")
        asked = memory.say("system1", "ask", [kind, why, *(f"{facts[x]:.0f}" for x in
                           ("tgt_dist_km", "pass_km", "capture_m_s", "fuel_kg")), *tried])
        obs = sim.obs
        commander.quit.clear()

        def think():
            began = time.time()
            try:
                call = [m for m in memory.hear("system2", "ask") if m["elementId"] == asked["elementId"]][0]
                told = [m["plain"] for m in memory.hear("system2", "result", "missed", "unaimed")[-3:]]
                checked = [m["plain"] for m in memory.hear("system2", "verdict")[-3:]]
                wanted = call["fields"][0]
                k = KINDS[wanted]
                found = memory.graphrag(f"{wanted} burn. {call['plain']}", 700)
                question = (f"System 1 {call['plain']}. Choose the {wanted} burn: {k['means']}; x from {k['low'][0]:g} "
                            f"to {k['high'][0]:g}, dv from {k['low'][1]:g} to {k['high'][1]:g}.{plan_line()} "
                            + (f"System 0 reported: {'; '.join(told)}. " if told else "")
                            + (f"System 1 {'; '.join(checked)}. " if checked else "")
                            + f"OSG memory: {json.dumps(found)[:900]}")
                answer = commander.command(question, obs)
                if answer and answer[0] in moon.MODES:
                    v = limited(wanted, answer)
                    memory.say("system2", "answer", [call["elementId"], v[0], f"{v[1]:.4f}", f"{v[2]:.4f}"], [asked])
                else:
                    memory.say("system2", "noanswer", [call["elementId"]], [asked])
            finally:
                took = time.time() - began
                clock(True)                                  # System 2 is done: time runs again at once
            held_s[0] += took
            return asked["elementId"], took
        return thinker.submit(think)

    def answer_to(asked):
        """The burn System 2 sent back over the radio for this question, if it sent one."""
        for m in memory.hear("system1", "answer", "noanswer"):
            if m["fields"][0] == asked and m["verb"] == "answer":
                return (m["fields"][1], float(m["fields"][2]), float(m["fields"][3])), m
        return None

    # ---- System 1 checks what System 2 claims ----
    def tell(about, kind, works, score=None, braking=False):
        """System 1's verdict on a claim System 2 sent, linked to it. OSG Compute's score 0 means the aim is reached;
        score None: it could not be rehearsed."""
        outcome = "unchecked" if score is None else "refuted" if (score == 0) != works else \
            "confirmed-without-braking" if works and KINDS[kind].get("then") and not braking else "confirmed"
        memory.say("system1", "verdict", [about["elementId"], outcome, kind, *about["fields"][1:4],
                   "-" if score is None else f"{score:.3f}"],
                   [{"elementId": about["elementId"], "version": about["version"]}])
        return outcome

    turns = {}                                          # which parts of a situation go round a full circle

    def situation(kind, state, fuel):
        """What a burn is chosen in, as OSG Compute gives it: used to find similar cases in OSG Multi."""
        if KINDS[kind]["start"] == "angle":
            now = moon.forecast(compute, state)
            of, seen = "angle", {"distance_m": now["orbit"]["distance_m"], "angle_deg": now["angle_deg"]}
        else:
            of, ahead = "pass", moon.forecast(compute, state, horizon)
            seen = {"pass_km": ahead["pass_km"], "speed_m_s": ahead["speed_m_s"], "pass_in_s": ahead["pass_in_s"],
                    "r": list(state[0:3]), "v": list(state[3:6]), "tgt_r": list(state[6:9]), "tgt_v": list(state[9:12])}
        out = sums("features", {"of": of, "state": {**seen, "fuel_kg": fuel}, "scales": S})
        turns[kind] = out.get("turns", [])
        return out["features"]

    # ---- what System 1 sees, and the action it chooses ----
    def facts_of(obs):
        """The instruments, and what OSG Compute says comes of doing nothing."""
        best = moon.forecast(compute, moon.state_of(obs), horizon)
        if best.get("cut_short"):                       # the step limit: what follows covers less than the horizon
            say({"forecast_cut_short": True})
        bound = obs["tgt_ecc"] < 1 and obs["tgt_dist_km"] < T["near_moon_km"]
        return {"alt_km": obs["alt_m"] / 1000, "ecc": obs["ecc"], "fuel_kg": obs["fuel_kg"],
                "tgt_dist_km": obs["tgt_dist_km"], "tgt_speed": obs["tgt_speed"], "moon_orbit": int(bound),
                "pe_km": obs["tgt_pe_km"], "ap_km": obs["tgt_ap_km"], "tgt_ecc": obs["tgt_ecc"],
                "pass_km": best["pass_km"], "pass_in_s": best["pass_in_s"], "capture_m_s": best["capture_m_s"],
                "earth_pe_km": obs["pe_km"], "earth_ap_km": obs["ap_km"]}

    def score(f):
        """How far from the goal, by OSG Compute from the score rules OSG holds."""
        return moon.score(compute, f, rules=SC)

    def state_text(f):
        orbiting = f" In orbit round the Moon {f['pe_km']:.0f} by {f['ap_km']:.0f} km." if f["moon_orbit"] else ""
        return (f"Moon {f['tgt_dist_km']:.0f} km away, ship at {f['tgt_speed']:.0f} m/s relative to it; coasting passes "
                f"{f['pass_km']:.0f} km from it in {f['pass_in_s'] / 3600:.1f} h, braking there needs "
                f"{f['capture_m_s']:.0f} m/s. Altitude {f['alt_km']:.0f} km, Earth orbit {f['earth_pe_km']:.0f} by "
                f"{f['earth_ap_km']:.0f} km, ecc {f['ecc']:.2f}, fuel {f['fuel_kg']:.0f} kg.{orbiting}")

    def sit_of(f):
        return sums("features", {"of": "choice", "state": f, "scales": S})["features"]

    def lesson(found):
        """What System 1 reads with a question: a lesson of a flight if GraphRAG found one, else its best record."""
        best = next((i for i in found if i["id"].startswith("agent:episode:")), found[0] if found else None)
        return f" Memory: {best['task']}: {best['decision'][:400]}" if best else ""

    def choose(f):
        """System 1: what to do now, from the state, its own judgement and what this did in similar states."""
        options = ["coast"] + [k for k in KINDS
                               if all(low <= f[x] <= high for x, (low, high) in KINDS[k]["when"].items())]
        if len(options) == 1:
            return {"choice": "coast", "q": None, "sit": sit_of(f), "score": score(f)}
        past = {}
        for c in memory.ask({"op": "nearest", "burn": "choice", "sit": sit_of(f), "n": 20}).get("items", []):
            past.setdefault(c["choice"], []).append(c["gain"])
        value = sums("mean", {"groups": past})["mean"]
        said = memory.hear("system1", "result", "missed", "unaimed")
        if said:
            flight["report"] = f" System 0 last reported that it {said[-1]['plain']}."
        memory.hear("system1", "ack")
        at = plan_step()
        planned = at and (at[1]["action"] if at[1]["action"] in options else "coast")   # coast until it can be made
        criteria = {o: ("PLAN: " if o == planned else "") +
                    ("keep flying without engine" if o == "coast" else f"rehearse and fly a {o} burn") +
                    (f"; in similar states gained {value[o]:.1f} over {len(past[o])}" if o in value
                     else "; never tried in a state like this") for o in options}
        note = lesson(memory.graphrag("lesson: Moon crossing. " + state_text(f), 500))
        _, q = mind.pick(state_text(f) + note + flight["report"] + plan_line() + " What now?", criteria, len(options))
        choice = max(options, key=lambda o: value.get(o, 0.0 if learned else R["untried_value"]) + mind.last.get(o, 0))
        say({"system1": choice, "state": state_text(f), "values": {o: round(value[o], 2) for o in value}})
        return {"choice": choice, "q": q, "sit": sit_of(f), "score": score(f)}

    def keep(d, gain):
        """One choice and what it led to: into OSG, and into System 1 if it made a difference either way."""
        memory.note("laya", "cases", json.dumps({"burn": "choice", "sit": d["sit"], "run": a.run,
                    "cases": [{"choice": d["choice"], "gain": gain}]}, separators=(",", ":")))
        if d["q"] and abs(gain) > R["same_gain"]:
            mind.learned(d["q"], {d["choice"]: gain > 0})

    def judge(f):
        """The last choice has had its effect: what it gained is kept, and System 1 learns from it."""
        d, flight["decision"] = flight["decision"], None
        if not d:
            return
        gain = round(d["score"] - score(f), 3)
        keep(d, gain)
        if gain >= -R["same_gain"]:                          # it did no harm: credited again if the flight succeeds
            flight["chosen"].append(d)
        mind.train()

    # ---- rehearsal ----
    def rehearsal(kind, state, t, fuel, lead):
        """A function: burn -> what OSG Compute says comes of it. Safe to call several at once."""
        k = KINDS[kind]
        start = {"mode": k["start"], "lead_s": lead, "min_s": min(lead, T["ready_s"]) if k.get("late_ok") else lead}
        if k["start"] == "before_pass":
            start["pass_in_s"] = moon.forecast(compute, state, horizon)["pass_in_s"]
        bands = SC["on_the_way" if k["judge"] == "pass" else "in_orbit"]

        def run(v):
            try:
                return flown_ahead(v)
            except moon.NotComputed:                        # this burn stays unknown: the search goes on
                return {"score": None, "text": "not computed within OSG Compute's time limit", "start": t}

        def flown_ahead(v):
            r = moon.mission(compute, "rehearse", system=moon.system(state), burn=moon.push(v[2], fuel, v[0]),
                             start={**start, "x": v[1]}, judge=k["judge"], about_target=k.get("about_target", False),
                             near_m=T["near_moon_km"] * 1000, horizon_s=horizon, bands=bands,
                             not_held=SC["not_held"], too_early=2 * SC["not_held"])
            made = {"score": r["score"], "text": r["text"], "start": t + r["wait_s"]}
            if "after" in r:
                made.update(after=moon.state_from(r["after"]), after_t=made["start"] + r["burn_s"],
                            fuel=r["mass_kg"] - moon.EMPTY_KG)
            return made
        return run

    def claim_check(obs, kind, direction, x, dv, works):
        """System 2 says a burn reaches its aim, or does not. System 1 rehearses it in OSG Compute from where the ship
        is now. Returns the verdict and what Compute found."""
        v = (direction, x, dv)
        if kind not in KINDS or direction not in moon.MODES:
            return "unchecked, no such burn"
        said = memory.say("system2", "claim", [kind, direction, f"{x:.4f}", f"{dv:.4f}", "works" if works else "fails"])
        heard = [m for m in memory.hear("system1", "claim") if m["elementId"] == said["elementId"]][0]
        f = facts_of(obs)
        if limited(kind, v) != v:
            why = "outside the allowed x and dv"
        elif not all(low <= f[n] <= high for n, (low, high) in KINDS[kind]["when"].items()):
            why = "that burn cannot be made from here"
        else:
            res = rehearsal(kind, moon.state_of(obs), obs["t"], obs["fuel_kg"], T["lead_s"])(v)
            return f"{tell(heard, kind, works, res['score'])} by OSG Compute ({res['text']})"
        return f"{tell(heard, kind, works)}, {why}"

    commander.check = claim_check

    def proposals(kind, best, last, tried, repeat, scale, may_ask, found, seen):
        """System 1: the next burns to rehearse, from the moves OSG holds. Returns [(burn, by, change, size, asked)]."""
        k, batch = KINDS[kind], []
        hit = [list(v) for v in tried if v[0] == best[0] or v[1:] == spot(best)[1:]]   # all a change of this burn could repeat
        open_ = moon.mission(compute, "moves", best=list(best), scale=scale, moves=R["moves"], sizes=R["sizes"],
                             unit=k["unit"], low=k["low"], high=k["high"], wrap=k["start"] == "angle",
                             modes=list(moon.MODES), tried=hit)["open"]
        if repeat and repeat[1] in open_.get(repeat[0], {}):
            batch.append((open_[repeat[0]].pop(repeat[1]), "reflex", repeat[0], repeat[1], None))
            if not open_[repeat[0]]:
                del open_[repeat[0]]
        if not open_ and not may_ask:                           # every change from here is known to fail
            return batch
        options = {o: "tried {} better {}".format(*helped[kind].get(o, (0, 0))) for o in open_}
        if may_ask:
            options["ask the commander"] = "System 2 thinks it over with its tools: slow"
        changes, q = (list(options), None) if len(options) == 1 else mind.pick(
            f"{seen}{kind} burn. Best: {found}. Last: {last}. Which change next?", options, together - len(batch))
        for change in changes:
            if change == "ask the commander":
                batch.append((None, "granite", "", "", [(q, change)] if q else []))
                continue
            size, asked = next(iter(open_[change])), [(q, change)] if q else []
            if len(open_[change]) > 1:
                (size,), how = mind.pick(f"{seen}{kind} burn. How big a step {change}? Best: {found}.",
                                         dict.fromkeys(open_[change], change))
                asked.append((how, size))
            batch.append((open_[change][size], "laya", change, size, asked))
        return batch

    def spread(kind, tried, seen):
        """Nothing is known and the commander gave nothing: System 1 picks from evenly spread burns."""
        k = KINDS[kind]
        sample = moon.mission(compute, "spread", modes=list(moon.MODES), low=k["low"], high=k["high"],
                              points=R["spread_points"], tried=[list(v) for v in tried])["burns"]
        if not sample:                                          # the whole spread is known to fail
            return []
        names = {f"{d} x={x:.0f} dv={dv:.0f}": (d, x, dv) for d, x, dv in sample}
        chosen, _ = mind.pick(f"{seen}{kind} burn with nothing known. Which to try?", dict.fromkeys(names, "untried"), together)
        return [(names[n], "laya", "", "", None) for n in chosen]

    def plan(kind, state, t, fuel, ahead=False, facts=None, stop=None):
        """The crew rehearses until a burn reaches the goal. Returns it with the time to start it, or None."""
        began = time.time()
        lead = T["lead_s"]                                   # the crew is ready this long after it starts to think
        late_ok = KINDS[kind].get("late_ok") and not ahead  # cannot wait: may start late, and is flown even if it misses
        if late_ok:
            lead = min(lead, 0.5 * max(0.0, facts["pass_in_s"]))
        stop = stop or min(deadline, began + max(30.0, lead - 30))
        seen = state_text(facts) + " " if facts else ""
        sit = situation(kind, state, fuel)
        tried, best, repeat, scale, dry, counts, cases = set(), None, None, 1.0, 0, {}, []
        last, count, asked, done = "", 0, False, False
        # System 1 recalls: burns that reached the goal in the most similar situations, and what else to read.
        records = flown(kind)
        failed = {spot(burn_of(g, kind)) for g in records if not g["ok"]}
        near = memory.ask({"op": "nearest", "burn": kind, "sit": sit, "turns": turns[kind], "n": 10 ** 6}).get("items", [])
        # what already failed here is not tried again; "too early" and "no braking found" can still change
        dead = {spot((c["direction"], c["x"], c["dv"])) for c in near
                if c["similarity"] >= R["same_situation"] and c["score"] > 0
                and not c["text"].startswith("too early") and not c["text"].endswith("no braking found")}
        tried |= dead
        # like situations first; in them full hits, then the nearest misses
        near.sort(key=lambda c: (c["similarity"] < R["like_situation"], c["score"], -c["similarity"]))
        known = [burn_of(g, kind) for g in reversed(records) if g["ok"]]
        known += [(c["direction"], c["x"], c["dv"]) for c in near if c["score"] < 2 * SC["not_held"]]
        start = next((spot(v) for c in near for v in [(c["direction"], c["x"], c["dv"])] if spot(v) in dead - failed), None)
        known = list({spot(v): limited(kind, v) for v in known
                      if spot(v) not in failed and (spot(v) not in dead or spot(v) == start)}.values())[:3 * together]
        have = {spot(v) for v in known} | failed | dead   # then, if those do not reach, the older crew's best
        known += list({spot(v): v for v in (limited(kind, o) for o in older[kind]) if spot(v) not in have}.values())[:3 * together]
        read = memory.graphrag(f"{kind} burn. {seen}", 700)
        seen += lesson(read).strip() + " "
        # System 1's reflex: a remembered burn needs only the time to turn the ship; a search needs thinking time
        quick = bool(known) and not ahead
        run = rehearsal(kind, state, t, fuel, T["ready_s"] if quick else lead)
        pending = None                  # (System 2's thought, then the slot its answer fills)
        claimed = None                  # (System 2's burn, the message it came in) until System 1 has checked it
        while not done and not enough.is_set() and (pending or time.time() < stop):
            if count >= LIMIT[kind]:
                break
            if quick and not known:         # memory has none that reaches in time: search, with time to think
                quick, run = False, rehearsal(kind, state, t, fuel, lead)
                known, best, tried = [best[1]] if best else [], None, set(dead)
            batch, known = [(v, "memory", "", "", None) for v in known[:together]], known[together:]
            if pending and pending[0].done():
                thought, *slot = pending
                (asked_id, took), pending = thought.result(), None
                answer = answer_to(asked_id)
                stop += took                                # no simulator time passed
                if moved[0]:                                # it flew: search again from where the ship is now
                    moved[0], obs = False, sim.obs
                    state, t, fuel = moon.state_of(obs), obs["t"], obs["fuel_kg"]
                    run, sit = rehearsal(kind, state, t, fuel, lead), situation(kind, state, fuel)
                    known, best, tried, quick = [], None, set(), False
                if answer:
                    claimed = answer
                    batch.insert(0, (claimed[0], *slot))
            if not batch and not learned and not pending and not ahead and (best is None or dry >= LIMIT["stuck"]):
                why_now = "nothing-known" if best is None else "no-gain"
                pending, dry = (ask_commander(kind, why_now, facts, best), "granite", "", "", None), 0
            if not batch and best is not None:                  # System 1 adapts, on learned knowledge alone too
                may_ask = not learned and dry >= LIMIT["ask_after"] and not asked and not ahead and not pending
                batch = proposals(kind, best[1], last, tried, repeat, scale, may_ask, best[3], seen)
                for _, *slot in [b for b in batch if b[0] is None]:      # System 1 escalates
                    asked = True
                    pending = (ask_commander(kind, "system1-unsure", facts, best), *slot)
                batch = [b for b in batch if b[0] is not None]
            if not batch and not learned:
                batch = spread(kind, tried, seen)
            if not batch:
                if not pending:
                    break
                wait([pending[0]])                          # nothing left to try beside it
                continue
            results = list(pool.map(lambda b: run(b[0]), batch))
            good, new = {}, len(cases)                     # question put to System 1 -> what its picks gave
            for (v, who, change, size, q), res in zip(batch, results):
                tried.add(spot(v))
                count += 1
                score, text, braking = res["score"], res["text"], None
                if score is None:                                   # nothing is known about it: not stored as a case
                    say({"rehearsal": kind, "direction": v[0], "result": text, "by": who})
                    if claimed and v is claimed[0]:
                        tell(claimed[1], kind, True)
                        claimed = None
                    continue
                then = KINDS[kind].get("then")                      # the burn that has to follow this one
                if then and score == 0 and not done:                # it would do: now the one that follows it
                    braking = plan(then, res["after"], res["after_t"], res["fuel"], ahead=True, stop=stop)
                    if not braking:
                        score, text = 200.0, text + f", no {then} found"
                elif then and score == 0:
                    text += f", {then} not checked"
                if claimed and v is claimed[0]:         # System 1's verdict on System 2's answer
                    tell(claimed[1], kind, True, res["score"], bool(braking))
                    claimed = None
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
                    done = True                             # the rest of the batch is still recorded
            if cases[new:]:     # kept at once: a search that fails or is cut off loses nothing
                memory.note("pilot", "cases", json.dumps({"burn": kind, "sit": [round(s, 4) for s in sit], "run": a.run,
                            "cases": cases[new:]}, separators=(",", ":")))
            for question, picks in good.values():
                mind.learned(question, picks)
            mind.train()                                    # System 1 learns while the crew goes on
            if done and quick and best[2] - t - (time.time() - began) < T["min_wait_s"]:
                done, known = False, []                     # found too late to turn the ship: search instead
        if pending:                     # the search is over: System 2 stops at its next step, then the ship is ours
            commander.quit.set()
            late = answer_to(pending[0].result()[0])
            if late:                    # it answered after the search ended: still checked
                now = sim.obs
                check = rehearsal(kind, moon.state_of(now), now["t"], now["fuel_kg"], T["lead_s"]) if moved[0] else run
                tell(late[1], kind, True, check(late[0])["score"])
            if moved[0]:                # it flew after the last rehearsal: what was found no longer fits
                best, done = None, False
        memory.note("pilot", "rehearsals", json.dumps({"burn": kind, "reached": done, "ahead": ahead, "count": count,
                    **({"direction": best[1][0], "x": best[1][1], "dv": best[1][2], "rehearsed": best[3]} if best else {}),
                    "helped": counts, "run": a.run, "seconds": round(time.time() - began, 1)}),
                    "success" if done else "open" if enough.is_set() else "failure")   # cut short is not failed
        # a burn that misses the goal is not flown; only at the Moon, which will not wait, is the best one taken
        if best is None or not (done or late_ok):
            return None
        v = best[1]
        made = {"kind": kind, "direction": v[0], KINDS[kind]["x"]: v[1], "dv": v[2], "start_t": best[2],
                "rehearsed": best[3]}
        if best[4]:
            made["braking_ahead"] = best[4]
        return made

    # ---- while the ship coasts: the crew rehearses what the coast leads to ----
    def prepare(facts, state, t, fuel, span):
        """Every kind of burn that can be chosen when the coast ends is searched now. What is found is in OSG by
        then, and System 1's search starts from it. System 2 and the controls are not used."""
        try:
            later = moon.forecast(compute, state, wait_s=span)
            state = moon.state_from(later["after"])
            there = {**facts, "tgt_dist_km": later["tgt_dist_km"]}
            for kind, k in KINDS.items():
                if enough.is_set():
                    return
                if not all(low <= there[x] <= high for x, (low, high) in k["when"].items()):
                    continue
                on_track = k["judge"] == "pass" and not k.get("leaves")
                if on_track and not moon.score(compute, there, bands=SC["passing"]):
                    continue                                     # no correction is needed
                plan(kind, state, t + span, fuel, ahead=True, stop=deadline)
        except Exception as e:                                   # lost preparation must not end the flight
            log({"prepare_error": repr(e)})

    def settle():
        """The preparing stops after its current rehearsals: the crew's tools are the flight's again."""
        if preparing[0]:
            enough.set()
            preparing[0].result()
            preparing[0] = None
            enough.clear()

    # ---- the plan: written by System 2, rehearsed with OSG Compute, read by System 1 ----
    def rehearse_plan(steps, budget_s=180.0):
        """The plan's first burn that can be made from here, searched in OSG Compute with the burn that has to follow
        it. What is found is kept in OSG, and System 1's search starts from it."""
        obs = sim.obs
        facts = facts_of(obs)
        for j, s in enumerate(steps):
            if planning.met(s, facts, 0):                   # its 'until' holds already: the step would do nothing
                continue
            k = KINDS.get(s["action"])
            if k and all(low <= facts[x] <= high for x, (low, high) in k["when"].items()):
                made = plan(s["action"], moon.state_of(obs), obs["t"], obs["fuel_kg"], ahead=True,
                            stop=time.time() + budget_s)
                if not made:
                    return {"score": 0.0, "text": f"step {j + 1}: no {s['action']} burn that works was found"}
                return {"score": 1.0, "text": f"step {j + 1}: {s['action']} {made['direction']} {k['x']} "
                        f"{made[k['x']]:.1f} dv {made['dv']:.0f} gives: {made['rehearsed']}"}
        return {"score": 0.0, "text": "no step names a burn that can be made from here"}

    # ---- flying: one simulator, one flight after another ----
    flight = {"attempt": None, "phase": "start", "burns": [], "man": None, "checked": 0.0, "until": 0.0,
              "fixes": 0, "left_at": 0.0, "decision": None, "chosen": [], "began": (time.time(), None), "rehearsed": 0, "held": 0.0, "last": None,
              "order": None, "report": "", "facts": None, "plan_at": 0, "plan_since": 0.0, "plan_burns": 0,
              "coast_pass": 0.0, "burn_end": 0.0}

    def learn(ok, result, more):
        man, order = flight["man"], flight["order"]
        far = (more.get("miss_km", more.get("pe_km")), more.get("ap_km"))
        memory.say("system0", "result", [order["elementId"], man["kind"], int(ok),
                                         *("-" if x is None else f"{x:.0f}" for x in far)], [order])
        done = {**{k: v for k, v in man.items() if k != "braking_ahead"}, "ok": ok, "result": result, "run": a.run, **more}
        flight["burns"].append(done)
        memory.note("pilot", man["kind"] + "_flown", json.dumps(done), "success" if ok else "failure")
        stats[man["kind"]] += 1
        say({man["kind"]: done})

    def over(ok, why, cut=False):
        """The flight has ended. What it taught is stored for the next one, whether it reached the goal or not."""
        wall, sim_t = flight["began"]
        crew_s = round(time.time() - wall)                   # read first: saving and training are not the flight
        settle()
        obs = sim.obs if sim.obs["attempt"] == flight["attempt"] else flight["last"]
        if cut:                                              # unfinished, not failed: the last choice is not judged
            flight["decision"] = None
        judge({**facts_of(obs), **({} if ok else {"moon_orbit": 0, "pass_km": 1e6})})
        sim.store_path(memory)
        if ok:                                               # the goal was reached: what led there gets the credit
            end = score(facts_of(obs))
            for d in flight["chosen"]:
                keep(d, round(d["score"] - end, 3))
        mind.train(now=True)                                 # every flight is learned from, failed ones too
        mind.save()
        took = {"crew_s": crew_s, "ship_h": round((obs["t"] - (sim_t or obs["t"])) / 3600, 2),
                "system2_s": round(held_s[0] - flight["held"]), "rehearsals": stats["rehearsals"] - flight["rehearsed"]}
        # against the fastest earlier flight that reached the goal, by any crew that used this memory
        earlier = [g["took"]["crew_s"] for g in memory.recall("crossing2", 10 ** 6) if isinstance(g, dict) and g.get("orbit") and g.get("took")]
        took["fastest_before_s"] = min(earlier, default=None)
        outcome = "success" if ok else "open" if cut else "failure"
        if not cut:                                          # an unfinished flight is neither a pass nor a fail
            stats["flight_times"].append({"orbit": ok, **took})
            stats["flights"] += 1
            stats["orbits"] += int(ok)
            stats["in_a_row"] = stats["in_a_row"] + 1 if ok else 0
            stats["best_in_a_row"] = max(stats["best_in_a_row"], stats["in_a_row"])
        burns = "; ".join(f"{b['kind']} {b['direction']} {KINDS[b['kind']]['x']} {b[KINDS[b['kind']]['x']]:.1f} "
                          f"dv {b['dv']:.1f} gave: {b['result']}" for b in flight["burns"])
        memory.note("pilot", "lesson", f"Moon crossing {'succeeded' if ok else 'UNFINISHED' if cut else 'FAILED'}: {why}. "
                    f"Burns: {burns or 'none flown'}. It took the crew "
                    f"{took['crew_s']} s and {took['rehearsals']} rehearsals, {took['ship_h']} h of ship time. Moon "
                    f"{obs['tgt_dist_km']:.0f} km from the ship at the end.",
                    outcome, "ShuttlePB Earth orbit to Moon orbit",
                    [f"agent:action:{k}" for k in sorted({b["kind"] for b in flight["burns"]} | {"coast"})])
        done = {"orbit": ok, "why": why, "took": took, "burns": [[b["kind"], b["ok"]] for b in flight["burns"][-200:]],
                "in_a_row": stats["in_a_row"],
                "pe_km": obs.get("tgt_pe_km"), "ap_km": obs.get("tgt_ap_km"), "run": a.run}
        memory.note("pilot", "crossing2", json.dumps(done), outcome)
        say({"flight": done})
        if not ok and not cut:
            clock(False)                                     # the simulator is held while System 2 revises the plan
            planner.revise(f"{why}. Burns: {burns or 'none flown'}. At the end: {state_text(facts_of(obs))}")
        with open(out / "keep_attempts.txt", "a") as f:     # keep this flight's replay
            f.write(f"{flight['attempt']}\n")
        flight["phase"] = "start"

    def take(man):
        """System 1 orders the burn over the radio; System 0 flies what it reads there and says that it has it."""
        x = KINDS[man["kind"]]["x"]
        memory.say("system1", "order", [man["kind"], man["direction"],
                                        *(f"{man[k]:.4f}" for k in (x, "dv", "start_t"))])
        got = memory.hear("system0", "order")[-1]
        kind, direction, at, dv, start_t = got["fields"]
        order = {"elementId": got["elementId"], "version": got["version"]}
        memory.say("system0", "ack", [order["elementId"], kind], [order])
        flight["man"] = {"kind": kind, "direction": direction, KINDS[kind]["x"]: float(at), "dv": float(dv),
                         "start_t": float(start_t), "rehearsed": man["rehearsed"]}
        flight["order"], flight["phase"], flight["off"] = order, "wait", None

    def shape(obs):
        return (f"orbit {obs['tgt_pe_km']:.0f} by {obs['tgt_ap_km']:.0f} km" if obs["tgt_ecc"] < 1
                else f"flew past at {obs['tgt_speed']:.0f} m/s")

    def reached(obs):
        return obs["tgt_ecc"] < 1 and moon.score(compute, {"pe_km": obs["tgt_pe_km"], "ap_km": obs["tgt_ap_km"]},
                                               bands=SC["reached"]) == 0

    def evaluate():
        """What the burn just flown really did, by the instruments and a fresh forecast."""
        kind, obs = flight["man"]["kind"], sim.obs
        if KINDS[kind]["judge"] == "pass":
            best = facts_of(obs)
            learn(not moon.score(compute, best, bands=SC["passing"]), f"passes {best['pass_km']:.0f} km from the Moon's surface",
                  {"miss_km": round(best["pass_km"], 1), "pass_in_h": round(best["pass_in_s"] / 3600, 2)})
        else:
            learn(reached(obs), shape(obs), {"pe_km": obs["tgt_pe_km"], "ap_km": obs["tgt_ap_km"], "ecc": obs["tgt_ecc"]})
        flight["phase"] = "free"

    def decide(obs):
        """The ship is free: System 0 checks the ends of a flight, System 1 chooses what to do."""
        settle()
        if not planner.tried:                              # before the first burn: read, plan, rehearse
            clock(False)
            planner.first(state_text(facts_of(sim.obs)))
            clock(True)
            return None
        seen = {**obs, "days_gone": (obs["t"] - flight["left_at"]) / 86400 if flight["left_at"] else 0}
        for end in R["ends"]:                                       # how a flight can end in failure, as OSG holds it
            if all(low <= seen[x] <= high for x, (low, high) in end["when"].items()):
                return over(False, end["why"])
        facts = flight["facts"] = facts_of(obs)
        judge(facts)
        if reached(obs):                                            # it must still be there one revolution later
            turn = sums("period", {"pe_km": obs["tgt_pe_km"], "ap_km": obs["tgt_ap_km"], "gm": moon.GM_MOON,
                                   "radius_m": moon.MOON_RADIUS})["period_s"]
            flight["phase"], flight["until"] = "holding", obs["t"] + turn
            return None
        flight["decision"] = choose(facts)
        kind = flight["decision"]["choice"]
        if kind != "coast":
            clock(True)
            obs = sim.obs                                    # the search starts from where the ship is now
            man = plan(kind, moon.state_of(obs), obs["t"], obs["fuel_kg"], facts=facts)
            clock(True)                                      # time ran during the search: waits count from now
            if moved[0]:                                     # choose again from where System 2 left the ship
                moved[0], flight["decision"] = False, None       # the choice was not carried out: not judged
                return None
            if man:
                return take(man)
            say({"no_burn_found": kind})
            flight["decision"] = None                        # nothing was flown: there is no effect to judge
        span = sums("span", {"pass_in_s": facts["pass_in_s"], "dist_km": facts["tgt_dist_km"],
                             "speed_m_s": facts["tgt_speed"], "share": T["coast_share"], "max_s": T["reassess_h"] * 3600,
                             "receding": bool(flight["left_at"]) and not facts["moon_orbit"]})["span_s"]
        flight["until"], flight["phase"] = sim.obs["t"] + span, "coast"
        flight["coast_pass"], flight["looked"] = facts["pass_km"], sim.obs["t"]
        at = plan_step()
        flight["coast_step"] = at[1]["action"] if at else None
        obs = sim.obs
        preparing[0] = helper.submit(prepare, facts_of(obs), moon.state_of(obs), obs["t"], obs["fuel_kg"], span)
        return None

    name = os.environ.get("ORBIT_GOAL") or "moon-orbit"
    planner = planning.Planner(a.llm, memory, record, log, name,
                               json.loads((Path(__file__).parent / "goals.json").read_text(encoding="utf-8"))[name]["text"],
                               {"coast": "keep flying without engine", **{k: v["means"] for k, v in KINDS.items()}},
                               ("tgt_dist_km", "tgt_speed", "pass_km", "capture_m_s", "alt_km", "ecc", "fuel_kg"),
                               rehearse_plan)

    path = os.environ.get("ORBIT_REACHED")             # where the ascent ended: r, v and fuel
    orbit_from, moved_in = json.loads(Path(path).read_text()) if path else None, [False]
    GOALS = json.loads((Path(__file__).parent / "goals.json").read_text(encoding="utf-8"))

    def off_deg(obs, man):
        """Degrees between the nose and the burn's direction, by OSG Compute."""
        return round(sums("off", {"r": obs["r"], "v": obs["v"], "tgt_r": obs["tgt_r"], "tgt_v": obs["tgt_v"],
                     "nose": obs["nose"], "direction": moon.push(0, obs["fuel_kg"], man["direction"])["direction"],
                     "about_target": KINDS[man["kind"]].get("about_target", False)
                     or obs["tgt_dist_km"] < T["near_moon_km"]})["off_deg"], 1)

    def step():
        """System 0: the next command for the ship."""
        obs, phase = sim.obs, flight["phase"]
        if phase not in ("start", "restoring") and obs["attempt"] != flight["attempt"]:
            over(False, "the simulator restarted the flight: " + obs.get("restart", ""))
        if flight["phase"] == "burning" and obs.get("event") == "heartbeat":
            man, left = flight["man"], flight["burn_end"] - obs["t"]
            if left > 0.05:
                off = off_deg(obs, man)
                if off <= 3 * T["aim_deg"] and obs["fuel_kg"] > 0:
                    return command(sim.seq, piece(left), main=1, mode=moon.MODES[man["direction"]], live=0)
                say({"burn_cut": {"nose_off_deg": off, "fuel_kg": obs["fuel_kg"], "left_s": round(left, 1)}})
            evaluate()
        obs = sim.obs
        if flight["phase"] == "start":
            flight.update(burns=[], man=None, left_at=0.0, decision=None, chosen=[], began=(time.time(), None),
                          rehearsed=stats["rehearsals"], held=held_s[0], report="", facts=None, plan_at=0,
                          plan_since=obs["t"], plan_burns=0)
            if not orbit_from:
                sim.send(restore_line(obs, R["start"]["moon_ahead_deg"], lambda v: sums("place", v), R["start"]), "restore.txt")
                flight["phase"], flight["attempt"] = "restoring", obs["attempt"]
            elif not moved_in[0]:                   # the ship is there already: only lift the height limit
                moved_in[0] = True
                sim.send(f"{sim.seq} 3 {GOALS['moon-orbit']['reset_above_km']}", "restore.txt")
                flight.update(phase="free", attempt=obs["attempt"], began=(flight["began"][0], obs["t"]), last=obs)
            else:                                   # a lost flight: back to the orbit the crew reached
                sim.send(" ".join(str(x) for x in (sim.seq, 2, 0.0, *orbit_from["r"], *orbit_from["v"], orbit_from["fuel_kg"])),
                         "restore.txt")
                flight["phase"], flight["attempt"] = "restoring", obs["attempt"]
            return command(sim.seq, 0.2)
        if flight["phase"] == "restoring":
            if obs["attempt"] == flight["attempt"]:
                return command(sim.seq, 0.2)
            flight["attempt"], flight["phase"] = obs["attempt"], "free"
            flight["began"] = (flight["began"][0], obs["t"])
            flight["last"] = obs                             # so a restart straight away has this flight's instruments
        if flight["phase"] == "holding":
            if obs["t"] < flight["until"] - 1:
                return command(sim.seq, min(600.0, flight["until"] - obs["t"]), mode=0, warp=100)
            if reached(obs):
                over(True, "orbit one revolution after braking")
                return command(sim.seq, 0.2)
            flight["phase"] = "free"
        if flight["phase"] == "coast" and obs["t"] >= flight["until"] - 1:
            flight["phase"] = "free"
        if flight["phase"] == "coast" and obs["t"] - flight.get("looked", 0) >= 300:
            flight["looked"] = obs["t"]
            facts = flight["facts"] = facts_of(obs)
            at = plan_step()
            seen = {**obs, "days_gone": (obs["t"] - flight["left_at"]) / 86400 if flight["left_at"] else 0}
            ended = any(all(low <= seen[x] <= high for x, (low, high) in e["when"].items()) for e in R["ends"])
            hit = facts["pass_km"] < 0 <= flight["coast_pass"]          # now on a course into the Moon
            waited = at and at[1]["action"] != "coast" and flight.get("coast_step") == "coast"   # the plan's coast is over
            flight["coast_step"] = at[1]["action"] if at else None
            if ended or hit or waited:
                say({"coast_cut": "flight end" if ended else "impact course" if hit else "plan's coast over"})
                flight["phase"] = "free"
        if flight["phase"] == "free":
            decide(sim.obs)
        obs = sim.obs
        if flight["phase"] == "coast":
            left = flight["until"] - obs["t"]
            every = 300.0 if obs["tgt_dist_km"] < T["near_moon_km"] else 1800.0    # then it is read again
            return command(sim.seq, max(1.0, min(every, left)), mode=0, warp=1000 if left > T["warp_100_above_s"] else 10)
        if flight["phase"] == "wait":
            man, left = flight["man"], flight["man"]["start_t"] - obs["t"]
            mode = moon.MODES[man["direction"]]
            if left < -T["min_wait_s"]:                              # the start was missed: choose again from here
                say({"start_missed_by_s": round(-left), "nose_off_deg": flight["off"]})
                flight["decision"] = None                    # the burn was not flown: not judged
                aimed = flight["off"] is None or flight["off"] <= T["aim_deg"]
                verb, by = ("missed", -left) if aimed else ("unaimed", flight["off"])
                memory.say("system0", verb, [flight["order"]["elementId"], man["kind"], f"{by:.0f}"], [flight["order"]])
                why = (f"it was found {by:.0f} s after its start time" if aimed else
                       f"the nose stayed {by:.0f} degrees off its direction")
                memory.note("pilot", "lesson", f"{man['kind']} burn {man['direction']} dv {man['dv']:.0f} was NOT flown: "
                            f"{why}.", "failure", f"{man['kind']} burn not flown", [f"agent:action:{man['kind']}"])
                flight["phase"] = "free"
                return command(sim.seq, 0.2)
            if left > T["warp_100_above_s"]:
                return command(sim.seq, min(3600.0, 0.5 * left), mode=0, warp=100)
            if left > T["warp_10_above_s"]:
                return command(sim.seq, min(600.0, left - T["warp_10_above_s"] + 10), mode=0, warp=10)
            if left > 0.02:                                     # turn the ship with the autopilot
                return command(sim.seq, max(0.02, min(left, 30.0)), mode=mode)
            # the engine fires only with the nose on the burn's direction (OSG Compute), else the ship turns on
            flight["off"] = off_deg(obs, man)
            if flight["off"] > T["aim_deg"]:
                return command(sim.seq, 3.0, mode=mode)
            seconds = moon.forecast(compute, moon.state_of(obs), burn=moon.push(man["dv"], obs["fuel_kg"], man["direction"]),
                                    about_target=obs["tgt_dist_km"] < T["near_moon_km"])["burn_s"]
            flight["phase"] = "burning"
            if KINDS[man["kind"]].get("leaves"):
                flight["left_at"] = obs["t"]
            flight["burn_end"] = obs["t"] + seconds
            return command(sim.seq, piece(seconds), main=1, mode=mode, live=0)
        return command(sim.seq, 0.2)

    try:
        while time.time() < deadline and stats["in_a_row"] < goal["in_a_row"]:
            sim.read()
            look()
            try:
                sim.send(step())
            except moon.NotComputed as e:                    # the flight goes on; asked again after a short coast
                say({"not_computed": str(e)[:200]})
                sim.send(command(sim.seq, 60.0, mode=0))
    finally:                                                 # whatever ends the run, the flight under way is saved
        settle()
        if flight["phase"] not in ("start", "restoring"):
            over(False, "the run ended during the flight", cut=True)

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
