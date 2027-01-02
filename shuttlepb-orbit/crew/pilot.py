#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Training the crew to fly: body, reflex, judgement, brain.

System 0 (the plugin) holds the controls every physics step and reports the ship's state. In training
  flights the simulator waits for the crew; in live flights it runs at clock speed and never waits.
OSG Compute works out the finishing burn at the peak and the score of every state flown; results are kept
  in OSG and reused. Near orbit the calculated burn and coast points are flown directly.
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
import argparse, bisect, json, math, os, queue, random, shutil, subprocess, sys, threading, time, urllib.request
from fractions import Fraction
from pathlib import Path

import calc
import foresee
import planning
import predict
from crew import Crew, MODES, clean_policy, command_line
from harness import Memory

GOALS = json.loads((Path(__file__).parent / "goals.json").read_text(encoding="utf-8"))
NAME = os.environ.get("ORBIT_GOAL") or "earth-orbit"
AIM = GOALS[NAME]                  # what is flown is a setting: goals.json
GOAL, LOW, PEAK = AIM["text"], AIM["low_side_km"], AIM["peak_km"]
MASTERY = AIM["live_successes"]    # live flights from the pad in a row, each after a random disturbance
predict.RE, predict.GM, predict.LOW_SIDE, predict.CEILING = AIM["radius_m"], AIM["gm"], LOW, AIM["reset_above_km"] * 1e3
calc.RE, calc.GM, calc.PE_GOAL, calc.AP_LIMIT = AIM["radius_m"], AIM["gm"], LOW * 1e3, PEAK * 1e3
CIRCULAR = math.sqrt(predict.GM / (predict.RE + LOW * 1e3))
RECORD = "flight4"                 # OSG note kind the reflex table is rebuilt from
CALCULATIONS = "calculations" if NAME == "earth-orbit" else f"calculations-{NAME}"
ALIKE = 0.97                       # similarity from which a past situation counts for the present one
TICK, COAST_TICK, DWELL = 0.5, 2.0, 2.0          # simulated seconds
WAIT_S, WAIT_WARP = 3600.0, 100                  # waiting on the pad, as a player does with time acceleration
INSTRUMENTS = ("alt_km", "climb_m_s", "level_m_s", "peak_km", "low_km", "fuel_kg")   # a plan step's end is read here
CRASHED = 0.3                      # what a flight that ended badly is worth, of what its states had reached
HEAD = 6                           # options Laya reads at once: her question window is 192 tokens

# name: (main, hover, nose degrees, autopilot mode, heading)
ACTIONS = {"lift": (0, 1, 0, "hold", 90), "climbout": (1, 1, 40, "hold", 90), "coast": (0, 0, 0, "level", 90),
           "burn": (1, 0, 0, "prograde", 90), "burn50": (0.5, 0, 0, "prograde", 90),
           "burn20": (0.2, 0, 0, "prograde", 90), "retro": (1, 0, 0, "retrograde", 90),
           "holdalt": (1, 0, 0, "hold_altitude", 90), "left30": (1, 0, 30, "hold", 80),
          "killrot": (0, 0, 0, "killrot", 90), "normal": (0, 0, 0, "normal", 90),
          "antinormal": (0, 0, 0, "antinormal", 90), "burnnormal": (1, 0, 0, "normal", 90),
          "burnantinormal": (1, 0, 0, "antinormal", 90), "wait": (0, 0, 0, "hold", 90),
           "right30": (1, 0, 30, "hold", 100)}
ACTIONS.update({f"nose{a}": (1, 0, a, "hold", 90) for a in (80, 65, 50, 40, 30, 20, 12, 6, 0, -8)})

EDGES = {"h": (0.01, 0.3, 1.5, 5, 12, 20, 30, 45, 60, 80, 100, 130, 170, 200, 300),     # km up
         "v": (-200, -20, 5, 50, 150, 400, 800, 1500),                                  # climb m/s
         "e": (-100, 100, 500, 1200, 2500, 4000, 5500, 6500, 7000, 7300),               # east m/s
         "p": (1, 20, 60, 100, 150, 195, 230, 300, 500, 990),                           # peak km
         "q": (-1000, 0, 150),                                                          # low side km
         "t": (5, 20, 60, 150, 400)}                                                    # s to the peak

SHARED = f"""You are the commander and flight instructor of ShuttlePB PB-01, flown from the pad at Cape Canaveral.
{GOAL}.
Vehicle: empty 500 kg, full fuel 750 kg, main engine 30000 N along the nose, hover engine 15000 N upward,
exhaust velocity 50000 m/s, small wings (air matters below 80 km). Heading 90 is east.
main and hover are fractions from 0 to 1. nose is degrees above the horizon, for example 40. mode is hold (fly
the nose and heading), killrot, level, prograde, retrograde, normal, antinormal or hold_altitude.
Your pilot holds one action until the situation changes. You are asked when she cannot decide or keeps failing.
Use the tools to find out before you answer. One tool per reply, as JSON {{"tool": name, "args": {{}}}}:
forecast {{main,hover,nose,heading,mode,seconds}}: where this setting leads from the state shown to you.
search_osg {{kind,query}}: kind is lesson, manual, handbook, knowledge or calculation.
finishing_burn {{}}: speed and fuel still needed at the peak, calculated with OSG Compute.
compute_schema {{name}} and compute {{name,arguments}}: any OSG Compute tool. Tools: TOOLS
answer {{main 0..1, hover 0..1, nose -30..90, heading 0..360, mode, lesson}}: the action to fly here and one
sentence the crew should remember."""


def exact(coefficients, x):
    return sum(Fraction(c) * Fraction(x) ** i for i, c in enumerate(coefficients))


def orbit_inputs(o):
    """Altitude, climb, level orbital speed, mass and fuel of a state."""
    h, fuel = o["alt_m"], o["fuel_kg"]
    return h, o["vspeed"], predict.level_speed(o), o.get("mass_kg", predict.EMPTY + fuel), fuel


def rounded(o):
    """Inputs coarse enough that agents and later runs find each other's calculations."""
    return [round(x / q) * q for x, q in zip(orbit_inputs(o), (500, 10, 10, 5, 5))]


