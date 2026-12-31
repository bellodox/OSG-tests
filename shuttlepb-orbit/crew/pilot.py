#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Training the crew to fly: body, reflex, judgement, brain.

System 0 (the plugin) holds the controls every physics step and reports the ship's state.
System 1 reflex: the state is read every half second of flight. It is put into a coarse cell (height, climb,
  east speed, peak, low side). If OSG holds a proven action for the cell, that action is flown at once.
System 1 judgement: in a new or disputed cell Laya chooses among the candidate actions. She reads what
  OSG knows about each and a one-minute forecast of it.
System 2: Granite is asked when Laya cannot tell the options apart at the furthest point reached, or the
  same failure repeats. It may call every OSG Compute tool, search OSG and run forecasts before it
  answers with any engine setting and nose angle, which becomes a new action, and a lesson.
Learning: every flight, failed ones too, gives each (cell, action) flown the best progress that followed.
  Practice restarts from saved states. Laya's decision layers are retrained on these results between flights.
"""
import argparse, bisect, json, os, queue, random, shutil, subprocess, sys, threading, time, urllib.request
from pathlib import Path

import predict
from crew import Crew, MODES, clean_policy, command_line

GOAL = "orbit: low side over 200 km, peak under 990 km, engines off"
RECORD = "flight2"                 # OSG note kind the reflex table is rebuilt from
MASTERY = 5                        # orbit flights from the pad in a row, each after a random disturbance
CRASHES = ("tipped_over", "hard_impact", "landed_again", "fuel_empty", "too_high")
TICK, COAST_TICK, DWELL = 0.5, 2.0, 2.0          # simulated seconds
HEAD = 6                           # options Laya reads at once: her question window is 192 tokens

# name: (main, hover, nose degrees, autopilot mode)
ACTIONS = {"lift": (0, 1, 0, "hold"), "coast": (0, 0, 0, "level"), "burn": (1, 0, 0, "prograde")}
ACTIONS.update({f"nose{a}": (1, 0, a, "hold") for a in (80, 65, 50, 40, 30, 20, 12, 6, 0, -8)})

EDGES = {"h": (0.01, 0.3, 1.5, 5, 12, 20, 30, 45, 60, 80, 100, 130, 170, 200, 300),     # km up
         "v": (-200, -20, 5, 50, 150, 400, 800, 1500),                                  # climb m/s
         "e": (-100, 100, 500, 1200, 2500, 4000, 5500, 6500, 7000, 7300),               # east m/s
         "p": (1, 20, 60, 100, 150, 195, 230, 300, 500, 990),                           # peak km
         "q": (-1000, 0, 150),                                                          # low side km
         "t": (5, 20, 60, 150, 400)}                                                    # s to the peak

SHARED = f"""You are the commander and flight instructor of ShuttlePB PB-01, flown from the pad at Cape Canaveral.
{GOAL}. The planet turns east; orbit needs about 7380 m/s eastward speed at 200 km.
Vehicle: empty 500 kg, full fuel 750 kg, main engine 30000 N along the nose, hover engine 15000 N upward,
exhaust velocity 50000 m/s, small wings (air matters below 80 km). Heading is always 90 (east).
Your pilot holds one action until the situation changes. You are asked when she cannot decide or keeps failing.
Use the tools to find out before you answer. One tool per reply, as JSON {{"tool": name, "args": {{}}}}:
forecast {{main,hover,nose,prograde,seconds}}: where this setting leads from the state shown to you.
search_osg {{kind,query}}: kind is lesson, manual, handbook, knowledge or calculation.
finishing_burn {{}}: speed and fuel still needed at the peak, calculated with OSG Compute.
compute_schema {{name}} and compute {{name,arguments}}: any OSG Compute tool. Tools: TOOLS
answer {{main 0..1, hover 0..1, nose -30..90, prograde true/false, lesson}}: the action to fly here and one
sentence the crew should remember."""


def phi(o):
    """How far toward orbit a state is, 0 to 1."""
    clamp = lambda x: max(0.0, min(1.0, x))
    ap, pe = o["ap_km"], o["pe_km"]
    value = (0.25 * clamp(ap / 200) + 0.15 * clamp(o["alt_m"] / 150000) + 0.45 * clamp(o.get("veast", 0) / 7400)
             + 0.15 * clamp((pe + 6370) / 6570) ** 3)
    return round(value - (0.2 if ap > 990 else 0), 4)


def cell(o):
    values = {"h": o["alt_m"] / 1000, "v": o["vspeed"], "e": o.get("veast", 0), "p": o["ap_km"], "q": o["pe_km"]}
    if o["ap_km"] >= 195 and o["vspeed"] > 0:
        values["t"] = o.get("apt_s", 0)
    key = "".join(f"{k}{bisect.bisect_right(EDGES[k], v)}" for k, v in values.items())
    return key + ("g" if o["landed"] else "")


def action_name(main, hover, nose, mode):
    for name, spec in ACTIONS.items():
        if spec == (main, hover, nose, mode):
            return name
    return f"m{main:g}h{hover:g}n{nose:g}" + ("p" if mode == "prograde" else "")


def policy(name, seconds, obs=None):
    main, hover, nose, mode = ACTIONS[name]
    return clean_policy({"name": name, "main": main, "hover": hover, "pitch0": nose, "pitch1": nose, "ramp_s": 1,
                         "heading": 90, "mode": MODES.index(mode), "max_s": seconds})


def forecast(obs, name, seconds=60):
    """State after flying one action for a while, from the crew's forecast model. Never evidence."""
    return predict.fly([policy(name, seconds)], obs)[0][-1]


