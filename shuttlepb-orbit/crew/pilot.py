#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Training the crew to fly: body, reflex, judgement, brain.

System 0 (the plugin) puts the controls System 1 sends on the ship and shows its cockpit. It flies nothing.
  The simulator runs at clock speed, and is paused only while System 2 thinks.
System 1 reflex: the state is read into a coarse cell. When the ship enters a cell for which OSG holds a proven
  setting of the controls, it is flown at once.
System 1 judgement: otherwise, and for as long as the ship stays there, Laya reads the instruments and chooses:
  keep the controls, take a setting flown here or in a situation like this one (each shown with what OSG Compute
  forecasts for it), change one control, or read another screen. Her question window is small, so a long list is
  shown in pages and a control is chosen in steps.
System 2 (Granite): writes the flight plan, answers when asked, revises the plan and notes a lesson after a failed
  flight. It moves no control.
Learning: every flight, failed ones too, gives each (cell, setting) flown the best progress that followed.
  Practice restarts from saved states. Laya's decision layers are retrained on these results between flights.
"""
import argparse, bisect, json, math, os, queue, random, shutil, subprocess, sys, threading, time, urllib.request
from fractions import Fraction
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import calc
import planning
import far
import foresee
import predict
from crew import Crew, MODES, clean_policy
from harness import Computers, Memory, Simulator

GOALS = json.loads((Path(__file__).parent / "goals.json").read_text(encoding="utf-8"))
NAME = os.environ.get("ORBIT_GOAL") or "earth-orbit"
AIM = GOALS[NAME]                  # what is flown is a setting: goals.json
GOAL, LOW, PEAK = AIM["text"], AIM["low_side_km"], AIM["peak_km"]
FAR = AIM["target"] != "Earth"     # the goal is away from the pad's body: far.py has its instruments and forecast
predict.CEILING = AIM["reset_above_km"] * 1e3
if not FAR:
    predict.RE, predict.GM, predict.LOW_SIDE = AIM["radius_m"], AIM["gm"], LOW
    calc.RE, calc.GM, calc.PE_GOAL, calc.AP_LIMIT = AIM["radius_m"], AIM["gm"], LOW * 1e3, PEAK * 1e3
CIRCULAR = math.sqrt(predict.GM / (predict.RE + LOW * 1e3))
RECORD = "flight5"                 # OSG note kind the reflex table is rebuilt from
WAIT_S = 3600.0                    # the longest plan step of waiting on the pad that is rehearsed
CALCULATIONS = "calculations" if NAME == "earth-orbit" else f"calculations-{NAME}"
ALIKE = 0.97                       # similarity from which a past situation counts for the present one
DWELL = 2.0                                      # simulated seconds between two reflexes
CRASHED = 0.3                      # what a flight that ended badly is worth, of what its states had reached
PAGE = 6                           # options Laya reads at once: her question window is 192 tokens

BUTTONS = ("killrot", "level", "prograde", "retrograde", "normal", "antinormal", "holdalt")
LEVER_KEYS = ("main", "hover", "pitch", "yaw", "roll", "rcs_forward", "rcs_up", "rcs_right")
GROUPS = {"stick": ("turn the ship: stick and control surfaces", ("pitch", "yaw", "roll", "surf")),
          "engines": ("throttle of the main and hover engines", ("main", "hover")),
          "autopilot": ("buttons that hold the nose for you", BUTTONS),
          "thrusters": ("small thrusters that push the ship", ("rcs_forward", "rcs_up", "rcs_right")),
          "screens": ("reference, target and radios", ("ref", "tgt", "nav1", "nav2")),
          "other": ("time acceleration, undock", ("warp", "undock"))}
LEVERS = {"pitch": "stick, + nose up, - nose down", "yaw": "stick, + nose left, - nose right",
          "roll": "stick, + right wing down, - left wing down", "surf": "control surfaces follow the stick, 1 on",
          "main": "main engine, pushes along the nose", "hover": "hover engine, pushes up out of the ship's back",
          "killrot": "stop turning", "level": "hold wings level with the horizon", "prograde": "nose along the orbit",
          "retrograde": "nose against the orbit", "normal": "nose across the orbit plane",
          "antinormal": "nose across the plane, other side", "holdalt": "hover engine holds this height",
          "rcs_forward": "push forward or back", "rcs_up": "push up or down", "rcs_right": "push right or left",
          "ref": "body the screens measure from", "tgt": "body or station aimed at", "nav1": "radio 1, MHz",
          "nav2": "radio 2, MHz", "warp": "time runs this many times faster", "undock": "let go of the dock"}
SCREENS = {"flight": "air data, forces, turn rates", "orbit": "the orbit display", "target": "where the target is",
           "hud": "where the orbit markers lie from the nose", "map": "bases and radio stations",
           "controls": "where every control stands", "ahead": "look ahead: where these controls lead",
           "memory": "OSG: last flights and notes",
           "commander": "ask the commander for advice"}

EDGES = {"h": (0.01, 0.3, 1.5, 5, 12, 20, 30, 45, 60, 80, 100, 130, 170, 200, 300),     # km up
         "v": (-200, -20, 5, 50, 150, 400, 800, 1500),                                  # climb m/s
         "e": (-100, 100, 500, 1200, 2500, 4000, 5500, 6500, 7000, 7300),               # east m/s
         "p": (1, 20, 60, 100, 150, 195, 230, 300, 500, 990),                           # peak km
         "q": (-1000, 0, 150),                                                          # low side km
         "t": (5, 20, 60, 150, 400)}                                                    # s to the peak

WHERE = f"from its orbit round the Earth to the {AIM['target']}" if FAR else "from the pad at Cape Canaveral"
BEYOND = ("\nforecast shows the pass of the target, the braking it needs and the orbit round it. A burn is forecast only "
          "along the orbit (mode prograde, retrograde or normal), with the hover engine off.") if FAR else ""
FINISHING = "" if FAR else "finishing_burn {}: speed and fuel still needed at the peak, calculated with OSG Compute.\n"
SHARED = f"""You are the commander and flight instructor of ShuttlePB PB-01, flown {WHERE}.
{GOAL}.
Vehicle: empty 500 kg, full fuel 750 kg, main engine 30000 N along the nose, hover engine 15000 N upward,
exhaust velocity 50000 m/s, small wings (air matters below 80 km). Heading 90 is east.{BEYOND}
Your pilot works the real controls herself: main and hover throttles 0..1; pitch, yaw and roll stick -1..1; autopilot
buttons killrot, level, prograde, retrograde, normal, antinormal, holdalt. You move nothing: you advise, and she
decides whether to take it. Use the tools to find out before you answer. One tool per reply, as JSON
{{"tool": name, "args": {{}}}}:
forecast {{main,hover,nose,heading,mode,seconds}}: where flying so leads from the state shown to you. nose is degrees
above the horizon; mode is hold, killrot, level, prograde, retrograde, normal, antinormal or hold_altitude.
search_osg {{kind,query}}: kind is lesson, manual, handbook, knowledge or calculations.
{FINISHING}compute_schema {{name}} and compute {{name,arguments}}: any OSG Compute tool. Tools: TOOLS
answer {{main,hover,pitch,yaw,roll,buttons,say,lesson}}: the controls you advise setting now (buttons: those to be
in), one sentence to the pilot, and one sentence the crew should remember."""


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


def readings(o):
    """The instruments a plan step's end is read from."""
    return {"alt_km": o["alt_m"] / 1000, "climb_m_s": o["vspeed"], "level_m_s": predict.level_speed(o),
            "peak_km": o["ap_km"], "low_km": o["pe_km"], "fuel_kg": o["fuel_kg"]}