def missing(o, f):
    """Speed still to be gained for the orbit, m/s, from the finishing-burn calculation."""
    if f.get("escaping"):
        return 10000.0
    peak = f["apoapsis_km"]
    if peak >= LOW:
        dv = 0.0 if f["periapsis_at_least_200km"] else f.get("finishing_burn_m_s", 10000.0)
    else:
        h, _, vt, *_ = orbit_inputs(o)
        at_peak = vt * (predict.RE + h) / (predict.RE + peak * 1000)
        dv = math.sqrt(2 * predict.GM / predict.RE ** 2 * 0.94 * (LOW - peak) * 1000) + max(0.0, CIRCULAR - at_peak)
    return dv + 0.3 * max(0.0, peak - PEAK)       # and what a peak above the goal will cost


def rating(o, f):
    """How far toward orbit a state is, 0 to 1: the less speed is missing, the higher."""
    if o["pe_km"] >= LOW and o["ap_km"] < PEAK:
        return 1.0
    return round(min(0.99, 1 - math.sqrt(min(missing(o, f), 10000.0) / 10000.0)), 4)


def phi(o):
    """The same worked out on the spot, for use between two ticks."""
    return rating(o, calc.finish(exact, *orbit_inputs(o)))


def along(o):
    """Level speed gained since the pad, m/s: along the path, whichever way it points by now."""
    return predict.level_speed(o) - predict.SPIN * (predict.RE + o["alt_m"]) / predict.RE


def situation(o):
    """The state as OSG compares it with past ones."""
    return [round(x, 1) for x in (o["alt_m"] / 1000, o["vspeed"], predict.level_speed(o), min(o["ap_km"], 1e5), o["pe_km"],
                                  max(0.0, o.get("apt_s", 0)))]


def cell(o):
    values = {"h": o["alt_m"] / 1000, "v": o["vspeed"], "e": along(o), "p": o["ap_km"], "q": o["pe_km"]}
    if o["ap_km"] >= LOW - 5 and o["vspeed"] > 0:
        values["t"] = o.get("apt_s", 0)
    key = "".join(f"{k}{bisect.bisect_right(EDGES[k], v)}" for k, v in values.items())
    return key + ("g" if o["landed"] else "")


def action_name(*spec):
    for name, known in ACTIONS.items():
        if known == spec:
            return name
    main, hover, nose, mode, heading = spec
    return f"m{main:g}h{hover:g}n{nose:g}-{mode}-{heading:g}"


def policy(name, seconds, obs=None):
    """The command for System 0. Headings are flown relative to the path, which is east at the pad."""
    main, hover, nose, mode, heading = ACTIONS[name]
    if obs is not None:
        heading = round((heading - 90 + predict.track(obs)) % 360, 1)
    return clean_policy({"name": name, "main": main, "hover": hover, "pitch0": nose, "pitch1": nose, "ramp_s": 1,
                         "heading": heading, "mode": MODES.index(mode), "max_s": seconds})


def readings(o):
    return {"alt_km": o["alt_m"] / 1000, "climb_m_s": o["vspeed"], "level_m_s": predict.level_speed(o),
            "peak_km": o["ap_km"], "low_km": o["pe_km"], "fuel_kg": o["fuel_kg"]}


def does(spec):
    main, hover, nose, mode, heading = spec
    return f"main {main:g}, hover {hover:g}, nose {nose:g} degrees, autopilot {mode}, heading {heading:g}"


def forecast(obs, name, seconds=60, factors=None):
    """State after flying one action for a while, from the crew's forecast model, with drag and lift
    scaled by what flights measured. Never evidence."""
    return predict.fly([policy(name, seconds)], obs, factors)[0][-1]