class Pilot(Crew):
    def __init__(self, a):
        super().__init__(a)
        if not self.laya:
            raise SystemExit("this mode needs System 1 (Laya), and it did not load")
        self.data = Path(a.data)
        self.table, self.asked, self.advice, self.questions = {}, {}, {}, {}
        self.best_phi, self.stagnant, self.streak, self.flights_done = 0.0, 0, 0, 0
        self.signatures, self.best_saves, self.best_saves_score = {}, [], -1.0
        self.flight, self.target, self.held, self.check_done, self.can_restore = None, None, None, False, True
        self.next_kind, self.disturb, self.disturb_name = "pad", 0.0, None
        self.training, self.trained, self.rows_used, self.mastered = None, 0, 0, False
        self.consult_due = False
        self.stats = {**self.stats, "flights": 0, "orbits": 0, "reflex": 0, "laya": 0, "granite": 0, "laya_errors": 0,
                      "restores": 0, "trainings": 0, "best_phi": 0.0, "mastered": False, "best_exam_streak": 0}
        self.load_table()
        self.writes = queue.Queue()
        threading.Thread(target=self.writer, daemon=True).start()
        self.base_model = None
        heads = self.data / "laya_heads.safetensors"
        if heads.exists():
            self.load_model(self.merge_heads(heads))

    def shared_prompt(self):
        tools = ", ".join(n for n in self.compute.tools)
        return SHARED.replace("TOOLS", tools)

    # ---- OSG: the reflex table ---------------------------------------------------------
    def load_table(self):
        """Rebuilt from every flight any earlier run recorded."""
        for n in self.notes(RECORD, 10**6):
            r = json.loads(n["text"])
            for key, name, ret in r.get("steps", []):
                self.learn(key, name, ret)
            for key, name, ret in r.get("earlier", []):
                self.raise_max(key, name, ret)
            self.best_phi = max(self.best_phi, min(r.get("score", 0), 1.0))
        for n in self.notes("action2", 1000):
            r = json.loads(n["text"])
            ACTIONS[r["name"]] = tuple(r["spec"])
        self.log({"cells_loaded": len(self.table)})

    def learn(self, key, name, ret):
        n = self.table.setdefault(key, {}).setdefault(name, [0, 0.0, 0.0])
        n[0], n[1], n[2] = n[0] + 1, n[1] + ret, max(n[2], ret)

    def raise_max(self, key, name, ret):
        n = self.table.get(key, {}).get(name)
        if n:
            n[2] = max(n[2], ret)

    def value(self, key, name):
        n = self.table.get(key, {}).get(name)
        return (n[1] / n[0] + n[2]) / 2 if n else None

    def writer(self):
        """OSG writes take 0.2 s each: they happen beside the flight."""
        while True:
            job = self.writes.get()
            try:
                self.note(*job)
            except Exception as e:
                self.log({"osg_error": repr(e)})
            finally:
                self.writes.task_done()

    def keep(self, actor, kind, record):
        self.writes.put((actor, kind, record if isinstance(record, str) else
                         json.dumps(record, separators=(",", ":"))))

    # ---- System 1 ------------------------------------------------------------------------
    def decide_cell(self, obs, key):
        """The action for a cell: reflex from OSG if proven, else Laya's judgement."""
        advised = self.advice.pop(key, None)
        if advised:
            return advised, "system2"
        here = phi(obs)
        tried = {a: self.value(key, a) for a in self.table.get(key, {})}
        explore = random.random() < min(0.25, 0.02 + 0.02 * self.stagnant)
        if tried and not explore:
            best = max(tried, key=tried.get)
            if self.table[key][best][0] >= 2 and tried[best] >= min(1.0, max(here + 0.15, self.best_phi - 0.1)):
                self.stats["reflex"] += 1
                return best, "reflex"
        return self.judge(obs, key, tried, explore), "laya"

    def judge(self, obs, key, tried, explore):
        here = phi(obs)
        ahead = {}
        for name in list(ACTIONS):
            try:
                ahead[name] = forecast(obs, name)
            except Exception:
                ahead[name] = None
        score = {a: (phi(f) - (0.3 if f["event"] in ("hits_ground", "fuel_empty", "too_high") else 0)) if f else 0.0
                 for a, f in ahead.items()}
        low, high = min(score.values()), max(score.values())
        rank = {a: (s - low) / (high - low or 1) for a, s in score.items()}
        hopeful = min(1.0, max([here + 0.15, *tried.values()]))        # what an untried action may still give
        worth = {a: (tried[a] if a in tried else hopeful - 0.05) + 0.12 * rank[a] for a in ACTIONS}
        options = sorted(worth, key=worth.get, reverse=True)[:HEAD]
        if explore:                                                     # one option nobody has tried here
            fresh = [a for a in ACTIONS if a not in tried and a not in options]
            if fresh:
                options[-1] = random.choice(fresh)
        criteria = {}
        for a in options:
            f, n = ahead[a], self.table.get(key, {}).get(a)
            text = f"{f['alt_m'] / 1000:.0f}km climb{f['vspeed']:.0f} east{f['veast']:.0f} peak{f['ap_km']:.0f}" if f else "?"
            criteria[a] = text + (f" flown{n[0]} got{self.value(key, a):.2f}" if n else " new")
        state = (f"height {obs['alt_m'] / 1000:.1f}km climb {obs['vspeed']:.0f} east {obs.get('veast', 0):.0f} "
                 f"peak {obs['ap_km']:.0f}km low {obs['pe_km']:.0f}km fuel {obs['fuel_kg']:.0f} nose {obs['pitch']:.0f}. {GOAL}")
        q = {"a": {"type": "choice", "instructions": "Which action gets closest to orbit? Each shows one minute ahead "
                   "and what flying it here gave before.", "criteria": criteria}}
        began, r, p = time.time(), None, {a: 1 / len(options) for a in options}
        try:
            r = self.laya.predict(state, q)
            p = r["answers"]["a"]["probabilities"]
        except Exception as e:
            self.stats["laya_errors"] += 1
            self.log({"laya_error": repr(e)})
        took = time.time() - began
        self.stats["laya"] += 1
        top = max(p.values()) or 1
        final = {a: worth[a] + (0.25 if self.trained else 0.12) * p.get(a, 0) / top for a in options}
        choice = options[-1] if explore and options[-1] not in tried else max(final, key=final.get)
        self.questions[key] = {"state": state, "questions": q}
        self.record("system1", "laya", "pilot", {"cell": key, "state": state, "questions": q, "explore": explore},
                    {"laya": max(p, key=p.get), "probabilities": p, "flown": choice}, round(took, 3))
        if (not self.asked.get(key) and here >= max(0.2, self.best_phi - 0.03) and top < 1.2 / len(options)
                and not self.flight["consulted"]):
            advised = self.consult(obs, key, "Laya cannot tell the options apart at the furthest point reached")
            if advised:
                return advised
        return choice

    # ---- System 2 ------------------------------------------------------------------------
    def consult(self, obs, key, why):
        """Granite looks things up with any tool it wants, then answers with an action and a lesson."""
        self.asked[key] = self.asked.get(key, 0) + 1
        if self.flight:
            self.flight["consulted"] = True
        self.stats["granite"] += 1
        tried = {a: round(self.value(key, a), 2) for a in self.table.get(key, {})}
        state = {k: round(obs.get(k, 0), 1) for k in ("alt_m", "vspeed", "veast", "pitch", "fuel_kg", "ap_km", "pe_km",
                                                      "apt_s")}
        task = (f"Why you are asked: {why}.\nState: {json.dumps(state)}\nTried here (1.0 is orbit; higher is better): "
                f"{json.dumps(tried)}\nBest progress of any flight: {self.best_phi:.2f}, here: {phi(obs):.2f}.")
        tools = ["forecast", "search_osg", "finishing_burn", "compute_schema", "compute", "answer"]
        answer_schema = {"type": "object", "required": ["main", "hover", "nose", "prograde", "lesson"], "properties": {
            "main": {"type": "number"}, "hover": {"type": "number"}, "nose": {"type": "number"},
            "prograde": {"type": "boolean"}, "lesson": {"type": "string", "maxLength": 240}}}
        history = []
        try:
            for step in range(5):
                last = step == 4
                schema = {"type": "object", "required": ["tool", "args"], "properties": {
                    "tool": {"type": "string", "enum": ["answer"] if last else tools},
                    "args": answer_schema if last else {"type": "object"}}}
                text = self.llm(task + "".join(history) + ("\nAnswer now." if last else ""), 220, False, schema)
                reply = json.loads(text)
                tool, args = reply["tool"], reply.get("args") or {}
                if tool == "answer":
                    return self.adopt(obs, key, args)
                result = self.use(tool, args, obs)
                history.append(f"\nYou called {tool} {json.dumps(args)[:200]}\nResult: {json.dumps(result, default=str)[:700]}")
        except Exception as e:
            self.log({"system2_error": repr(e)})
        return None

    def use(self, tool, args, obs):
        try:
            if tool == "forecast":
                spec = self.spec(args)
                ACTIONS["probe"] = spec
                try:
                    f = forecast(obs, "probe", max(5, min(600, float(args.get("seconds", 60)))))
                finally:
                    del ACTIONS["probe"]
                result = {k: round(f[k], 1) for k in ("alt_m", "vspeed", "veast", "ap_km", "pe_km", "fuel_kg")}
                result["event"] = f["event"]
            elif tool == "search_osg":
                r = self.osg.ask({"op": "search", "kind": str(args.get("kind", "lesson")),
                                  "query": str(args.get("query", "")), "n": 3})
                result = [h["text"][:300] for h in r.get("items", [])]
            elif tool == "finishing_burn":
                result = self.finishing_from("commander", obs)
            elif tool == "compute_schema":
                result = self.compute.call("schema", {"name": args.get("name")})
            else:
                result = self.compute_call("commander", str(args.get("name")), args.get("arguments") or {})
        except Exception as e:
            result = {"error": repr(e)[:200]}
        self.record("system2", "tool:" + tool, "commander", args, result)
        return result

    @staticmethod
    def spec(args):
        num = lambda k, lo, hi: max(lo, min(hi, float(args.get(k, 0) or 0)))
        return (round(num("main", 0, 1), 2), round(num("hover", 0, 1), 2), round(num("nose", -30, 90)),
                "prograde" if args.get("prograde") else "hold")

    def adopt(self, obs, key, args):
        spec = self.spec(args)
        name = action_name(*spec)
        if name not in ACTIONS:
            ACTIONS[name] = spec
            self.keep("commander", "action2", {"name": name, "spec": spec})
        lesson = str(args.get("lesson", ""))[:240]
        if lesson:
            self.keep("commander", "lesson", f"At {obs['alt_m'] / 1000:.0f} km, peak {obs['ap_km']:.0f} km, east "
                      f"{obs.get('veast', 0):.0f} m/s: fly {name}. {lesson}")
        self.record("system2", "advice", "commander", {"cell": key}, {"action": name, "spec": spec, "lesson": lesson})
        return name

    # ---- one flight --------------------------------------------------------------------
    def new_flight(self, obs, start, prefix=()):
        self.flight = {"start": start, "prefix": list(prefix), "steps": [], "t0": obs["t"], "consulted": False,
                       "low_since": None, "changed": obs["t"], "attempt": obs["attempt"], "began": time.time(),
                       "counts": {k: self.stats[k] for k in ("reflex", "laya", "granite")}}
        self.held = None
        exam = start == "pad" and self.stats["orbits"] > 0
        self.flight["exam"] = exam
        if exam:
            self.disturb_name = "lift"             # a random hover start: the crew takes over from a new state
            self.disturb = obs["t"] + random.uniform(2, 10)
        else:
            self.disturb = 0.0

    def fly(self, obs):
        """The action now. The cell is read every tick; a new cell is decided, a known one is held."""
        f = self.flight
        if obs["t"] < self.disturb:                     # random start of an exam, not learned from
            return self.command(obs, self.disturb_name)
        key, here = cell(obs), phi(obs)
        step = f["steps"][-1] if f["steps"] else None
        if step:
            step["peak"] = max(step["peak"], here)
        coasting = self.held == "coast" and obs["alt_m"] > 100000
        stale = step and obs["t"] - f["changed"] > (150 if coasting else 45)
        if step and not stale and (key == step["key"] or obs["t"] - f["changed"] < DWELL):
            return self.command(obs, self.held)
        name, source = self.decide_cell(obs, key)
        if stale and name == self.held and source != "system2" and key == step["key"]:
            name, source = self.judge(obs, key, {name: here}, True), "laya"
        f["steps"].append({"key": key, "name": name, "source": source, "peak": here, "save": obs.get("save"),
                           "seen": {k: obs.get(k, 0) for k in ("alt_m", "vspeed", "veast", "pitch", "fuel_kg", "ap_km")}})
        f["changed"] = obs["t"]
        if name != self.held:
            self.record("system0", "command", source, obs, {"action": name, "cell": key})
        self.held = name
        return self.command(obs, name)

    def command(self, obs, name):
        return policy(name, COAST_TICK if name == "coast" and obs["alt_m"] > 100000 else TICK)

    def ended(self, obs):
        f = self.flight
        if obs["pe_km"] >= 200 and obs["ap_km"] < 990:
            return "orbit"
        if obs["vspeed"] < -300 and obs["alt_m"] < 60000 and obs["pe_km"] < 0:
            return "falling"
        if obs["ap_km"] > 990 and obs["pe_km"] < 150:
            return "peak_too_high"
        if obs["landed"] and obs["hspeed"] < 2:
            f["low_since"] = f["low_since"] or obs["t"]
            if obs["t"] - f["low_since"] > 30:
                return "stopped_on_ground"
        else:
            f["low_since"] = None
        if obs["t"] - f["t0"] > 4000:
            return "too_long"
        return None

    def finish(self, why, last, attempt):
        """Credit every action with the best progress that followed it, and keep that in OSG."""
        f, orbit = self.flight, why == "orbit"
        self.flight = None
        steps = f["steps"]
        if not steps:
            return
        final = 1.0 + 0.2 * last["fuel_kg"] / 750 if orbit else 0.0
        best, returns = final, [0.0] * len(steps)
        for i in range(len(steps) - 1, -1, -1):
            best = max(best, steps[i]["peak"])
            penalty = 0.1 if not orbit and i >= len(steps) - 3 else 0.0
            returns[i] = round(best - penalty, 3)
        score = round(max(final, max(s["peak"] for s in steps)), 3)
        rows = [[s["key"], s["name"], r] for s, r in zip(steps, returns)]
        for row in rows:
            self.learn(*row)
        earlier = [[s["key"], s["name"], score] for s in f["prefix"]]
        for row in earlier:
            self.raise_max(*row)
        self.flights_done += 1
        self.stats["flights"] += 1
        improved = score > self.best_phi + 0.005
        self.stagnant = 0 if improved else self.stagnant + 1
        self.best_phi = max(self.best_phi, min(score, 1.0))
        self.stats["best_phi"] = max(self.stats["best_phi"], score)
        if orbit:
            self.stats["orbits"] += 1
            self.keep("harness", "lesson", f"ORBIT reached: pe {last['pe_km']} km, ap {last['ap_km']} km, "
                      f"fuel {last['fuel_kg']:.0f} kg, flight {self.stats['flights']}.")
        if f["exam"]:
            self.streak = self.streak + 1 if orbit else 0
            self.stats["best_exam_streak"] = max(self.stats["best_exam_streak"], self.streak)
            self.mastered = self.streak >= MASTERY
            self.stats["mastered"] = self.mastered
        full = f["prefix"] + steps
        if score >= self.best_saves_score:
            self.best_saves, self.best_saves_score = full, score
        if improved or orbit:
            with open(self.out / "keep_attempts.txt", "a") as k:
                k.write(f"{attempt}\n")
        used = {k: self.stats[k] - f["counts"][k] for k in f["counts"]}
        summary = {"flight": self.stats["flights"], "attempt": attempt, "start": f["start"], "exam": f["exam"],
                   "end": why, "score": score, "steps": len(steps), **used,
                   "alt_km": round(last["alt_m"] / 1000, 1), "ap_km": round(last["ap_km"]),
                   "east": round(last.get("veast", 0)), "pe_km": round(last["pe_km"]), "fuel": round(last["fuel_kg"]),
                   "cells": len(self.table), "trainings": self.stats["trainings"],
                   "seconds": round(time.time() - f["began"], 1), "minutes": round((time.time() - self.started) / 60, 1)}
        with open(self.out / "flights.jsonl", "a") as out:
            out.write(json.dumps(summary) + "\n")
        print(json.dumps(summary), flush=True)
        head = {"run": self.a.run, "flight": self.stats["flights"], "end": why, "score": score}
        for i in range(0, max(len(rows), len(earlier)), 60):       # one OSG record holds about 3000 characters
            self.keep("historian", RECORD, {**head, "steps": rows[i:i + 60], "earlier": earlier[i:i + 60]})
        if last.get("ap_km", 0) >= 200 and not orbit:
            try:
                need = self.finishing_from("historian", last)
                self.keep("historian", "calculation", {"by": "historian", "inputs_h_vr_vt_mass_fuel": "flight end",
                                                       "result": need})
            except Exception as e:
                self.log({"calc_error": repr(e)})
        sign = (why, steps[max(0, len(steps) - 3)]["key"])
        self.signatures[sign] = self.signatures.get(sign, 0) + 1
        self.consult_due = not orbit and (self.signatures[sign] % 3 == 0 or (self.stagnant and self.stagnant % 6 == 0))
        self.ingest()
        self.publish_progress()
        self.train()

    # ---- where the next flight starts -----------------------------------------------------
    def plan_next(self, obs):
        """Pad, or a saved state shortly before where the best or the last flight went wrong."""
        saves = self.best_saves
        usable = [i for i, s in enumerate(saves) if s["save"] and not s["key"].endswith("g")]   # not on the ground
        practise = self.can_restore and usable and self.flights_done % 3 != 0
        if not self.check_done and self.can_restore and usable:
            practise = True
        if self.stats["orbits"] and self.streak:          # exams in a row are not interrupted
            practise = False
        if not practise:
            return None
        at = max(range(len(usable)), key=lambda i: saves[usable[i]]["peak"])            # the furthest point
        back = 1 + int(random.random() * min(len(usable), 3 + self.stagnant))
        index = usable[max(0, at - back + 1)]
        if self.consult_due:
            self.consult_due = False
            step = saves[usable[max(0, at - 2)]]
            if self.asked.get(step["key"], 0) < 3:
                seen = {**step["seen"], "pe_km": predict.orbit(step["seen"]["alt_m"], step["seen"]["vspeed"],
                                                               step["seen"]["veast"])[0],
                        "landed": 0, "hspeed": abs(step["seen"]["veast"])}
                advised = self.consult(seen, step["key"], "the same failure keeps repeating after this state")
                if advised:
                    self.advice[step["key"]] = advised
                    index = usable[max(0, at - 2)]
        return saves, index

    # ---- messages with the plugin ----------------------------------------------------------
    def request(self, obs, kind, save=()):
        (self.io / "restore.txt").write_text(" ".join([str(obs["seq"]), str(kind), *(repr(float(x)) for x in save)]))

    def send(self, seq, p):
        (self.io / "cmd.tmp").write_text(command_line(seq, p))
        end = time.time() + 30
        while True:                                 # the plugin may hold the old file for a moment
            try:
                (self.io / "cmd.tmp").replace(self.io / "cmd.txt")
                return
            except PermissionError:
                if time.time() > end:
                    raise
                time.sleep(0.001)

    def next_start(self, obs, on_pad=False):
        """The command that begins the next flight."""
        chosen = self.plan_next(obs)
        if chosen:
            saves, index = chosen
            self.target = (saves, index)
            self.request(obs, 1, saves[index]["save"])
            self.stats["restores"] += 1
            return policy("coast", 0.2)
        self.target = None
        if on_pad:
            self.new_flight(obs, "pad")
            return self.fly(obs)
        self.request(obs, 0)
        return policy("coast", 0.2)

    def respond(self, obs, attempt):
        """One observation in, one command out. Returns the command."""
        if obs["attempt"] != attempt:
            why = obs["restart"]
            if why == "restored" and self.target:
                saves, index = self.target
                self.target, seen = None, saves[index]["seen"]
                limit = {"alt_m": 5 + 0.6 * abs(seen["vspeed"]), "vspeed": 5, "veast": 5, "fuel_kg": 2}
                off = {k: round(obs.get(k, 0) - seen[k], 1) for k, v in limit.items() if abs(obs.get(k, 0) - seen[k]) > v}
                if not self.check_done:
                    self.check_done = True
                    self.record("harness", "restore_check", None, seen, {"off": off})
                    self.log({"restore_check": off or "passed"})
                if off:
                    self.can_restore, self.stats["restore_failed"] = False, off
                    self.request(obs, 0)
                    return policy("coast", 0.2)
                self.new_flight(obs, f"saved state {index}", saves[:index])
                return self.fly(obs)
            if why == "rewind":
                self.target = None
                self.new_flight(obs, "pad")
                return self.fly(obs)
            if self.flight:                      # crashed: the ship is already back on the pad
                last = self.last_obs
                self.finish("crash: " + why, last, attempt)
            return self.next_start(obs, on_pad=True)
        if self.target:                          # the restore has not happened
            self.target, self.can_restore = None, False
            self.request(obs, 0)
            return policy("coast", 0.2)
        if self.flight is None:
            if obs["event"] == "start":
                self.new_flight(obs, "pad")
                return self.fly(obs)
            return policy("coast", 0.2)
        why = self.ended(obs)
        if why:
            self.finish(why, obs, attempt)
            return policy("coast", 0.2) if self.mastered else self.next_start(obs)
        return self.fly(obs)

    def run(self):
        obs_path, seen, attempt = self.io / "obs.json", 0, None
        deadline = time.time() + self.a.minutes * 60
        self.last_obs, self.progress_at, self.started = None, 0.0, time.time()
        idle = 0
        while time.time() < deadline and not self.mastered:
            try:
                obs = json.loads(obs_path.read_text())
            except (OSError, ValueError):
                time.sleep(0.01)
                continue
            if obs["seq"] == seen:
                idle += 1
                time.sleep(0.001 if idle < 3000 else 0.05)
                continue
            seen, idle = obs["seq"], 0
            self.obs = obs
            command = self.respond(obs, attempt or obs["attempt"])
            attempt = obs["attempt"]
            self.send(obs["seq"], command)
            self.last_obs = obs
            self.stats["decisions"] += 1
        if self.flight:
            self.finish("time_up", self.last_obs, attempt)
        self.writes.join()
        self.ingest()
        self.save_air(1)
        while self.receipts:
            self.keep_receipts()
        if self.training:
            self.training[0].kill()
        self.stats["osg_notes_total"] = self.osg.ask({"op": "notes", "limit": 1})["total"]
        self.stats["cells"] = len(self.table)
        (self.out / "summary.json").write_text(json.dumps(self.stats, indent=1))
        self.progress_at = 0
        self.publish_progress()
        print(json.dumps(self.stats))

    # ---- training Laya between flights ---------------------------------------------------------
    def examples(self):
        """A question she was asked, answered by what flights later showed."""
        rows = []
        for key, q in self.questions.items():
            options = q["questions"]["a"]["criteria"]
            tried = {a: self.value(key, a) for a in options if a in self.table.get(key, {})}
            if len(tried) < 2 or max(tried.values()) - min(tried.values()) < 0.02:
                continue
            top = max(tried.values())
            p = {a: 2.718 ** ((tried[a] - top) / 0.03) if a in tried else 0.0 for a in options}
            total = sum(p.values())
            rows.append({**q, "gold": {"a": {"probabilities": {a: round(v / total, 4) for a, v in p.items()}}}})
        return rows

    def train(self):
        """Starts training beside the flights, and takes over the result when it is ready."""
        if self.training:
            process, out, started = self.training
            if process.poll() is None:
                return
            self.training = None
            seconds = round(time.time() - started)
            self.record("system1", "training_done", "harness", str(out), {"code": process.returncode}, seconds)
            if process.returncode == 0:
                self.load_model(out)
            return
        first = self.rows_used == 0
        if self.stats["flights"] < (4 if first else 1):
            return
        stored = self.data / "laya_examples.jsonl"
        rows = {json.dumps(r["state"]): r for r in
                (json.loads(x) for x in stored.read_text().splitlines())} if stored.exists() else {}
        rows.update({json.dumps(r["state"]): r for r in self.examples()})
        if len(rows) < 20 or len(rows) < self.rows_used + (0 if first else 24):
            return
        self.rows_used = len(rows)
        stored.write_text("".join(json.dumps(r) + "\n" for r in list(rows.values())[-400:]))
        batch = self.out / "train.jsonl"
        batch.write_text("".join(json.dumps(r) + "\n" for r in list(rows.values())[-120:]))
        out = self.out / f"laya{self.stats['trainings'] + self.stats.get('training_failures', 0) + 1}"
        log = open(self.out / "training.log", "a")
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).parent / "learn_laya.py"), str(batch), str(out),
             str(self.data / "laya_heads.safetensors")], stdout=log, stderr=log,
            env={**os.environ, "OMP_NUM_THREADS": "2"})
        self.training = (process, out, time.time())
        self.record("system1", "training_started", "harness", {"examples": len(rows)}, str(out))

    def merge_heads(self, heads):
        """The base model with the decision layers trained by earlier runs."""
        import learn_laya
        try:
            return learn_laya.merge(heads, self.out / "laya_carried")
        except Exception as e:
            self.log({"laya_error": repr(e)})
            return None

    def load_model(self, path):
        if not path:
            return
        import laya
        try:
            self.laya = laya.load(str(path))
            self.trained += 1
            self.stats["trainings"] += 1
            for old in self.out.glob("laya*"):               # keep only the model in use
                if old.is_dir() and old != Path(path):
                    shutil.rmtree(old, ignore_errors=True)
        except Exception as e:
            self.stats["training_failures"] = self.stats.get("training_failures", 0) + 1
            self.log({"laya_error": repr(e)})

    # ---- progress that can be read while the run is still going ----------------------------------
    def publish_progress(self):
        repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GH_TOKEN")
        if not (repo and token) or time.time() - self.progress_at < 600:
            return
        self.progress_at = time.time()
        import base64
        flights = self.out / "flights.jsonl"
        text = json.dumps({"run": self.a.run, **self.stats, "cells": len(self.table)}) + "\n"
        text += "\n".join(flights.read_text().splitlines()[-150:]) if flights.exists() else ""
        url = f"https://api.github.com/repos/{repo}/contents/shuttlepb-orbit/progress.txt"
        head = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"}
        try:
            try:
                with urllib.request.urlopen(urllib.request.Request(url + "?ref=orbit-progress", headers=head), timeout=20) as r:
                    sha = json.load(r)["sha"]
            except urllib.error.HTTPError:
                sha = None
            body = {"message": "progress", "branch": "orbit-progress", "content": base64.b64encode(text.encode()).decode()}
            if sha:
                body["sha"] = sha
            urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode(), head, method="PUT"), timeout=20)
        except Exception as e:
            self.log({"progress_error": repr(e)})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("io", "out", "data", "multi", "compute", "run"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--llm", default="http://127.0.0.1:8080")
    p.add_argument("--minutes", type=float, default=30)
    Pilot(p.parse_args()).run()