INSTRUMENTS = ("alt_km", "climb_m_s", "level_m_s", "peak_km", "low_km", "fuel_kg")


def step_spec(step):
    """A plan step as the forecast reads it."""
    return step["main"], step["hover"], step["nose"], step["mode"], step["heading"]


def cell(o):
    values = {"h": o["alt_m"] / 1000, "v": o["vspeed"], "e": along(o), "p": o["ap_km"], "q": o["pe_km"]}
    if o["ap_km"] >= LOW - 5 and o["vspeed"] > 0:
        values["t"] = o.get("apt_s", 0)
    key = "".join(f"{k}{bisect.bisect_right(EDGES[k], v)}" for k, v in values.items())
    return key + ("g" if o["landed"] else "")


def forecast(obs, spec, seconds=60, factors=None):
    """State after flying one setting for a while, from the crew's forecast model, with drag and lift
    scaled by what flights measured. Never evidence."""
    main, hover, nose, mode, heading = spec
    stage = clean_policy({"name": "ahead", "main": main, "hover": hover, "pitch0": nose, "pitch1": nose, "ramp_s": 1,
                          "heading": heading, "mode": MODES.index(mode), "max_s": seconds})
    return predict.fly([stage], obs, factors)[0][-1]


def buttons_in(obs):
    return [b for i, b in enumerate(BUTTONS) if obs.get("autopilot", 0) >> i & 1]


def setting_of(o):
    """Where the flying controls stand now."""
    d = {"main": o["main"], "hover": o["hover"], **dict(zip(("pitch", "yaw", "roll"), o["stick"])),
         **dict(zip(("rcs_forward", "rcs_up", "rcs_right"), o["rcs"]))}
    on = buttons_in(o)
    return {**d, **{b: float(b in on) for b in BUTTONS}}


def name_of(d):
    """A setting as the short text OSG keeps: the levers that are not at zero and the buttons that are in."""
    words = [f"{k}={round(d[k], 2):g}" for k in LEVER_KEYS if abs(d[k]) >= 0.005 and not (k == "hover" and d["holdalt"])]
    return " ".join(words + [b for b in BUTTONS if d[b]]) or "off"


def setting(name):
    d = dict.fromkeys(LEVER_KEYS + BUTTONS, 0.0)
    for word in name.split():
        if word != "off":
            key, _, value = word.partition("=")
            d[key] = float(value or 1)
    return d


def commands(d):
    return " ".join(f"{k}={v:g}" for k, v in d.items())


def spec_of(d, o):
    """A setting as the forecast reads it: the nose stays where it is, unless a button turns it along the path."""
    mode = "hold_altitude" if d["holdalt"] else next((m for m in ("prograde", "retrograde", "level") if d[m]), "hold")
    return (round(d["main"], 2), round(d["hover"], 2), round(o["pitch"]), mode,
            round((o["heading"] - predict.track(o) + 90) % 360))


def instruments(o):
    """The main instruments, always in front of her."""
    return (f"height {o['alt_m']:.0f} m, climb {o['vspeed']:.1f}, level speed {along(o):.0f}, ground {o['hspeed']:.0f} m/s; "
            f"pitch {o['pitch']:.0f} bank {o['bank']:.0f} heading {o['heading']:.0f}, turning {o['rate']:.3f} rad/s; "
            f"controls {name_of(setting_of(o))}; fuel {o['fuel_kg']:.0f} kg; peak {o['ap_km']:.0f} low "
            f"{o['pe_km']:.0f} km; {'on the ground' if o['landed'] else 'in the air'}")


def brief(value, limit=400):
    """A reading as compact text: rounded numbers, cut to what Laya can read."""
    def short(x):
        if isinstance(x, float):
            return round(x, 2)
        if isinstance(x, dict):
            return {k: short(v) for k, v in x.items()}
        return [short(v) for v in x] if isinstance(x, list) else x
    return json.dumps(short(value), separators=(",", ":"))[:limit]


def arrived(o):
    return far.in_orbit(o) if FAR else o["pe_km"] >= LOW and o["ap_km"] < PEAK


def horizon_of(spec, o=None):
    """How far one look ahead goes: far from the pad's body a coast changes little in a minute, and in a rehearsal
    (o given) it goes hours at a time while the target is far."""
    if not FAR or spec[0] or spec[1]:
        return 60.0
    return 3600.0 if o is None else 21600.0 if o["tgt_dist_km"] > far.NEAR_KM else 900.0


if FAR:                                            # the same pilot, the other goal's instruments
    INSTRUMENTS, readings, cell, situation, phi = far.INSTRUMENTS, far.readings, far.cell, far.situation, far.progress

    def instruments(o):
        return far.instruments(o, name_of(setting_of(o)))


RETHINK_EVERY = 3    # failed flights before Granite rethinks the plan: each rethink costs about 20 minutes
STUCK_S = 300             # seconds of real time without progress after which she may ask the commander again