class Pilot(Crew):
    def __init__(self, a):
        super().__init__(a)
        if AIM.get("not_ready"):
            raise SystemExit(f"{NAME}: {AIM['not_ready']}")
        if not self.laya:
            raise SystemExit("this mode needs System 1 (Laya), and it did not load")
        self.data = Path(a.data)
        self.table, self.asked, self.advice, self.questions = {}, {}, {}, {}
        self.best_phi, self.stagnant, self.streak, self.flights_done = 0.0, 0, 0, 0
        self.best_reached, self.restore_fails = 0.0, 0
        self.repeats, self.last_end, self.best_saves, self.best_saves_score = 0, None, [], -1.0
        self.flight, self.target, self.held, self.check_done, self.can_restore = None, None, None, False, True
        self.next_kind, self.disturb, self.disturb_name = "pad", 0.0, None
        self.training, self.trained, self.rows_used, self.mastered = None, 0, 0, False
        self.failing_why = None
        self.consult_due, self.pad_flights, self.proofs, self.fresh = False, 0, [], []
        self.calcs = queue.Queue()
        self.misses = {}                       # how far forecasts were off, per action and height
        self.stats = {**self.stats, "goal": NAME, "osg_forecasts": 0, "forecasts_checked": 0, "similar": 0, "live_flights": 0, "flights": 0, "orbits": 0, "reflex": 0, "plan": 0, "laya": 0, "granite": 0, "laya_errors": 0,
                      "restores": 0, "trainings": 0, "best_phi": 0.0, "mastered": False, "best_exam_streak": 0}
        self.load_table()
        self.writes = queue.Queue()
        threading.Thread(target=self.writer, daemon=True).start()
        threading.Thread(target=self.calculator, daemon=True).start()
        self.base_model = None
        heads = self.data / "laya_heads.safetensors"
        if heads.exists():
            self.load_model(self.merge_heads(heads))
        memory = Memory.over(self.osg, a.run)
        memory.seed(memory.rules(), NAME)                   # manuals and documents, so that System 2 can ask for them
        self.pad = None
        def counted(*entry, **more):                        # every Granite reply is counted, planning too
            if entry[1] == "plan_call":
                self.stats["granite"] += 1
            self.record(*entry, **more)
        self.planner = planning.Planner(a.llm, memory, counted, self.log, NAME, GOAL,
                                        {n: does(s) for n, s in ACTIONS.items()}, INSTRUMENTS, self.rehearse_plan)

    # ---- flying ahead: the same walk for the rehearsal, the flight's checks and System 2's answer ------
    @staticmethod
    def near_orbit(o):
        return predict.level_speed(o) > 0.9 * CIRCULAR

    def walk(self, obs, spec, step=None, since=0.0, horizon=60.0, peak_was=None):
        """One action flown ahead until the goal, the end of the plan's step, trouble, or the horizon.
        Returns (end, state, seconds, best progress on the way). end: goal, over, hits_ground, too_high, fuel_empty,
        falling, peak, or None at the horizon. A step's end is found to half a second, as the flight reads it."""
        o, t, best = dict(obs), 0.0, 0.0
        powered = bool(spec[0] or spec[1])

        def after(state, seconds):
            f = self.ahead(state, spec, seconds)
            n = {k: v for k, v in state.items() if k not in ("mass_kg", "orb_speed", "apt_s", "spin", "event")}
            n.update(f)
            return n
        while t < horizon - 1e-6:
            dt = 2.0 if powered and self.near_orbit(o) else 60.0 if not powered and o["alt_m"] > 100000 else 10.0
            dt = min(dt, horizon - t)
            n = after(o, dt)
            if step and planning.met(step, readings(n), since + t + dt):
                low = 0.0
                while dt - low > 0.5:
                    mid = 0.5 * (low + dt)
                    m = after(o, mid)
                    if planning.met(step, readings(m), since + t + mid):
                        dt, n = mid, m
                    else:
                        low = mid
            o, t = n, t + dt
            best = max(best, phi(o))
            end = self.trouble(o, peak_was)
            if o["pe_km"] >= LOW and o["ap_km"] < PEAK:
                return "goal", o, t, best
            if end:
                return end, o, t, best
            if step and planning.met(step, readings(o), since + t):
                return "over", o, t, best
        return None, o, t, best

    @staticmethod
    def trouble(o, peak_was=None):
        if o.get("event") in ("hits_ground", "too_high") or o["alt_m"] > predict.CEILING:
            return "hits_ground" if o.get("event") == "hits_ground" else "too_high"
        if o.get("event") == "fuel_empty" and o["pe_km"] < LOW:
            return "fuel_empty"
        if o["vspeed"] < -300 and o["alt_m"] < 60000 and o["pe_km"] < 0:
            return "falling"
        if peak_was is not None and o["ap_km"] >= PEAK and o["ap_km"] > peak_was + 1:
            return "peak"
        return None

    # ---- the plan, rehearsed with OSG Compute before it is flown --------------------------------
    def rehearse_plan(self, steps, max_s=3000.0, wall_s=90.0):
        """The whole plan flown ahead from the pad, one action after another."""
        o, t, i, since, began = dict(self.pad), 0.0, 0, 0.0, time.time()
        best, left_ground, end = phi(o), not o.get("landed"), "the rehearsal time ran out"
        report = []                                 # what every step did
        words = {"goal": "goal reached", "hits_ground": "hit the ground", "too_high": "climbed above the height limit",
                 "fuel_empty": "the fuel ran out", "falling": "falling"}

        def state():
            return (f"height {o['alt_m'] / 1000:.0f} km, climb {o['vspeed']:.0f}, level speed {predict.level_speed(o):.0f}, "
                    f"peak {o['ap_km']:.0f} km, fuel {o['fuel_kg']:.0f} kg")
        while t < max_s and time.time() - began < wall_s:
            while i < len(steps) and planning.met(steps[i], readings(o), t - since):
                report.append(f"step {i + 1} ({planning.short(steps[i])}) " + (
                    f"did nothing: its 'until' was already true, {readings(o).get(steps[i]['until'], 0):.0f}" if t == since
                    else f"was over after {t - since:.0f} s at {state()}"))
                i, since = i + 1, t
            if i == len(steps):
                end = "all steps done, goal not reached"
                break
            if steps[i]["action"] == "wait" and o.get("landed"):
                if steps[i]["until"] != "seconds_in_step" or steps[i]["value"] > 2 * WAIT_S:
                    end = "waiting on the pad cannot bring its 'until'"
                    break
                t = since + steps[i]["value"] + TICK
                continue
            how, o, dt, high = self.walk(o, ACTIONS[steps[i]["action"]], steps[i], t - since, 60.0)
            t += dt
            best = max(best, high)
            left_ground = left_ground or not o["landed"]
            if how in words:
                end = words[how]
                break
            if left_ground and o["landed"]:
                end = "hit the ground"
                break
            if not left_ground and t - since >= 60:
                end = "never left the ground"
                break
        score = 1.0 if end == "goal reached" else round(min(0.99, 0.5 * (best + phi(o))), 4)
        if i < len(steps):
            report.append(f"step {i + 1} ({planning.short(steps[i])}) is where it ended: {end} after {t - since:.0f} s "
                          f"at {state()}")
        text = f"{'; '.join(report)}. In all: {end} after {t:.0f} s, progress {score:.2f} of 1."
        return {"score": score, "text": text}

    def plan_step(self):
        """The step the flight is at, or None without a plan."""
        steps = self.planner.steps
        if not (steps and self.flight) or self.flight.get("done"):
            return None
        return steps[min(self.flight.get("at", 0), len(steps) - 1)]

    def failing(self, obs, step):
        """Why the instruments say the plan's step must not be flown on from here, or None."""
        spec = ACTIONS[step["action"]]
        if step["action"] == "wait" and obs.get("landed") and step["until"] != "seconds_in_step":
            return "waiting on the pad cannot bring its 'until'"
        why = {"hits_ground": "it hits the ground", "too_high": "it goes above the height limit",
               "fuel_empty": "the fuel runs out short of the goal", "falling": "it falls",
               "peak": f"it pushes the peak over {PEAK:g} km"}
        try:                                    # walked, not jumped: trouble on the way may be gone 120 s on
            end, _, t, _ = self.walk(obs, spec, step, obs["t"] - self.flight["since"], 120.0, obs["ap_km"])
        except Exception as e:
            self.log({"forecast_error": repr(e), "action": step["action"]})
            return None
        # the goal or the step's end comes first: nothing is wrong. The peak moves in seconds near orbit speed and
        # is read again every 10 s, so only the next 20 s count for it
        if end in (None, "goal", "over") or (end == "peak" and t > 20):
            return None
        return why[end]

    def shared_prompt(self):
        tools = ", ".join(n for n in self.compute.tools)
        return SHARED.replace("TOOLS", tools)

    # ---- OSG: the reflex table ---------------------------------------------------------
    def load_table(self):
        """Rebuilt from every flight any earlier run recorded, with every calculation made then."""
        for n in self.notes(CALCULATIONS, 10**6):
            for inputs, result in json.loads(n["text"])["results"]:
                self.calculated[json.dumps([round(float(x), 3) for x in inputs])] = {"by": "osg", "result": result}
        for n in self.notes(RECORD, 10**6):
            r = json.loads(n["text"])
            if r.get("goal") != NAME:                  # other goals count through similar situations only
                continue
            for key, name, ret, *_ in r.get("steps", []):
                self.learn(key, name, ret)
            for key, name, ret in r.get("earlier", []):
                self.raise_max(key, name, ret)
            self.best_phi = max(self.best_phi, min(r.get("score", 0), 1.0))
            self.best_reached = max(self.best_reached, min(r.get("reached", r.get("score", 0)), 1.0))
        for n in self.notes("action2", 1000):
            r = json.loads(n["text"])
            ACTIONS[r["name"]] = tuple(r["spec"]) if len(r["spec"]) == 5 else (*r["spec"], 90)
        for n in self.notes("forecast_error", 1):
            r = json.loads(n["text"])
            if r.get("method") == "foresee-2":              # misses of an older forecast say nothing about this one
                self.misses = r["errors"]
        self.log({"cells_loaded": len(self.table), "forecast_errors_loaded": len(self.misses)})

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

    # ---- OSG Compute: shared calculations ---------------------------------------------------
    def calculator(self):
        """Calculates beside the flight, so a live flight never waits."""
        while True:
            job = self.calcs.get()
            try:
                if isinstance(job, dict):
                    self.compare(**job)
                else:
                    self.finishing("historian", *job)
            except Exception as e:
                self.log({"calc_error": repr(e)})
            finally:
                self.calcs.task_done()

    def lookup(self, inputs):
        known = self.calculated.get(json.dumps([round(float(x), 3) for x in inputs]))
        return known and known["result"]

    def keep_receipts(self, at_least=1):
        """Only the proofs that back a stored result go into OSG; every call is still in the run log.
        Storing all of them grew the repository by about 100 MB in a few minutes."""
        with self.lock:
            for old in list(self.receipts)[:-200]:
                del self.receipts[old]
        if len(self.proofs) < at_least:
            return
        with self.lock:
            proofs, self.proofs = self.proofs[:128], self.proofs[128:]
            proofs = list({p["id"]: p for p in proofs}.values())       # the same calculation can back two burns
            self.batches += 1
            name = f"orbit-{self.a.run[-11:]}-{self.batches}"
        try:
            r = self.osg.ask({"op": "compute", "name": name, "journal": self.pack(proofs)})
        except Exception as e:                          # recorded; the end of a run must not depend on it
            r = {"error": repr(e)}
        if r.get("ok"):
            self.stats["receipts_stored"] += len(proofs)
        else:
            self.log({"osg_error": r.get("error")})

    def publish(self, agent, inputs, result, receipts=()):
        if agent == "navigator":                    # the burn points flown; scores are not kept as proofs
            with self.lock:
                self.proofs += [self.receipts.pop(i) for i in receipts if i in self.receipts]
        with self.lock:
            self.fresh.append([inputs, result])
        self.share_calculations(8)

    def share_calculations(self, at_least=1):
        """Eight results to one OSG record: a record costs about 100 KB of the store however small it is."""
        while True:
            with self.lock:
                if len(self.fresh) < at_least:
                    return
                batch, self.fresh = self.fresh[:8], self.fresh[8:]
            self.keep("historian", CALCULATIONS, {"method": "orbit-finish-1 (h, climb, level speed, mass, fuel)",
                                                    "results": batch})

    def scored(self, state):
        """The score of a state, from the calculation stored in OSG."""
        result = self.lookup(rounded(state))
        return rating(state, result) if result else phi(state)

    # ---- System 1 ------------------------------------------------------------------------
    def decide_cell(self, obs, key):
        """The action for a cell: reflex from OSG if proven, else Laya's judgement."""
        advised = self.advice.pop(key, None)
        if advised:
            return advised, "system2"
        step, self.failing_why = self.plan_step(), None
        if step:
            self.failing_why = self.failing(obs, step)
            if not self.failing_why:
                self.stats["plan"] += 1
                return step["action"], "plan"
            note = (f"step {self.flight['at'] + 1} was left at height {obs['alt_m'] / 1000:.0f} km, level speed "
                    f"{predict.level_speed(obs):.0f}: {self.failing_why}")
            if not any(x.startswith(note[:18]) for x in self.flight["trace"]):
                self.flight["trace"].append(note)
        tried = {a: self.value(key, a) for a in self.table.get(key, {})}
        explore = random.random() < min(0.25, 0.02 + 0.02 * self.stagnant)     # then System 1 is asked anew
        if tried and not explore:
            best = max(tried, key=tried.get)
            if self.table[key][best][0] >= 2 and tried[best] >= self.proven():
                self.stats["reflex"] += 1
                return best, "reflex"
        near = self.alike(obs)
        if near and not explore:                        # no proof for this very cell: what worked in situations like it
            best = max(near, key=lambda a: near[a][0])
            if near[best][1] >= 3 and near[best][0] >= self.proven() and best not in tried:
                self.stats["similar"] += 1
                return best, "similar"
        return self.judge(obs, key, tried, near), "laya"

    def proven(self):
        """The value an action needs to be flown without asking: near the best flight's, on the same scale (a flight
        that ended badly counts for less, in both)."""
        return max(0.01, min(1.0, 0.9 * self.best_phi))

    def usable(self, save):
        """A saved state still fits the plan if the steps flown to reach it have not changed."""
        return save.get("flown") == self.planner.steps[:save.get("at", 0)]

    def alike(self, obs):
        """What OSG holds on situations like this one, of any cell, run and goal: action -> (value, times flown)."""
        r = self.osg.ask({"op": "similar", "state": situation(obs), "n": 40, "least": ALIKE})
        found = {}
        for h in r.get("items", []):
            if h["action"] in ACTIONS:
                weight = (h["similarity"] - ALIKE + 0.002) * (1.0 if h["goal"] == NAME else 0.5)
                found.setdefault(h["action"], []).append((weight, h["value"]))
        return {a: (sum(w * v for w, v in x) / sum(w for w, _ in x), len(x)) for a, x in found.items()}

    # ---- the forecast, solved with OSG Compute, and how far off it was ------------------------------
    @staticmethod
    def regime(spec, alt):
        return "/".join(str(x) for x in spec) + ("|air" if alt < 30000 else "|thin" if alt < 90000 else "|space")

    def ahead(self, obs, spec, seconds=60, correct=True):
        """The state after flying spec, from OSG Compute, corrected by what this forecast missed before where that has
        proved closer.
        What the method does not cover comes from the crew's own model."""
        f = foresee.fly(self.compute.call, obs, spec, seconds, predict.air_factors(self.air_table), predict.CEILING)
        if f is None:
            ACTIONS["probe"] = spec
            try:
                return forecast(obs, "probe", seconds, predict.air_factors(self.air_table))
            finally:
                del ACTIONS["probe"]
        self.stats["osg_forecasts"] += 1
        self.record("osg_compute", "forecast", "pilot", {"tool": "osg_interval", "spec": spec, "seconds": seconds,
                    "from": situation(obs)}, {k: round(f[k], 1) for k in ("alt_m", "vspeed", "veast", "pe_km", "ap_km")})
        m = self.misses.get(self.regime(spec, obs["alt_m"]))
        if correct and m and m[0] >= 10 and m[5] < 0.9 * m[4]:       # only where correcting has been closer
            for key, k in (("alt_m", 1), ("vspeed", 2), ("veast", 3)):
                f[key] += m[k] / m[0] * f["t"]
            f["hspeed"] = abs(f["veast"])
            f["pe_km"], f["ap_km"] = predict.orbit(f["alt_m"], f["vspeed"], f["veast"], f["spin"])
        return f

    def compare(self, start, spec, seconds, end):
        """Forecast against flight: the difference per second, added up per action and height."""
        f = foresee.fly(self.compute.call, start, spec, seconds, predict.air_factors(self.air_table), predict.CEILING)
        if f is None or f["event"] != "heartbeat":
            return
        off = [end["alt_m"] - f["alt_m"], end["vspeed"] - f["vspeed"], predict.level_speed(end) - predict.level_speed(f)]
        m = self.misses.setdefault(self.regime(spec, start["alt_m"]), [0, 0.0, 0.0, 0.0, 0.0, 0.0])
        left = abs(off[2] - m[3] / m[0] * seconds) if m[0] >= 5 else abs(off[2])
        # times, sums per second of height, climb and level speed, then level-speed misses without and with correction
        m[:] = [m[0] + 1, *(round(a + b / seconds, 4) for a, b in zip(m[1:4], off)), round(m[4] + abs(off[2]), 2),
                round(m[5] + left, 2)]
        self.stats["forecasts_checked"] += 1
        self.record("system1", "forecast_check", "historian", {"spec": spec, "seconds": round(seconds, 1), "alt_m": start["alt_m"]},
                    {"height_m": round(off[0], 1), "climb": round(off[1], 2), "level": round(off[2], 2)})

    def judge(self, obs, key, tried, near=None):
        """System 1 picks. Every control setting is put before it, in random order, six at a time as its question
        window allows; the picks then meet in a last question with what OSG Compute forecasts for each."""
        here = phi(obs)
        near = self.alike(obs) if near is None else near
        state = (f"height {obs['alt_m'] / 1000:.1f}km climb {obs['vspeed']:.0f} level {along(obs):.0f} "
                 f"peak {obs['ap_km']:.0f}km low {obs['pe_km']:.0f}km fuel {obs['fuel_kg']:.0f} nose {obs['pitch']:.0f}. {GOAL}")
        step = self.plan_step()
        if step:
            state += " " + planning.said(step, min(self.flight["at"], len(self.planner.steps) - 1) + 1, len(self.planner.steps))
            if self.failing_why:
                state += f" It is failing: {self.failing_why}."
        planned = step["action"] if step and not self.failing_why else None

        def text(a, f):
            main, hover, nose, mode, heading = ACTIONS[a]
            n = self.table.get(key, {}).get(a)
            t = ("PLAN " if a == planned else "") + f"main{main:g} hover{hover:g} nose{nose:g} {mode}" + (f" hdg{heading:g}" if heading != 90 else "")
            if f:
                t += (" =ORBIT" if f.get("goal") else "") + (f" >{f['alt_m'] / 1000:.0f}km climb{f['vspeed']:.0f} "
                                                            f"level{along(f):.0f} peak{f['ap_km']:.0f}")
            return t + (f" flown{n[0]} got{self.value(key, a):.2f}" if n else
                        f" like{near[a][1]} got{near[a][0]:.2f}" if a in near else " new")

        def ask(options, forecasts, part):
            criteria = {a: text(a, forecasts.get(a)) for a in options}
            q = {"a": {"type": "choice", "instructions": "Which action gets closest to the goal? Each shows its controls "
                       "and what flying it here gave before. PLAN marks the plan's action for this step.", "criteria": criteria}}
            began, p = time.time(), {a: 1 / len(options) for a in options}
            try:
                p = self.laya.predict(state, q)["answers"]["a"]["probabilities"]
            except Exception as e:
                self.stats["laya_errors"] += 1
                self.log({"laya_error": repr(e)})
            # drawn by System 1's own probabilities: even while it knows nothing, sharper as training makes it surer
            choice = random.choices(list(p), weights=[max(v, 1e-9) for v in p.values()])[0]
            self.stats["laya"] += 1
            self.questions[(key, part)] = {"state": state, "questions": q}
            self.record("system1", "laya", "pilot", {"cell": key, "state": state, "questions": q},
                        {"laya": max(p, key=p.get), "probabilities": p, "flown": choice}, round(time.time() - began, 3))
            return choice, p

        names = random.sample(list(ACTIONS), len(ACTIONS))
        groups = [names[i:i + HEAD] for i in range(0, len(names), HEAD)]
        finals = [ask(g, {}, i)[0] if len(g) > 1 else g[0] for i, g in enumerate(groups)][:HEAD]
        if planned and planned not in finals:              # the plan's action is always compared with the others
            finals = finals[:HEAD - 1] + [planned]
            random.shuffle(finals)
        ahead = {}
        for a in finals:
            try:
                if self.near_orbit(obs):              # a short burn must be seen to end in orbit, not past it
                    end, o, _, _ = self.walk(obs, ACTIONS[a])
                    ahead[a] = {**o, "goal": end == "goal"}
                else:
                    ahead[a] = self.ahead(obs, ACTIONS[a])
            except Exception as e:
                self.log({"forecast_error": repr(e), "action": a})
        choice, p = ask(finals, ahead, "last")
        if (not self.asked.get(key) and here >= max(0.2, self.best_reached - 0.03) and max(p.values()) < 1.2 / len(finals)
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
        tried = {a: round(self.value(key, a), 2) for a in self.table.get(key, {})}
        state = {k: round(obs.get(k, 0), 1) for k in ("alt_m", "vspeed", "veast", "pitch", "fuel_kg", "ap_km", "pe_km",
                                                      "apt_s")}
        task = (f"Why you are asked: {why}.\nState: {json.dumps(state)}\nTried here (1.0 is orbit; higher is better): "
                f"{json.dumps(tried)}\nFlown in similar situations (value, times): "
                f"{json.dumps({a: [round(v, 2), n] for a, (v, n) in self.alike(obs).items()})}\nBest progress of any flight: {self.best_reached:.2f}, here: {phi(obs):.2f}.")
        if self.plan_step():
            task += f"\nThe plan's step here: {json.dumps(self.plan_step())}"
        tools = ["forecast", "search_osg", "finishing_burn", "compute_schema", "compute", "answer"]
        answer_schema = {"type": "object", "required": ["main", "hover", "nose", "heading", "mode", "lesson"],
            "properties": {"main": {"type": "number"}, "hover": {"type": "number"}, "nose": {"type": "number"},
                           "heading": {"type": "number"}, "mode": {"type": "string", "enum": MODES},
                           "lesson": {"type": "string", "maxLength": 240}}}
        history, done, self.forecasts = [], set(), []
        try:
            for step in range(5):
                last = step == 4
                schema = {"type": "object", "required": ["tool", "args"], "properties": {
                    "tool": {"type": "string", "enum": ["answer"] if last else tools},
                    "args": answer_schema if last else {"type": "object"}}}
                self.stats["granite"] += 1
                text = self.llm(task + "".join(history) + ("\nAnswer now." if last else ""), 220, False, schema)
                reply = json.loads(text)
                tool, args = reply["tool"], reply.get("args") or {}
                if tool == "answer":
                    return self.adopt(obs, key, args)
                mark = tool + json.dumps(args, sort_keys=True)
                result = "You already called this. Change the arguments or answer." if mark in done else \
                    self.use(tool, args, obs)
                done.add(mark)
                history.append(f"\nYou called {tool} {json.dumps(args)[:200]}\nResult: {json.dumps(result, default=str)[:700]}")
        except Exception as e:
            self.log({"system2_error": repr(e)})
        return None

    def use(self, tool, args, obs):
        try:
            if tool == "forecast":
                spec = self.spec(args)
                end, f, t, best = self.walk(obs, spec, horizon=max(5, min(600, float(args.get("seconds", 60)))))
                self.forecasts.append(1.0 if end == "goal" else best)
                result = {k: round(f[k], 1) for k in ("alt_m", "vspeed", "veast", "ap_km", "pe_km", "fuel_kg")}
                result.update(seconds=round(t), event="in orbit" if end == "goal" else end or "flying")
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
        mode = args.get("mode") if args.get("mode") in MODES else "hold"
        return (round(num("main", 0, 1), 2), round(num("hover", 0, 1), 2), round(num("nose", -30, 90)), mode,
                round(num("heading", 0, 360)) if args.get("heading") is not None else 90)

    def adopt(self, obs, key, args):
        spec = self.spec(args)
        end, o, _, best = self.walk(obs, spec)        # an answer its own forecasts speak against is not taken
        got = 1.0 if end == "goal" else min(best, phi(o)) if end else best
        floor = max([phi(obs), *(x - 0.02 for x in self.forecasts)])
        if got < floor:
            self.record("system2", "rejected", "commander", {"cell": key, "spec": spec},
                        {"forecast": got, "needed": round(floor, 4)})
            return None
        name = action_name(*spec)
        if name not in ACTIONS:
            ACTIONS[name] = spec
            self.keep("commander", "action2", {"name": name, "spec": spec})
        lesson = str(args.get("lesson", ""))[:240]
        if len(lesson) >= 25 and " " in lesson:
            self.keep("commander", "lesson", f"At {obs['alt_m'] / 1000:.0f} km, peak {obs['ap_km']:.0f} km, east "
                      f"{obs.get('veast', 0):.0f} m/s: fly {name}. {lesson}")
        self.record("system2", "advice", "commander", {"cell": key}, {"action": name, "spec": spec, "lesson": lesson})
        return name

    # ---- one flight --------------------------------------------------------------------
    def new_flight(self, obs, start, prefix=()):
        self.flight = {"start": start, "prefix": list(prefix), "steps": [], "t0": obs["t"], "consulted": False,
                       "low_since": None, "changed": obs["t"], "attempt": obs["attempt"], "began": time.time(),
                       "counts": {k: self.stats[k] for k in ("reflex", "similar", "plan", "laya", "osg_forecasts", "granite")}}
        self.held = None
        self.pad_flights += start == "pad"
        self.flight.update(exam=False, live=False, wall=time.time(), slowest=0.0, trace=[])
        self.disturb = 0.0

    def fly(self, obs):
        """The action now. The cell is read every tick; a new cell is decided, a known one is held."""
        f = self.flight
        if obs["t"] < self.disturb:                     # random start of an exam, not learned from
            return self.command(obs, self.disturb_name)
        key, here = cell(obs), phi(obs)
        plan, moved = self.planner.steps, False
        if "at" not in f:
            f["at"], f["since"] = 0, obs["t"]
        def over(n):
            f["trace"].append(f"step {n + 1} was over at height {obs['alt_m'] / 1000:.0f} km, climb {obs['vspeed']:.0f}, "
                              f"level speed {predict.level_speed(obs):.0f}, peak {obs['ap_km']:.0f} km")
        while f["at"] < len(plan) - 1 and planning.met(plan[f["at"]], readings(obs), obs["t"] - f["since"]):
            over(f["at"])
            f["at"], f["since"], moved = f["at"] + 1, obs["t"], True
        if plan and not f.get("done") and f["at"] == len(plan) - 1 and \
                planning.met(plan[-1], readings(obs), obs["t"] - f["since"]):
            over(f["at"])
            f["done"], moved = True, True                # the plan is flown: System 1 goes on by itself
        step = f["steps"][-1] if f["steps"] else None
        if step:
            step["peak"] = max(step["peak"], here)
        powered = bool(step) and bool(step["spec"][0] or step["spec"][1])
        if not moved and powered and step["source"] == "plan" and self.plan_step() and \
                obs["t"] - max(f["changed"], f.get("checked", 0)) >= 10:
            f["checked"] = obs["t"]
            moved = bool(self.failing(obs, self.plan_step()))
        coasting = self.held == "coast" and obs["alt_m"] > 100000
        stale = step and obs["t"] - f["changed"] > (150 if coasting else 45)
        if step and not stale and not moved and (key == step["key"] or obs["t"] - f["changed"] < DWELL):
            return self.command(obs, self.held)
        name, source = self.decide_cell(obs, key)
        if stale and name == self.held and source not in ("system2", "plan") and key == step["key"]:
            name, source = self.judge(obs, key, {name: here}), "laya"
        self.step(obs, key, name, source, here)
        return self.command(obs, name)

    def step(self, obs, key, name, source, here):
        f = self.flight
        state = {k: obs[k] for k in ("alt_m", "vspeed", "veast", "hspeed", "fuel_kg", "mass_kg", "pe_km", "ap_km",
                                     "pitch", "heading", "landed", "orb_speed", "vnorth", "lat", "apt_s") if k in obs}
        self.check_forecast(state, obs["t"])
        self.calcs.put(rounded(state))              # its score, for the learning after the flight
        f["steps"].append({"key": key, "name": name, "source": source, "peak": here, "save": obs.get("save"),
                           "at": f.get("at", 0), "plan": self.planner.version,
                           "flown": [dict(s) for s in self.planner.steps[:f.get("at", 0)]],
                           "state": state, "t": obs["t"], "spec": ACTIONS[name],
                           "seen": {k: obs[k] for k in ("alt_m", "vspeed", "veast", "hspeed", "pitch", "heading", "fuel_kg", "ap_km",
                                                        "pe_km", "orb_speed", "vnorth", "lat", "apt_s") if k in obs}})
        f["changed"] = obs["t"]
        if name != self.held:
            self.record("system0", "command", source, obs, {"action": name, "cell": key})
        self.held = name

    def check_forecast(self, state, t):
        """The action that ends here: was the ship where the forecast put it?"""
        old = self.flight["steps"][-1] if self.flight["steps"] else None
        if old and 3 <= t - old["t"] <= 160 and not old["state"].get("landed") and not state.get("landed"):
            self.calcs.put({"start": old["state"], "spec": old["spec"], "seconds": t - old["t"], "end": state})

    def warp(self, obs, name):
        """Time acceleration, as a player uses it on the pad and on a long coast. The plugin refuses it with an
        engine on or in the air."""
        if name == "wait" and obs["landed"]:
            return WAIT_WARP
        far = min(x for x in (obs.get("apt_s", 0), obs.get("pet_s", 1e9)) if x >= 0) > 5 * AIM["time_acceleration"]
        return AIM["time_acceleration"] if name == "coast" and obs["alt_m"] > 200000 and far else 1

    def command(self, obs, name):
        self.speed = self.warp(obs, name)
        seconds = (WAIT_S if name == "wait" and obs["landed"] else
                   COAST_TICK * self.speed if name == "coast" and obs["alt_m"] > 100000 else TICK)
        p = policy(name, seconds, obs)
        if (obs["alt_m"] > 90000 and not obs.get("landed") and p["main"] and MODES[p["mode"]] in ("prograde", "retrograde")
                and foresee.off_path(obs, 1 if MODES[p["mode"]] == "prograde" else -1) > foresee.GATE):
            p["main"] = 0                                 # System 0: turn first, then light the engine
        return p

    def ended(self, obs):
        f = self.flight
        if obs["pe_km"] >= LOW and obs["ap_km"] < PEAK:
            return "orbit"
        if obs["vspeed"] < -300 and obs["alt_m"] < 60000 and obs["pe_km"] < 0:
            return "falling"
        if obs["landed"] and self.held == "wait":
            f["low_since"], f["t0"] = None, obs["t"]     # waiting for the launch time is not a failed flight
        elif obs["landed"] and obs["hspeed"] < 2:
            f["low_since"] = f["low_since"] or obs["t"]
            if obs["t"] - f["low_since"] > 30:
                return "stopped_on_ground"
        else:
            f["low_since"] = None
        if obs["t"] - f["t0"] > 9000:
            return "too_long"
        return None

    def finish(self, why, last, attempt):
        """Credit every action with the best progress that followed it, and keep that in OSG."""
        f, orbit = self.flight, why == "orbit"
        self.flight = None
        steps = f["steps"]
        if not steps:
            return
        self.flight = f
        self.check_forecast(last, last["t"])
        self.flight = None
        self.calcs.put(rounded(last))
        self.calcs.join()
        final = 1.0 + 0.2 * last["fuel_kg"] / 750 if orbit else 0.0
        after = [self.scored(s["state"]) for s in steps[1:]] + [self.scored(last)]
        best, returns = final, [0.0] * len(steps)
        for i in range(len(steps) - 1, -1, -1):        # half what the action led to next, half the best that followed
            best = max(best, steps[i]["peak"], after[i])
            penalty = 0.1 if not orbit and i >= len(steps) - 3 else 0.0
            returns[i] = round(0.5 * best + 0.5 * max(after[i], final) - penalty, 3)
        score = reached = round(max(final, max(s["peak"] for s in steps)), 3)
        self.best_reached = max(self.best_reached, min(reached, 1.0))
        if why not in ("orbit", "time_up"):              # a crash is not worth what it passed through
            score, returns = round(score * CRASHED, 3), [round(r * CRASHED, 3) for r in returns]
        rows = [[s["key"], s["name"], r, situation(s["state"])] for s, r in zip(steps, returns)]
        for row in rows:
            self.learn(*row[:3])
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
        if orbit and f["start"] == "pad":                 # flown from the ground in one flight: part 1 is done
            self.mastered = self.stats["mastered"] = True
            # position and speed are reported only when the goal's body is not the pad's: part 2 needs them
            (self.out / "reached.json").write_text(json.dumps({k: last[k] for k in ("r", "v", "fuel_kg") if k in last}))
        full = f["prefix"] + steps
        if score >= self.best_saves_score or not any(self.usable(s) for s in self.best_saves):
            self.best_saves, self.best_saves_score = full, score
        if improved or orbit:
            with open(self.out / "keep_attempts.txt", "a") as k:
                k.write(f"{attempt}\n")
        used = {k: self.stats[k] - f["counts"][k] for k in f["counts"]}
        used["granite_total"] = self.stats["granite"]             # planning included
        summary = {"flight": self.stats["flights"], "attempt": attempt, "start": f["start"], "exam": f["exam"],
                   "end": why, "score": score, "steps": len(steps), **used, "live": f["live"],
                   "sim_per_s": round((last["t"] - f["t0"]) / max(1e-3, time.time() - f["wall"]), 2),
                   "slowest_reply_s": round(f["slowest"], 2), "closest_missing_m_s": round(10000 * (1 - min(reached, 1)) ** 2),
                   "alt_km": round(last["alt_m"] / 1000, 1), "ap_km": round(last["ap_km"]),
                   "east": round(along(last)), "pe_km": round(last["pe_km"]), "fuel": round(last["fuel_kg"]),
                   "cells": len(self.table), "trainings": self.stats["trainings"],
                   "seconds": round(time.time() - f["began"], 1), "minutes": round((time.time() - self.started) / 60, 1)}
        with open(self.out / "flights.jsonl", "a") as out:
            out.write(json.dumps(summary) + "\n")
        print(json.dumps(summary), flush=True)
        if self.misses:
            self.keep("historian", "forecast_error", {"method": "foresee-2", "errors": self.misses})
        head = {"run": self.a.run, "goal": NAME, "flight": self.stats["flights"], "end": why, "score": score,
                "reached": reached, "scoring": 2}
        for i in range(0, max(len(rows), len(earlier)), 35):       # one OSG record holds 6000 characters
            self.keep("historian", RECORD, {**head, "steps": rows[i:i + 35], "earlier": earlier[i:i + 35]})
        self.repeats = self.repeats + 1 if why == self.last_end else 1            # the same failure again and again
        self.last_end = why
        self.consult_due = not orbit and (self.consult_due or self.repeats % 4 == 0)
        self.ingest()
        self.publish_progress()
        self.train()
        if not orbit and why != "time_up":
            flown = ", ".join(f"{s['name']} at {s['state']['alt_m'] / 1000:.0f} km" for s in steps[-10:])
            self.planner.revise(f"flight ended '{why}' after reaching plan step {f.get('at', 0) + 1}. "
                                f"{'; '.join(f['trace'][-10:])}. Last actions: {flown}. "
                                f"At the end height {last['alt_m'] / 1000:.0f} km, climb {last['vspeed']:.0f}, level speed "
                                f"{predict.level_speed(last):.0f}, peak {last['ap_km']:.0f} km, low side {last['pe_km']:.0f} km, "
                                f"fuel {last['fuel_kg']:.0f} kg.")

    # ---- where the next flight starts -----------------------------------------------------
    def plan_next(self, obs):
        """Pad, or a saved state shortly before where the best or the last flight went wrong."""
        saves = self.best_saves
        usable = [i for i, s in enumerate(saves) if s["save"] and not s["key"].endswith("g")   # not on the ground
                  and self.usable(s)]
        practise = self.can_restore and usable and self.flights_done % 3 != 0
        if not self.check_done and self.can_restore and usable:
            practise = True
        if self.stats["orbits"] and self.streak:          # exams in a row are not interrupted
            practise = False
        if not practise:
            return None
        at = max(range(len(usable)), key=lambda i: saves[usable[i]]["peak"])            # the furthest point
        # mostly close to the furthest point; the longer nothing improves, the more often far back
        back = int(random.random() ** max(1.0, 3.0 - 0.25 * self.stagnant) * (at + 1))
        index = usable[at - back]
        if self.consult_due:
            self.consult_due = False
            index = usable[random.randint(int(0.4 * at), max(int(0.4 * at), int(0.9 * at)))]     # where it can still change
            step = saves[index]
            if self.asked.get(step["key"], 0) < 3:
                seen = {**step["seen"], "landed": 0}
                advised = self.consult(seen, step["key"], "the same failure keeps repeating after this state")
                if advised:
                    self.advice[step["key"]] = advised
        return saves, index

    def restore_failed(self, save):
        """That state is not tried again; after three failures the saved states are left alone."""
        save["save"] = None
        self.restore_fails += 1
        self.can_restore = self.restore_fails < 3

    # ---- messages with the plugin ----------------------------------------------------------
    def request(self, obs, kind, save=()):
        (self.io / "restore.txt").write_text(" ".join([str(obs["seq"]), str(kind), *(repr(float(x)) for x in save)]))

    def send(self, seq, p):
        live = f" {int(bool(self.flight and self.flight['live']))} {getattr(self, 'speed', 1) if self.flight else 1}"
        (self.io / "cmd.tmp").write_text(command_line(seq, p) + live)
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
                    self.stats["restore_failed"] = off
                    self.restore_failed(saves[index])
                    self.request(obs, 0)
                    return policy("coast", 0.2)
                self.new_flight(obs, f"saved state {index}", saves[:index])
                self.flight["at"], self.flight["since"] = saves[index].get("at", 0), obs["t"]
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
            saves, index = self.target
            self.target = None
            self.restore_failed(saves[index])
            self.request(obs, 0)
            return policy("coast", 0.2)
        if self.flight is None:
            if obs["event"] == "start":
                if not self.planner.tried:                  # the simulator waits while System 2 plans
                    self.pad = obs
                    self.planner.first(f"on the pad, {json.dumps({k: round(v, 1) for k, v in readings(obs).items()})}")
                    self.publish_progress()                 # the plan can be read while the run goes on
                    self.progress_at = 0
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
            asked = time.time()
            command = self.respond(obs, attempt or obs["attempt"])
            attempt = obs["attempt"]
            self.send(obs["seq"], command)
            if self.flight and self.flight["steps"]:
                self.flight["slowest"] = max(self.flight["slowest"], time.time() - asked)
            self.last_obs = obs
            self.stats["decisions"] += 1
        if self.flight:
            self.finish("time_up", self.last_obs, attempt)
        self.calcs.join()
        self.share_calculations()
        self.writes.join()
        self.ingest()
        self.save_air(1)
        while self.proofs:
            self.keep_receipts()
        if self.training:                                 # the next part flies with what this one trained
            try:
                self.training[0].wait(300)
            except subprocess.TimeoutExpired:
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
        for (key, _), q in self.questions.items():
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
        text = json.dumps({"run": self.a.run, **self.stats, "cells": len(self.table), "plan_version": self.planner.version,
                           "plan": self.planner.steps, "plan_rehearsal": self.planner.text}) + "\n"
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