class Pilot(Crew):
    def __init__(self, a):
        super().__init__(a)
        if AIM.get("not_ready"):
            raise SystemExit(f"{NAME}: {AIM['not_ready']}")
        if not self.laya:
            raise SystemExit("this mode needs System 1 (Laya), and it did not load")
        self.data = Path(a.data)
        cores = max(1, min(4, os.cpu_count() or 1))         # one Compute server per core: her forecasts side by side
        self.compute = Computers(Path(a.compute), self.data / "compute" / "shared.sqlite", cores, self.record,
                                 first=self.compute)
        self.beside, self.counting = ThreadPoolExecutor(cores), threading.Lock()
        self.table, self.questions = {}, {}
        self.best_phi, self.stagnant, self.flights_done = 0.0, 0, 0
        self.best_reached, self.restore_fails = 0.0, 0
        self.best_saves, self.best_saves_score = [], -1.0
        self.flight, self.target, self.held, self.check_done, self.can_restore = None, None, None, False, True
        self.waiting, self.screen, self.recalled, self.did = None, "controls", "", []
        self.training, self.trained, self.rows_used, self.mastered = None, 0, 0, False
        self.proofs, self.fresh = [], []
        self.calcs = queue.Queue()
        self.misses = {}                       # how far forecasts were off, per setting and height
        self.stats = {**self.stats, "goal": NAME, "osg_forecasts": 0, "forecasts_checked": 0, "similar": 0, "flights": 0,
                      "orbits": 0, "reflex": 0, "laya": 0, "commands": 0, "laya_errors": 0, "restores": 0,
                      "trainings": 0, "best_phi": 0.0, "best_ap_km": 0, "mastered": False}
        self.load_table()
        self.writes = queue.Queue()
        threading.Thread(target=self.writer, daemon=True).start()
        threading.Thread(target=self.calculator, daemon=True).start()
        self.base_model = None
        heads = self.data / "laya_heads.safetensors"
        if heads.exists():
            self.load_model(self.merge_heads(heads))
        self.memory = Memory.over(self.osg, a.run)
        self.memory.seed(self.memory.rules(), LEVERS, NAME)  # manuals and documents, for recall
        self.sim = Simulator(a.io)
        (self.sim.io / "hold").unlink(missing_ok=True)       # never start held by an earlier run
        self.advice, self.asked, self.consult_due, self.pad = None, {}, False, None
        self.repeats, self.last_end, self.held_s = 0, None, 0.0
        self.failures = []                                   # failed flights Granite has not rethought yet
        self.home, self.going_home, self.at_home = None, False, False
        self.stats.update(granite=0, consults=0, advice_taken=0, advice_refused=0)

        def counted(*entry, **more):                        # every Granite reply is counted, planning too
            if entry[1] == "plan_call":
                self.stats["granite"] += 1
            self.record(*entry, **more)
        self.planner = planning.Planner(a.llm, self.memory, counted, self.log, NAME, GOAL, MODES, INSTRUMENTS,
                                        self.rehearse_plan)

    @contextmanager
    def paused(self):
        """The simulator stands still while System 2 thinks; the plugin lets it go after its own time limit."""
        path, began = self.sim.io / "hold", time.time()
        path.write_text("")
        try:
            yield
        finally:
            path.unlink(missing_ok=True)
            self.held_s += time.time() - began

    # ---- flying ahead: the same walk for the rehearsal, the flight's checks and System 2's answer ------
    @staticmethod
    def near_orbit(o):
        return predict.level_speed(o) > 0.9 * CIRCULAR

    def walk(self, obs, spec, horizon=60.0, step=None, since=0.0, peak_was=None):
        """One setting flown ahead until the goal, the end of a plan's step, trouble, or the horizon. Returns (end,
        state, seconds, best progress on the way). end: goal, over, hits_ground, too_high, fuel_empty, falling, peak,
        or None at the horizon. A step's end is found to half a second."""
        o, t, best = dict(obs), 0.0, 0.0
        powered = bool(spec[0] or spec[1])

        def after(state, seconds):
            n = {k: v for k, v in state.items() if k not in ("mass_kg", "orb_speed", "apt_s", "spin", "event")}
            n.update(self.ahead(state, spec, seconds))
            return n
        while t < horizon - 1e-6:
            if FAR:
                dt = horizon_of(spec, o if step else None)
            else:
                dt = 2.0 if powered and self.near_orbit(o) else 60.0 if not powered and o["alt_m"] > 100000 else 10.0
            dt = min(dt, horizon - t)
            n = after(o, dt)
            if step and planning.met(step, readings(n), since + t + dt):
                low = 0.0
                while dt - low > (0.5 if not FAR else 5.0 if powered else 60.0):
                    mid = 0.5 * (low + dt)
                    m = after(o, mid)
                    if planning.met(step, readings(m), since + t + mid):
                        dt, n = mid, m
                    else:
                        low = mid
            o, t = n, t + dt
            best = max(best, phi(o))
            end = self.trouble(o, peak_was)
            if arrived(o):
                return "goal", o, t, best
            if end:
                return end, o, t, best
            if step and planning.met(step, readings(o), since + t):
                return "over", o, t, best
        return None, o, t, best

    # ---- the plan: rehearsed, followed, checked --------------------------------------
    def rehearse_plan(self, steps, max_s=3000.0, wall_s=90.0):
        """The whole plan flown ahead from the pad, one step after another."""
        o, t, i, since, began = dict(self.pad), 0.0, 0, 0.0, time.time()
        best, left_ground, end = phi(o), not o.get("landed"), "the rehearsal time ran out"
        report = []                                 # what every step did
        words = {"goal": "goal reached", "hits_ground": "hit the ground", "too_high": "climbed above the height limit",
                 "fuel_empty": "the fuel ran out", "falling": "falling"}

        def state():
            if FAR:
                return far.state_text(o)
            return (f"height {o['alt_m'] / 1000:.0f} km, climb {o['vspeed']:.0f}, level speed {predict.level_speed(o):.0f}, "
                    f"peak {o['ap_km']:.0f} km, fuel {o['fuel_kg']:.0f} kg")
        while t < (864000.0 if FAR else max_s) and time.time() - began < wall_s:
            while i < len(steps) and planning.met(steps[i], readings(o), t - since):
                report.append(f"step {i + 1} ({planning.short(steps[i])}) " + (
                    f"did nothing: its 'until' was already true, {readings(o).get(steps[i]['until'], 0):.0f}" if t == since
                    else f"was over after {t - since:.0f} s at {state()}"))
                i, since = i + 1, t
            if i == len(steps):
                end = "all steps done, goal not reached"
                break
            spec = step_spec(steps[i])
            if o.get("landed") and not (spec[0] or spec[1]):         # waiting on the pad
                if steps[i]["until"] != "seconds_in_step" or steps[i]["value"] > 2 * WAIT_S:
                    end = "waiting on the pad cannot bring its 'until'"
                    break
                t = since + steps[i]["value"] + 0.2
                continue
            try:
                how, o, dt, high = self.walk(o, spec, horizon_of(spec, o), steps[i], t - since)
            except Exception as e:                       # a step this forecast cannot fly: Granite is told why
                end = f"it could not be forecast: {str(e)[:120]}"
                break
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
        if not (steps and self.flight) or self.flight["done"]:
            return None
        return steps[min(self.flight["at"], len(steps) - 1)]

    def follow(self, obs):
        """Keeps the checklist: which step of the plan the instruments say it is at, and whether it leads to trouble."""
        f, plan = self.flight, self.planner.steps
        f["at"] = min(f["at"], max(0, len(plan) - 1))           # a saved state may come from a longer, earlier plan

        def over(n):
            if FAR:
                f["trace"].append(f"step {n + 1} was over: {far.state_text(obs)}")
                return
            f["trace"].append(f"step {n + 1} was over at height {obs['alt_m'] / 1000:.0f} km, climb {obs['vspeed']:.0f}, "
                              f"level speed {predict.level_speed(obs):.0f}, peak {obs['ap_km']:.0f} km")
        while f["at"] < len(plan) - 1 and planning.met(plan[f["at"]], readings(obs), obs["t"] - f["since"]):
            over(f["at"])
            f["at"], f["since"], f["failing"] = f["at"] + 1, obs["t"], None
        if plan and not f["done"] and f["at"] == len(plan) - 1 and \
                planning.met(plan[-1], readings(obs), obs["t"] - f["since"]):
            over(f["at"])
            f["done"], f["failing"] = True, None
        step = self.plan_step()
        if step and obs["t"] - f["checked"] >= 10:
            f["checked"], f["failing"] = obs["t"], self.failing(obs, step)

    def failing(self, obs, step):
        """Why the forecast says the plan's step must not be flown on from here, or None."""
        why = {"hits_ground": "it hits the ground", "too_high": "it goes above the height limit",
               "fuel_empty": "the fuel runs out short of the goal", "falling": "it falls",
               "peak": f"it pushes the peak over {PEAK:g} km"}
        try:
            end, _, t, _ = self.walk(obs, step_spec(step), 120.0, step, obs["t"] - self.flight["since"], obs["ap_km"])
        except Exception as e:
            self.log({"forecast_error": repr(e)})
            return None
        if end in (None, "goal", "over") or (end == "peak" and t > 20):
            return None
        return why[end]

    @staticmethod
    def trouble(o, peak_was=None):
        if FAR and o["fuel_kg"] <= 1 and not arrived(o):
            return "fuel_empty"
        if o.get("event") in ("hits_ground", "too_high") or o["alt_m"] > predict.CEILING:
            return "hits_ground" if o.get("event") == "hits_ground" else "too_high"
        if o.get("event") == "fuel_empty" and o["pe_km"] < LOW:
            return "fuel_empty"
        if o["vspeed"] < -300 and o["alt_m"] < 60000 and o["pe_km"] < 0:
            return "falling"
        if peak_was is not None and o["ap_km"] >= PEAK and o["ap_km"] > peak_was + 1:
            return "peak"
        return None

    def shared_prompt(self):
        tools = ", ".join(n for n in self.compute.tools)
        manual = (Path(__file__).parent.parent / "flight-manual.md").read_text(encoding="utf-8")
        brief = manual.split("\n## Briefing for this ship", 1)[1].split("\n## ")[0]     # advice is given from it too
        return SHARED.replace("TOOLS", tools) + "\nBRIEFING for this ship" + brief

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
    def reflex(self, obs, key):
        """The proven setting for the situation the ship has just entered, from OSG; (None, None) without one."""
        tried = {a: self.value(key, a) for a in self.table.get(key, {})}
        if random.random() < min(0.25, 0.02 + 0.02 * self.stagnant):     # then System 1 is asked anew
            return None, None
        if tried:
            best = max(tried, key=tried.get)
            if self.table[key][best][0] >= 2 and tried[best] >= self.proven():
                self.stats["reflex"] += 1
                return best, "reflex"
        near = self.alike(obs)
        if near:                                 # no proof for this very cell: what worked in situations like it
            best = max(near, key=lambda a: near[a][0])
            if near[best][1] >= 3 and near[best][0] >= self.proven() and best not in tried:
                self.stats["similar"] += 1
                return best, "similar"
        return None, None

    def proven(self):
        """The value an action needs to be flown without asking: near the best flight's, on the same scale (a flight
        that ended badly counts for less, in both)."""
        return max(0.01, min(1.0, 0.9 * self.best_phi))

    def alike(self, obs):
        """What OSG holds on situations like this one, of any cell, run and goal: action -> (value, times flown)."""
        r = self.osg.ask({"op": "similar", "state": situation(obs), "n": 40, "least": ALIKE})
        found = {}
        for h in r.get("items", []):
            if h["goal"] == NAME:
                weight = h["similarity"] - ALIKE + 0.002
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
        if FAR:
            f = far.ahead(self.compute.call, obs, spec, seconds)
            with self.counting:
                self.stats["osg_forecasts"] += 1
            self.record("osg_compute", "forecast", "pilot", {"tool": "osg_mission", "spec": spec, "seconds": seconds,
                        "from": situation(obs)}, {k: round(f[k], 1) for k in ("pass_km", "tgt_dist_km", "fuel_kg")})
            return f
        f = foresee.fly(self.compute.call, obs, spec, seconds, predict.air_factors(self.air_table), predict.CEILING)
        if f is None:
            return forecast(obs, spec, seconds, predict.air_factors(self.air_table))
        with self.counting:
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

    def ask(self, question, options, state):
        """One question to Laya. Her pick is drawn by her own probabilities: while she knows little she tries
        things, and the draw sharpens as training makes her surer. None when she cannot answer."""
        began = time.time()
        try:
            r = self.laya.predict(state, {"q": {"type": "choice", "instructions": question, "criteria": options}})
            p = r["answers"]["q"].get("probabilities") or {r["answers"]["q"]["choice"]: 1.0}
            self.last_p = p
            choice = random.choices(list(p), weights=[max(v, 1e-9) for v in p.values()])[0]
        except Exception as e:                               # recorded, never silent
            self.stats["laya_errors"] += 1
            self.log({"laya_error": repr(e)})
            return None
        took = time.time() - began
        self.stats["system1_calls"] += 1
        self.stats["system1_seconds"] = round(self.stats["system1_seconds"] + took, 2)
        self.record("system1", "laya", "pilot", {"state": state, "instructions": question, "criteria": options},
                    {"probabilities": p, "flown": choice}, round(took, 3))
        return choice if choice in options else None

    def choose(self, question, options, state):
        """One of any number of options, a page at a time."""
        names = list(options)
        while len(names) > PAGE:
            page = names[:PAGE - 1]
            pick = self.ask(question, {**{n: options[n] for n in page}, "more": "show the other choices"}, state)
            if pick != "more":
                return pick
            names = names[PAGE - 1:]
        if len(names) == 1:
            return names[0]
        return self.ask(question, {n: options[n] for n in names}, state)

    # ---- what she reads --------------------------------------------------------
    def look_ahead(self, obs, spec):
        """Where a setting leads, forecast with OSG Compute; the three distances side by side."""
        spans = (600, 3600, 21600) if FAR and not (spec[0] or spec[1]) else (10, 60, 300)

        def reach(seconds):
            try:
                return self.walk(obs, spec, seconds), None
            except Exception as e:
                return None, e
        out = []
        for walked, failed in self.beside.map(reach, spans):
            if failed:
                self.log({"forecast_error": repr(failed)})
                out.append(str(failed)[:90])
                break
            end, o, t, _ = walked
            out.append(f"{t:.0f}s: {end or 'flying'} " + (far.state_text(o) if FAR else
                       f"{o['alt_m'] / 1000:.1f}km climb {o['vspeed']:.0f} level {along(o):.0f} peak {o['ap_km']:.0f}"))
            if end:
                break
        return "; ".join(out)

    def reading(self, obs):
        """The screen she last chose, as it stands now."""
        s = obs.get("screens", {})
        if self.screen == "flight":
            return brief({k: obs.get(k) for k in ("mach", "airspeed", "aoa", "slip", "dynp_pa", "lift_n", "drag_n",
                                                  "thrust_n", "mass_kg", "pitch_rate", "yaw_rate", "roll_rate")})
        if self.screen == "orbit":
            return brief(s.get("orbit"))
        if self.screen == "target":
            return brief(s.get("target") or "no target chosen")
        if self.screen == "hud":
            return brief(s.get("hud_up_left_deg"))
        if self.screen == "map":
            return brief({"lon_lat": [obs.get("lon"), obs.get("lat")], "bases": s.get("map_bases_lon_lat_km_bearing"),
                          "radios": s.get("radios")})
        if self.screen == "memory":
            return self.recalled
        if self.screen == "ahead":
            return self.look_ahead(obs, spec_of(setting_of(obs), obs))
        return brief({"stick": obs.get("stick"), "surf": obs.get("surfaces"), "rcs": obs.get("rcs"),
                      "warp": obs.get("warp"), "ref": obs.get("ref"), "tgt": obs.get("tgt_selected")})

    def recall(self, obs):
        """What OSG holds that is nearest to the present readings, and how the last flights ended."""
        found = self.memory.graphrag(f"{GOAL}. {instruments(obs)}", 300)
        path = self.out / "flights.jsonl"
        last = [json.loads(x) for x in path.read_text().splitlines()[-2:]] if path.exists() else []
        self.recalled = brief({"flights": [{k: f[k] for k in ("end", "alt_km", "ap_km", "pe_km")} for f in last],
                               "notes": [i["decision"][:150] for i in found[:2]]})

    # ---- what she does ---------------------------------------------------------
    def values(self, name, obs):
        """The settings one control can take: label -> (value, what it is)."""
        if name in BUTTONS:
            on = name in buttons_in(obs)
            return {"release": (0, "button out")} if on else {"press": (1, "button in")}
        if name in ("main", "hover"):
            marks = (0, 0.2, 0.4, 0.6, 0.8, 1)
        elif name in ("pitch", "yaw", "roll") or name.startswith("rcs_"):
            marks = (-1, -0.3, 0, 0.3, 1)
        elif name == "surf":
            marks = (0, 1)
        elif name == "warp":
            marks = (1, 10, 100, 1000)
        elif name == "undock":
            marks = (1,)
        elif name in ("ref", "tgt"):
            return {b: (b, "the usual one" if b == "-" else "body") for b in ["-", *obs.get("bodies", [])]}
        else:                                               # a radio dial, turned from where it stands
            radios = obs.get("screens", {}).get("radios") or []
            i = int(name[-1]) - 1
            at = radios[i]["mhz"] if i < len(radios) else 108.0
            return {f"{step:+g}": (round(at + step, 2), f"to {at + step:.2f} MHz") for step in (-1, -0.05, 0.05, 1)}
        return {f"{m:g}": (m, f"set {m:g}") for m in marks}

    def control(self, obs, state):
        """One control and its value; None when she could not say."""
        group = self.choose("Which controls?", {k: v[0] for k, v in GROUPS.items()}, state)
        if not group:
            return None
        name = self.choose("Which control?", {k: LEVERS[k] for k in GROUPS[group][1]}, state)
        if not name:
            return None
        values = self.values(name, obs)
        pick = self.choose(f"{name} to? {LEVERS[name]}", {k: v[1] for k, v in values.items()}, state)
        return (name, values[pick][0]) if pick else None

    def judge(self, obs, key):
        """One decision of System 1. Returns (the setting flown from now, the command to send or None)."""
        present = name_of(setting_of(obs))
        if self.flight and phi(obs) > self.flight["top"] + 0.01:
            self.flight["top"], self.flight["rose_at"] = phi(obs), time.time()
        tried = {a: self.value(key, a) for a in self.table.get(key, {})}
        near = self.alike(obs)
        advice = self.offered(key)
        known = [a for a in {*tried, *near} if a != present and not (advice and a == advice["name"])]
        room = 2 if advice else 3                       # her question holds six options
        labels = {"keep": present, **{f"s{i + 1}": a for i, a in enumerate(random.sample(known, min(room, len(known))))}}
        if advice and advice["name"] != present:
            labels["commander"] = advice["name"]
        state = {"goal": GOAL, "now": instruments(obs)}
        step = self.plan_step()
        if step:
            state["plan"] = planning.said(step, self.flight["at"] + 1, len(self.planner.steps))
            if self.flight["failing"]:
                state["plan"] += f" It is failing: {self.flight['failing']}."
        if advice:
            state["commander"] = advice["say"]
        state.update({self.screen: self.reading(obs), "you_did": "; ".join(self.did[-4:]) or "nothing yet"})

        def text(a):
            n = self.table.get(key, {}).get(a)
            try:
                spec = spec_of(setting(a), obs)
                _, f, _, _ = self.walk(obs, spec, horizon_of(spec))
                ahead = (f" >pass{f['pass_km']:.0f}km brake{f['capture_m_s']:.0f}" if FAR else
                         f" >{f['alt_m'] / 1000:.0f}km up{f['vspeed']:.0f} v{along(f):.0f} pk{f['ap_km']:.0f}")
            except Exception as e:
                self.log({"forecast_error": repr(e), "action": a})
                ahead = ""
            gave = (f" got{self.value(key, a):.2f}x{n[0]}" if n else
                    f" like{near[a][0]:.2f}x{near[a][1]}" if a in near else " new")
            return a + gave + ahead                 # Laya cuts a long option: what tells them apart comes first
        said = self.beside.map(text, labels.values())          # one forecast each, side by side
        criteria = {k: ("keep: " if k == "keep" else "") + t for k, t in zip(labels, said)}
        criteria.update({"change": "change one control", "look": "read a screen or ask the commander"})
        question = "Which gets closest to the goal?"        # about 16 tokens is all that is left beside six options
        self.last_p = {}
        pick = self.ask(question, criteria, state)
        self.stats["laya"] += 1
        self.questions[(key, tuple(labels.values()))] = {
            "state": state, "questions": {"a": {"type": "choice", "instructions": question, "criteria": criteria}},
            "actions": labels}
        if advice:
            advice["left"] -= 1
            if pick == "commander" or advice["name"] == present and pick == "keep":
                self.judged(True)
            elif advice["left"] <= 0:
                self.judged(False)
        # she cannot tell the options apart at the furthest point reached: the commander is asked for her
        unsure = (self.last_p and max(self.last_p.values()) < 1.2 / len(criteria) and self.may_ask(key)
                  and phi(obs) >= max(0.1 if FAR else 0.2, self.best_reached - 0.03))
        stuck = self.stuck()                          # on the pad too: a loop of looks asks for nothing by itself
        if (unsure or stuck) and not self.advice:
            self.advice = self.consult(obs, key, f"no progress for {STUCK_S // 60} minutes; my last actions: "
                                       f"{', '.join(self.did[-4:])}" if stuck else
                                       "I cannot tell my options apart at the furthest point we reached")
        if pick == "look":
            screen = self.choose("Read which?", SCREENS, state)
            if screen == "commander":
                if self.may_ask(key):
                    self.advice = self.consult(obs, key, "advice on what to do now") or self.advice
                else:
                    self.did.append("commander already asked")
            elif screen:
                self.screen = screen
                if screen == "memory":
                    self.recall(obs)
                self.did.append(f"read {screen}")
            return present, None
        if pick == "change":
            change = self.control(obs, state)
            if not change:
                return present, None
            name, value = change
            text_ = f"{name}={value}"
            self.did.append(text_)
            d = setting_of(obs)
            if name in d:
                d[name] = float(value)
                if name in BUTTONS and value and name != "holdalt":      # as the buttons release each other
                    d.update({b: 0.0 for b in BUTTONS
                              if b not in (name, "holdalt") and {b, name} != {"killrot", "level"}})
            return name_of(d), text_
        if pick in labels and pick != "keep":
            self.did.append(labels[pick])
            return labels[pick], commands(setting(labels[pick]))
        return present, None

    # ---- System 2 ------------------------------------------------------------------------
    def may_ask(self, key):
        """Once per situation, and once per flight while flying: every question stops the clock and costs minutes.
        A stuck flight may ask again."""
        f = self.flight
        return self.stuck() or not self.asked.get(key) and not (f and f["consulted"])

    def stuck(self):
        """No progress for STUCK_S since the last answer."""
        f = self.flight
        return bool(f) and time.time() - max(f["rose_at"], f.get("asked_at", 0)) >= STUCK_S

    # ---- the crew's messages, as OSG Multi records: each side acts on what it reads there ---------
    def tell(self, actor, kind, message, answers=()):
        """One message, linked in Multi to the ones it answers."""
        r = self.osg.ask({"op": "note", "run": self.a.run, "actor": actor, "kind": kind, "text": json.dumps(message),
                          "requires": [{k: x[k] for k in ("elementId", "version")} for x in answers]})
        if not r["ok"]:
            raise RuntimeError(f"OSG Multi: {r['error']}")
        return r

    def heard(self, kind, sent):
        """The message just sent, as the other side reads it in Multi."""
        for n in self.notes(kind, 1):
            if n["elementId"] == sent["elementId"]:
                return {**json.loads(n["text"]), "elementId": n["elementId"], "version": n["version"]}
        raise RuntimeError(f"OSG Multi did not deliver the {kind} message")

    def consult(self, obs, key, why):
        """The pilot asks over the radio; Granite looks things up with any tool it wants and advises. The advice is
        offered to her with the next decision; it moves no control."""
        self.asked[key] = self.asked.get(key, 0) + 1
        if self.flight:
            self.flight["consulted"], self.flight["asked_at"] = True, time.time()
        self.stats["consults"] += 1
        try:
            call = self.heard("consult", self.tell("pilot", "consult", {"why": why, "instruments": instruments(obs)}))
            verdicts = [json.loads(n["text"]) for n in self.notes("judged", 3)]
        except Exception as e:                          # a lost message must not end the flight
            self.log({"radio_error": repr(e)[:200]})
            return None
        tried = {a: round(self.value(key, a), 2) for a in self.table.get(key, {})}
        task = (f"Your pilot asks: {call['why']}.\nInstruments: {call['instruments']}\n"
                + ("What she did with your last advice: " + "; ".join(f"{v['verdict']} {v['setting']}" for v in verdicts)
                   + ".\n" if verdicts else "") + f"Tried here (1.0 is orbit; higher is better): "
                f"{json.dumps(tried)}\nFlown in similar situations (value, times): "
                f"{json.dumps({a: [round(v, 2), n] for a, (v, n) in self.alike(obs).items()})}\nBest progress of any "
                f"flight: {self.best_reached:.2f}, here: {phi(obs):.2f}.")
        if self.plan_step():
            task += f"\nThe plan's step here: {planning.short(self.plan_step())}"
        tools = ["forecast", "search_osg", *([] if FAR else ["finishing_burn"]), "compute_schema", "compute", "answer"]
        answer = {"type": "object", "required": ["main", "hover", "pitch", "yaw", "roll", "buttons", "say", "lesson"],
                  "properties": {**{k: {"type": "number"} for k in ("main", "hover", "pitch", "yaw", "roll")},
                                 "buttons": {"type": "array", "items": {"type": "string", "enum": list(BUTTONS)}},
                                 "say": {"type": "string", "maxLength": 160},
                                 "lesson": {"type": "string", "maxLength": 240}}}
        history, done = [], set()
        with self.paused():
            try:
                for step in range(8):
                    last = step == 7
                    schema = {"type": "object", "required": ["tool", "args"], "properties": {
                        "tool": {"type": "string", "enum": ["answer"] if last else tools},
                        "args": answer if last else {"type": "object"}}}
                    self.stats["granite"] += 1
                    text = self.llm(task + "".join(history) + ("\nAnswer now." if last else ""), planning.THINK + 500,
                                    True, schema)
                    reply = json.loads(text)
                    tool, args = reply["tool"], reply.get("args") or {}
                    if tool == "answer":
                        return self.advise(obs, key, args, call)
                    mark = tool + json.dumps(args, sort_keys=True)
                    result = "You already called this. Change the arguments or answer." if mark in done else \
                        self.use(tool, args, obs)
                    done.add(mark)
                    history.append(f"\nYou called {tool} {planning.cut(json.dumps(args), 600)}\nResult: "
                                   f"{planning.cut(json.dumps(result, default=str), 3000)}")
            except Exception as e:
                self.log({"system2_error": repr(e)})
            finally:
                if self.flight:
                    self.flight["asked_at"] = time.time()      # the wait is counted from the answer
        return None

    def use(self, tool, args, obs):
        try:
            if tool == "forecast":
                end, f, t, _ = self.walk(obs, self.spec(args), max(5, min(600, float(args.get("seconds", 60)))))
                result = {k: round(f[k], 1) for k in (("tgt_dist_km", "tgt_speed", "pass_km", "pass_in_s", "capture_m_s",
                          "tgt_ecc", "tgt_pe_km", "tgt_ap_km", "fuel_kg") if FAR else
                          ("alt_m", "vspeed", "veast", "ap_km", "pe_km", "fuel_kg"))}
                result.update(seconds=round(t), event="in orbit" if end == "goal" else end or "flying")
            elif tool == "search_osg":
                r = self.osg.ask({"op": "search", "kind": str(args.get("kind", "lesson")),
                                  "query": str(args.get("query", "")), "n": 3})
                result = [planning.cut(h["text"], 900) for h in r.get("items", [])]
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

    def advise(self, obs, key, args, call):
        """Granite's answer as advice to the pilot, over the radio and into OSG."""
        num = lambda k, lo: round(max(lo, min(1.0, float(args.get(k, 0) or 0))), 2)
        d = {**dict.fromkeys(LEVER_KEYS + BUTTONS, 0.0), "main": num("main", 0.0), "hover": num("hover", 0.0),
             **{k: num(k, -1.0) for k in ("pitch", "yaw", "roll")},
             **{b: 1.0 for b in args.get("buttons") or [] if b in BUTTONS}}
        name, says = name_of(d), str(args.get("say", ""))[:160]
        got = self.heard("advice", self.tell("commander", "advice", {"setting": name, "say": says}, [call]))
        name, says = got["setting"], got["say"]
        lesson = str(args.get("lesson", ""))[:240]
        if len(lesson) >= 25 and " " in lesson:
            self.keep("commander", "lesson", f"At {obs['alt_m'] / 1000:.0f} km, peak {obs['ap_km']:.0f} km, level speed "
                      f"{along(obs):.0f} m/s, the commander advised {name}. {lesson}")
        self.record("system2", "advice", "commander", {"cell": key}, {"setting": name, "say": says, "lesson": lesson})
        self.did.append("commander advised")
        return {"name": name, "say": says, "key": None, "left": 3, "sent": got}

    def offered(self, key):
        """The advice that stands for this situation, if any."""
        return self.advice if self.advice and self.advice["key"] in (None, key) else None

    def judged(self, took):
        """The pilot's verdict on the commander's advice, linked to it."""
        advice, self.advice = self.advice, None
        self.stats["advice_taken" if took else "advice_refused"] += 1
        try:
            self.tell("pilot", "judged", {"verdict": "took" if took else "refused", "setting": advice["name"]},
                      [advice["sent"]])
        except Exception as e:
            self.log({"radio_error": repr(e)[:200]})

    def after_failure(self, f, why, steps, last):
        """After several failed flights, with the clock stopped: Granite revises the plan and says what to remember.
        A crew with no plan yet gets one at once."""
        flown = ", ".join(f"{s['name']} at {s['state']['alt_m'] / 1000:.0f} km" for s in steps[-10:])
        report = (f"flight ended '{why}' after reaching plan step {f['at'] + 1}. {'; '.join(f['trace'][-10:])}. Last "
                  f"settings: {flown}. At the end height {last['alt_m'] / 1000:.0f} km, climb {last['vspeed']:.0f}, level "
                  f"speed {predict.level_speed(last):.0f}, peak {last['ap_km']:.0f} km, low side {last['pe_km']:.0f} km, "
                  f"fuel {last['fuel_kg']:.0f} kg.")
        self.failures.append(report)
        if self.planner.steps and len(self.failures) < RETHINK_EVERY:
            return
        if len(self.failures) > 1:
            report = f"{len(self.failures)} flights failed, latest first: " + " | ".join(reversed(self.failures))
        self.failures = []
        with self.paused():
            self.planner.revise(report)
            try:
                self.stats["granite"] += 1
                lesson = self.llm(f"A {report}\nIn one sentence: what should the crew remember for the next flight?",
                                  planning.THINK + 120, True).strip()[:240]
                if len(lesson) >= 25:
                    self.keep("commander", "lesson", f"Flight {self.stats['flights']} ended '{why}'. {lesson}")
            except Exception as e:
                self.log({"system2_error": repr(e)})

    # ---- one flight --------------------------------------------------------------------
    def new_flight(self, obs, start, prefix=()):
        self.flight = {"start": start, "prefix": list(prefix), "steps": [], "t0": obs["t"], "low_since": None,
                       "changed": obs["t"], "attempt": obs["attempt"], "began": time.time(), "wall": time.time(),
                       "slowest": 0.0, "cell": None, "reflex_at": -1e9, "consulted": False, "trace": [],
                       "top": 0.0, "rose_at": time.time(),
                       "at": prefix[-1].get("at", 0) if prefix else 0, "since": obs["t"], "done": False,
                       "checked": -1e9, "failing": None,
                       "counts": {k: self.stats[k] for k in ("reflex", "similar", "laya", "osg_forecasts")}}
        self.held, self.did, self.screen = None, [], "controls"

    def fly(self, obs):
        """A proven reflex when the ship enters a new cell, else Laya looks and decides, as long as it stays."""
        f = self.flight
        key, here = cell(obs), phi(obs)
        if f["steps"]:
            f["steps"][-1]["peak"] = max(f["steps"][-1]["peak"], here)
        self.follow(obs)
        if key != f["cell"] and obs["t"] - f["reflex_at"] >= DWELL and not self.offered(key):
            f["cell"] = key
            name, source = self.reflex(obs, key)
            if name:
                f["reflex_at"] = obs["t"]
                if name != name_of(setting_of(obs)):
                    self.send(obs, commands(setting(name)))
                    self.did.append(f"reflex {name}")
                return self.step(obs, key, name, source, here)
        name, command = self.judge(obs, key)
        if command:
            self.send(obs, command)
        last = f["steps"][-1] if f["steps"] else None
        if not last or (key, name) != (last["key"], last["name"]) or obs["t"] - f["changed"] > 45:
            self.step(obs, key, name, "laya", here)

    def step(self, obs, key, name, source, here):
        f = self.flight
        state = {k: obs[k] for k in ("alt_m", "vspeed", "veast", "hspeed", "fuel_kg", "mass_kg", "pe_km", "ap_km",
                                     "pitch", "heading", "landed", "orb_speed", "vnorth", "lat", "apt_s",
                                     *(far.KEYS if FAR else ())) if k in obs}
        if not FAR:                                 # the crew's air model and finishing burn are the pad body's
            self.check_forecast(state, obs["t"])
            self.calcs.put(rounded(state))          # its score, for the learning after the flight
        spec = spec_of(setting(name), obs)
        f["steps"].append({"key": key, "name": name, "source": source, "peak": here, "save": obs.get("save"),
                           "at": f["at"], "here": here,
                           "state": state, "t": obs["t"], "spec": spec,
                           "seen": {k: obs[k] for k in ("alt_m", "vspeed", "veast", "fuel_kg") if k in obs}})
        f["changed"] = obs["t"]
        if name != self.held:
            self.record("system0", "command", source, obs, {"setting": name, "cell": key})
        self.held = name

    def check_forecast(self, state, t):
        """The action that ends here: was the ship where the forecast put it?"""
        old = self.flight["steps"][-1] if self.flight["steps"] else None
        if old and 3 <= t - old["t"] <= 160 and not old["state"].get("landed") and not state.get("landed"):
            self.calcs.put({"start": old["state"], "spec": old["spec"], "seconds": t - old["t"], "end": state})

    def ended(self, obs):
        f = self.flight
        if FAR:
            return far.ended(obs, (obs["t"] - f["t0"]) / 86400)
        if obs["pe_km"] >= LOW and obs["ap_km"] < PEAK and obs["main"] == 0 and obs["hover"] == 0:
            return "orbit"
        if obs["vspeed"] < -300 and obs["alt_m"] < 60000 and obs["pe_km"] < 0:
            return "falling"
        if obs["landed"] and obs.get("warp", 1) > 1 and obs["t"] - f.setdefault("wait_from", obs["t"]) < 86400:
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
        if not FAR:
            self.flight = f
            self.check_forecast(last, last["t"])
            self.flight = None
            self.calcs.put(rounded(last))
        self.calcs.join()
        final = 1.0 + 0.2 * last["fuel_kg"] / 750 if orbit else 0.0
        after = ([s["here"] for s in steps[1:]] + [phi(last)] if FAR else
                 [self.scored(s["state"]) for s in steps[1:]] + [self.scored(last)])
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
            low, peak = (last["tgt_pe_km"], last["tgt_ap_km"]) if FAR else (last["pe_km"], last["ap_km"])
            self.keep("harness", "lesson", f"ORBIT of {AIM['target']} reached: pe {low} km, ap {peak} km, "
                      f"fuel {last['fuel_kg']:.0f} kg, flight {self.stats['flights']}.")
        if orbit and f["start"] == "pad":                 # flown from the ground in one flight: part 1 is done
            self.mastered = self.stats["mastered"] = True
            # position and speed are reported only when the goal's body is not the pad's: part 2 needs them
            (self.out / "reached.json").write_text(json.dumps({k: last[k] for k in ("r", "v", "fuel_kg") if k in last}))
        full = f["prefix"] + steps
        if score >= self.best_saves_score or not any(s["save"] for s in self.best_saves):
            self.best_saves, self.best_saves_score = full, score
        if improved or orbit:
            with open(self.out / "keep_attempts.txt", "a") as k:
                k.write(f"{attempt}\n")
        used = {k: self.stats[k] - f["counts"][k] for k in f["counts"]}
        summary = {"flight": self.stats["flights"], "attempt": attempt, "start": f["start"],
                   "end": why, "score": score, "steps": len(steps), **used,
                   "sim_per_s": round((last["t"] - f["t0"]) / max(1e-3, time.time() - f["wall"]), 2),
                   "slowest_reply_s": round(f["slowest"], 2), "closest_missing_m_s": round(10000 * (1 - min(reached, 1)) ** 2),
                   "alt_km": round(last["alt_m"] / 1000, 1), "ap_km": round(last["ap_km"]),
                   "east": round(along(last)), "pe_km": round(last["pe_km"]), "fuel": round(last["fuel_kg"]),
                   "cells": len(self.table), "trainings": self.stats["trainings"],
                   "seconds": round(time.time() - f["began"], 1), "minutes": round((time.time() - self.started) / 60, 1)}
        if FAR:
            summary["target"] = far.state_text(last)
        with open(self.out / "flights.jsonl", "a") as out:
            out.write(json.dumps(summary) + "\n")
        print(json.dumps(summary), flush=True)
        if self.misses:
            self.keep("historian", "forecast_error", {"method": "foresee-2", "errors": self.misses})
        head = {"run": self.a.run, "goal": NAME, "flight": self.stats["flights"], "end": why, "score": score,
                "reached": reached, "scoring": 2}
        for i in range(0, max(len(rows), len(earlier)), 20):       # one OSG record holds 6000 characters
            self.keep("historian", RECORD, {**head, "steps": rows[i:i + 20], "earlier": earlier[i:i + 20]})
        self.repeats = self.repeats + 1 if why == self.last_end else 1            # the same failure again and again
        self.last_end = why
        self.consult_due = not orbit and (self.consult_due or self.repeats % 4 == 0)
        self.advice = None
        self.ingest()
        self.publish_progress()
        self.train()
        if not orbit and why != "time_up":
            self.after_failure(f, why, steps, last)

    # ---- where the next flight starts -----------------------------------------------------
    def plan_next(self, obs):
        """Pad, or a saved state shortly before where the best or the last flight went wrong."""
        saves = self.best_saves
        usable = [i for i, s in enumerate(saves) if s["save"] and not s["key"].endswith("g")]   # not on the ground
        practise = self.can_restore and usable and self.flights_done % 3 != 0
        if not self.check_done and self.can_restore and usable:
            practise = True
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
                advised = self.consult({**obs, **step["seen"], **step["state"]}, step["key"],
                                       "the same failure keeps repeating after this state")
                if advised:
                    self.advice = {**advised, "key": step["key"]}
        return saves, index

    def restore_failed(self, save):
        """That state is not tried again; after three failures the saved states are left alone."""
        save["save"] = None
        self.restore_fails += 1
        self.can_restore = self.restore_fails < 3

    # ---- messages with the plugin ----------------------------------------------------------
    def request(self, obs, kind, save=()):
        self.sim.send(" ".join([str(obs["attempt"]), str(kind), *(repr(float(x)) for x in save)]), "restore.txt")
        self.waiting = time.time()

    def go_home(self, obs):
        """Back to where this goal's flights start: the orbit the crew reached."""
        self.going_home = True
        self.request(obs, 2, self.home)

    def start_over(self, obs):
        return self.go_home(obs) if FAR else self.request(obs, 0)

    def find_home(self, obs):
        """Once, for a goal away from the pad: lift the height limit and note where its flights start."""
        path = os.environ.get("ORBIT_REACHED")
        if path:
            d = json.loads(Path(path).read_text())
            self.home, self.at_home = [0.0, *d["r"], *d["v"], d["fuel_kg"]], True
        else:
            self.home = far.start_numbers(self.compute.call, obs)
        self.request(obs, 3, [AIM["reset_above_km"]])
        self.waiting = None                              # this request does not restart the ship

    def send(self, obs, text):
        self.sim.send(f"{obs['attempt']} {text}\n")
        self.stats["commands"] += 1

    def next_start(self, obs, on_pad=False):
        """Starts the next flight: from a saved state, or on the pad."""
        chosen = self.plan_next(obs)
        if chosen:
            saves, index = chosen
            self.target = (saves, index)
            self.request(obs, 1, saves[index]["save"])
            self.stats["restores"] += 1
            return
        self.target = None
        if FAR:
            self.go_home(obs)
        elif on_pad:
            self.new_flight(obs, "pad")
        else:
            self.request(obs, 0)

    def respond(self, obs, attempt):
        """One look at the instruments, and what is done about it."""
        if obs["attempt"] != attempt:
            why, self.waiting = obs["restart"], None
            if self.going_home and why == "restored":
                self.going_home, self.at_home = False, True
                return                               # the next look plans (once) and starts the flight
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
                    return self.start_over(obs)
                return self.new_flight(obs, f"saved state {index}", saves[:index])
            if why == "rewind" and not FAR:
                self.target = None
                return self.new_flight(obs, "pad")
            if self.flight:                      # crashed: the ship is already back on the pad
                self.finish("crash: " + why, self.last_obs, attempt)
            return self.next_start(obs, on_pad=True)
        if self.waiting:                         # asked to be put back; the instruments go on meanwhile
            if time.time() - self.waiting < 5:
                return
            self.waiting = None
            if self.target:
                saves, index = self.target
                self.target = None
                self.restore_failed(saves[index])
            return self.start_over(obs)
        if self.flight is None:
            if FAR and self.home is None:
                return self.find_home(obs)
            if FAR and not self.at_home:
                return self.go_home(obs)
            if not self.planner.tried:                  # the simulator waits while System 2 plans
                self.pad = dict(obs)
                with self.paused():
                    self.planner.first(f"on the pad, {json.dumps({k: round(v, 1) for k, v in readings(obs).items()})}")
                self.progress_at = 0
                self.publish_progress()                 # the plan can be read while the run goes on
            self.new_flight(obs, "pad")
        why = self.ended(obs)
        if why:
            self.finish(why, obs, attempt)
            if not self.mastered:
                self.next_start(obs)
            return
        self.fly(obs)

    def run(self):
        attempt = None
        deadline = time.time() + self.a.minutes * 60
        self.last_obs, self.progress_at, self.started = None, 0.0, time.time()
        while time.time() < deadline and not self.mastered:
            obs = self.sim.read()
            if FAR:
                obs = far.facts(self.compute.call, obs)
            self.obs = obs
            asked, stood = time.time(), self.held_s
            self.respond(obs, attempt or obs["attempt"])
            attempt = obs["attempt"]
            if self.flight and self.flight["steps"]:
                self.flight["slowest"] = max(self.flight["slowest"], time.time() - asked - (self.held_s - stood))
            self.last_obs = obs
            self.stats["decisions"] += 1
            self.stats["best_ap_km"] = max(self.stats["best_ap_km"], round(obs["ap_km"]))
            self.publish_progress()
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
            asked = q["questions"]["a"]
            tried = {k: self.value(key, a) for k, a in q["actions"].items() if a in self.table.get(key, {})}
            if len(tried) < 2 or max(tried.values()) - min(tried.values()) < 0.02:
                continue
            top = max(tried.values())
            p = {k: 2.718 ** ((tried[k] - top) / 0.03) for k in tried}
            total = sum(p.values())
            ranked = {**asked, "criteria": {k: asked["criteria"][k] for k in tried}}   # "change" and "look" stay as they were
            rows.append({"state": q["state"], "questions": {"a": ranked},
                         "gold": {"a": {"probabilities": {k: round(v / total, 4) for k, v in p.items()}}}})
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
        text = json.dumps({"run": self.a.run, **self.stats, "cells": len(self.table), "now_did": self.did[-20:],
                           "plan_version": self.planner.version, "plan": self.planner.steps,
                           "plan_rehearsal": self.planner.text}) + "\n"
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
