#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""ShuttlePB crew.

System 0 is the plugin: it flies one policy at a time. System 1 is Laya: it selects what each agent
looks up in OSG, whom to consult, whether to refine a known plan or escalate, and what to do when a
stage ends unexpectedly. System 2 is Granite behind llama-server: the commander-pilot creates a whole
flight plan with ranges for the values it is unsure of. Navigator, engineer and historian are OSG
lookups and calculations; one of them thinks with Granite only when a plan misses orbit on paper.
Calculations carry the rest: predict.py tries the values inside those ranges, every agent's own OSG
Compute server bounds a share of the chosen flight, and the drag and lift the simulator
reports in flight calibrate the forecast.
OSG Multi keeps knowledge, manual, policies, plans, predictions, evidence, air measurements and lessons.
Predictions are never evidence: only the simulator decides."""
import argparse, hashlib, itertools, json, math, os, re, subprocess, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import calc
import physics
import predict

MISSION = """MISSION: fly ShuttlePB PB-01 from the pad at Cape Canaveral to an Earth orbit with
periapsis at least 200 km, apoapsis under 990 km and engines off. Vehicle: empty 500 kg, full fuel
750 kg, main engine 30000 N along the nose, hover engine 15000 N along ship up, exhaust velocity
50000 m/s, small wings (air matters below 80 km). You fly with the same controls and instruments as a player. You do not steer step by step: you write a
FLIGHT PLAN of 1 to 7 stages flown in order by System 0.
Stage fields: main 0..1, hover 0..1; mode, one of hold, killrot, level, prograde, retrograde,
normal, antinormal, hold_altitude (autopilot buttons; hold = fly your pitch, heading, bank); heading
0..360 (90 = nose east); pitch0 and pitch1 (nose above horizon, -90..90; moves over ramp_s seconds);
bank -180..180; rcs_forward, rcs_up, rcs_right -1..1 (small translation thrusters); until and value:
  altitude_m, apoapsis_km, periapsis_km (reached), time_s (seconds, up to 3600), climb_stops
  (value 0), time_to_apoapsis_s (ends when that few seconds remain to apoapsis).
Main engine pushes along the nose. Hover engine pushes along ship up: with heading 90, nose up tilts
it backward and accelerates you WEST; nose down accelerates you east.
Instruments: veast, vnorth (negative veast = moving WEST), hspeed (size only), vspeed, airspeed,
mach, aoa, slip, pitch, bank, heading, rates, altitude, air pressure and density, lift, drag, thrust,
fuel, mass, lon, lat, orbital speed, apoapsis, periapsis, time to each, eccentricity, inclination.
The planet turns east (408 m/s at the pad); orbit needs veast of about +7380 m/s at 200 km.
Nothing cuts your engines for you.
hold_altitude keeps the altitude where the stage starts and ignores your hover value: on the pad the
ship stays down. prograde and retrograde roll the ship 90 degrees, so the hover engine then pushes
sideways: use the main engine there. A stage that does not move on the ground for 20 s ends. Take-off
from the wheels is possible: main 1 and nose up, the nose rises once there is airspeed.
While a stage flies, the instruments are checked every 20 s (60 s when coasting). On a warning
(pushed west, periapsis falling under thrust, falling into the air, short of fuel)
you are asked for a new plan from that moment, as often as needed.
The flight restarts on the pad, with all knowledge kept, when the ship tips over, hits the ground
over 10 m/s, lands again after 60 s, empties its tanks out of orbit, or passes 1000 km.
`similar_past` is what earlier flights did from a situation like yours and what it gained;
`lessons` are from OSG. `osg_compute` in your input is calculated exactly from the instruments: the apoapsis you are heading
to, the speed still to add there to reach orbit, its fuel and burn time, and when to start it. Its
`physics` part tells from flown steps up to which altitude the air still pushed on the ship."""

PLAN_HELP = """A stage in `blocks` was flown in the simulator and worked. To fly it again unchanged, write
{"use":"<its id>"} in place of that stage. When your plan revises an earlier one, first fill "revision":
failed (what went wrong), because (why it happened), change (what this plan does differently).
`calculated` lists whole climbs that OSG calculations forecast to reach orbit from here: to fly one,
write its write_stages as your stages; you may also change or mix them.
hold_altitude CANNOT take off: on the pad it keeps the ship on the ground. Never use it in the first
stage from the pad; use mode hold there.
Write one plan as JSON. Use "vary" for up to 3 values you are unsure of: give stage
number (from 1), field (pitch0, pitch1, ramp_s or value) and a low and high bound. OSG calculations
will try many values inside your bounds, so choose the structure and sensible bounds; do not
calculate trajectories yourself. Format example only, not a solution:
{"name":"hop","why":"test","stages":[{"main":0,"hover":1,"pitch0":0,"pitch1":0,"ramp_s":1,
"until":"altitude_m","value":200},{"main":0,"hover":0,"pitch0":0,"pitch1":0,"ramp_s":1,
"until":"climb_stops","value":0}],"vary":[{"stage":1,"field":"value","low":100,"high":400}]}"""

ROLES = {
    "navigator": "Track altitude, speeds, apoapsis and periapsis. Say what the next policy must do.",
    "engineer": "Check numbers with OSG Compute, watch fuel, attitude and air pressure, set limits.",
    "historian": "Compare with earlier policies and their outcomes. Say what worked and what failed.",
}

# name: (low, high, default)
NUMBERS = {"pitch0": (-90, 90, 0), "pitch1": (-90, 90, 0), "ramp_s": (1, 600, 1), "heading": (0, 360, 90),
           "main": (0, 1, 0), "hover": (0, 1, 0), "max_s": (0.2, 3600, 20), "until_alt_m": (0, 1e6, 0),
           "until_ap_km": (0, 990, 0), "until_pe_km": (0, 990, 0), "max_dynp_pa": (0, 1e7, 0),
           "min_vspeed": (-1e5, 1e4, -1e5), "pre_alt_min": (-1e3, 1e6, -1e3), "pre_alt_max": (-1e3, 2e6, 2e6),
           "mode": (0, 7, 0), "bank": (-180, 180, 0), "rcs_forward": (-1, 1, 0), "rcs_up": (-1, 1, 0),
           "rcs_right": (-1, 1, 0), "until_apt_s": (0, 1e6, 0)}
# autopilot buttons; "hold" means fly the stage's pitch, heading and bank
MODES = ["hold", "killrot", "level", "prograde", "retrograde", "normal", "antinormal", "hold_altitude"]
UNTIL = {"altitude_m": ("until_alt_m", "altitude_reached"), "apoapsis_km": ("until_ap_km", "apoapsis_reached"),
         "periapsis_km": ("until_pe_km", "periapsis_reached"), "climb_stops": ("min_vspeed", "vspeed_limit"),
         "time_s": ("max_s", "heartbeat"),
         "time_to_apoapsis_s": ("until_apt_s", "apoapsis_time_reached")}
_NUM = {"type": "number"}
REVISION = ("failed", "because", "change")
STAGE_SCHEMA = {"type": "object", "required": ["main", "hover", "pitch0", "pitch1", "ramp_s", "until", "value"],
    "properties": {"main": _NUM, "hover": _NUM, "pitch0": _NUM, "pitch1": _NUM, "ramp_s": _NUM,
                   "until": {"type": "string", "enum": list(UNTIL)}, "value": _NUM,
                   "mode": {"type": "string", "enum": MODES}, "heading": _NUM, "bank": _NUM,
                   "rcs_forward": _NUM, "rcs_up": _NUM, "rcs_right": _NUM}}


def plan_schema(blocks, revising):
    """The reply format: stages may name a stored block; a revision must say what, why and the change."""
    stage = STAGE_SCHEMA
    if blocks:
        stage = {"anyOf": [STAGE_SCHEMA, {"type": "object", "required": ["use"],
                                          "properties": {"use": {"type": "string", "enum": list(blocks)}}}]}
    properties = {"name": {"type": "string", "maxLength": 24}, "why": {"type": "string", "maxLength": 160},
                  "stages": {"type": "array", "minItems": 1, "maxItems": 7, "items": stage},
                  "vary": {"type": "array", "maxItems": 3, "items": {
                      "type": "object", "required": ["stage", "field", "low", "high"],
                      "properties": {"stage": {"type": "integer"},
                                     "field": {"type": "string", "enum": ["pitch0", "pitch1", "ramp_s", "value"]},
                                     "low": _NUM, "high": _NUM}}}}
    if revising:                                          # first, so the reasons are written before the stages
        text = {"type": "string", "minLength": 8, "maxLength": 160}
        properties = {"revision": {"type": "object", "required": list(REVISION),
                                   "properties": {k: text for k in REVISION}}, **properties}
    return {"type": "object", "required": [k for k in properties], "properties": properties}


def revision_of(raw):
    """The complete reason for a revision from a model reply, or None."""
    r = raw.get("revision") if isinstance(raw, dict) else None
    if not isinstance(r, dict) or not all(isinstance(r.get(k), str) and r[k].strip() for k in REVISION):
        return None
    return {k: r[k].strip()[:160] for k in REVISION}


THINK = 300          # matches --reasoning-budget in run.ps1
CHECK_BURN, CHECK_COAST = 20, 60      # sim seconds between instrument checks while a stage flies
AGENTS = [*ROLES, "commander"]


def clean_policy(raw):
    p = {"name": str(raw.get("name") or "policy")[:40], "why": str(raw.get("why") or "")[:300]}
    for k, (lo, hi, default) in NUMBERS.items():
        v = raw.get(k)
        p[k] = min(max(v, lo), hi) if isinstance(v, (int, float)) and v == v else default
    if raw.get("pre_landed") in (0, 1):
        p["pre_landed"] = raw["pre_landed"]
    return p


def clean_plan(raw, blocks={}):
    """Bounded plan from a model reply, or None."""
    num = lambda v, d=0.0: float(v) if isinstance(v, (int, float)) and math.isfinite(v) else d
    given = [x for x in raw.get("stages") or [] if isinstance(x, dict)][:7]
    if any("use" in x and x["use"] not in blocks for x in given):
        return None                                       # an unknown block must not be dropped silently
    given = [{**blocks[x["use"]], "block": x["use"]} if "use" in x else x for x in given]
    stages = [x for x in given if x.get("until") in UNTIL]
    if not stages:
        return None
    used = {i: x["block"] for i, x in enumerate(stages, 1) if "block" in x}
    stages = [{**{k: round(num(x.get(k)), 3) for k in ("main", "hover", "pitch0", "pitch1", "ramp_s", "value")},
               "until": x["until"], "mode": x.get("mode") if x.get("mode") in MODES else "hold",
               "heading": num(x.get("heading"), 90.0) % 360,
               **{k: round(num(x.get(k)), 3) for k in ("bank", "rcs_forward", "rcs_up", "rcs_right")}} for x in stages]
    vary = [{"stage": int(v["stage"]), "field": v["field"], "low": min(num(v.get("low")), num(v.get("high"))),
             "high": max(num(v.get("low")), num(v.get("high")))}
            for v in raw.get("vary") or [] if isinstance(v, dict) and isinstance(v.get("stage"), int)
            and 1 <= v["stage"] <= len(stages) and v["stage"] not in used and v.get("field") in ("pitch0", "pitch1", "ramp_s", "value")][:3]
    return {"name": str(raw.get("name") or "plan")[:24], "why": str(raw.get("why") or "")[:160],
            "stages": stages, "vary": vary, **({"blocks": used} if used else {})}


def lifts(obs, path):
    """False when the forecast of a plan from the ground never leaves the ground."""
    return not obs["landed"] or any(x[2] > obs["alt_m"] + 10 for x in path)


def chosen(plan, values):
    """The plan's stages with one choice of the varied values."""
    stages = [dict(x) for x in plan["stages"]]
    for v, value in zip(plan["vary"], values):
        stages[v["stage"] - 1][v["field"]] = value
    return stages


def block_key(stage):
    return hashlib.sha1(json.dumps(stage, sort_keys=True).encode()).hexdigest()[:6]


def phase(stage, start, end):
    """Name of what a flown stage did, from the instruments."""
    if start["landed"]:
        return "liftoff"
    if not stage["main"] and not stage["hover"]:
        return "coast"
    if end["pe_km"] >= 100 and end["pe_km"] - start["pe_km"] > 100:
        return "circularize"
    return "accelerate" if end["veast"] - start["veast"] > 500 else "climb"


def gain(start, end):
    return {"alt_km": round((end["alt_m"] - start["alt_m"]) / 1000, 2), "east_m_s": round(end["veast"] - start["veast"]),
            "ap_km": round(end["ap_km"] - start["ap_km"], 1), "pe_km": round(end["pe_km"] - start["pe_km"], 1),
            "fuel_kg": round(start["fuel_kg"] - end["fuel_kg"])}


def stage(main, hover, pitch0, pitch1, ramp_s, until, value, mode="hold"):
    return {"main": main, "hover": hover, "pitch0": pitch0, "pitch1": pitch1, "ramp_s": ramp_s, "until": until,
            "value": value, "mode": mode, "heading": 90, "bank": 0, "rcs_forward": 0, "rcs_up": 0, "rcs_right": 0}


def finishable(end, f):
    """True when one coast and one prograde burn at apoapsis complete the orbit from this state."""
    return bool(not end.get("landed") and end["vspeed"] > -20 and f.get("apoapsis_reaches_200km")
                and not f.get("periapsis_at_least_200km") and f["apoapsis_km"] < calc.AP_LIMIT / 1000
                and f["finishing_burn_m_s"] <= calc.SHORT_BURN and f["fuel_left_after_kg"] >= 0)


def finish_stages(f):
    return [stage(0, 0, 0, 0, 1, "time_to_apoapsis_s", round(f["burn_seconds"] / 2), "prograde"),
            stage(1, 0, 0, 0, 1, "periapsis_km", 201, "prograde")]


def fit(data, limit=7500):
    """The situation as JSON within the limit: whole entries are left out, least needed first."""
    data = dict(data)
    for key in ("findings", "lessons", "similar_past", "rejected", "previous_runs", "revisions", "failed_plan",
                "blocks", "osg_compute"):
        if len(json.dumps(data, separators=(",", ":"))) <= limit:
            break
        data.pop(key, None)
    return json.dumps(data, separators=(",", ":"))


def to_policies(plan, values):
    """The plan's stages as System 0 policies, with one choice of the varied values."""
    stages = chosen(plan, values)
    out = []
    for i, x in enumerate(stages, 1):
        field, event = UNTIL[x["until"]]
        raw = {**x, "name": f'{plan["id"]}.s{i}', "why": plan["why"], "max_s": 3600,
               "mode": MODES.index(x.get("mode", "hold"))}
        raw[field] = 0 if x["until"] == "climb_stops" else x["value"]
        if (x["main"] > 0 or x["hover"] > 0) and not raw.get("until_ap_km"):
            raw["until_ap_km"] = 990                      # never burn on past the orbit limit
        out.append({**clean_policy(raw), "expected": event})
    return out


def variants(plan):
    n = {0: 1, 1: 15, 2: 9, 3: 6}[len(plan["vary"])]
    axes = [[round(v["low"] + (v["high"] - v["low"]) * i / (n - 1), 3) for i in range(n)] for v in plan["vary"]]
    return [list(x) for x in itertools.product(*axes)]


def command_line(seq, p):
    return " ".join(str(x) for x in (seq, p["pitch0"], p["pitch1"], p["ramp_s"], p["heading"], p["main"],
                                     p["hover"], p["max_s"], p["until_alt_m"], p["until_ap_km"],
                                     p["until_pe_km"], p["max_dynp_pa"], p["min_vspeed"], p["mode"], p["bank"],
                                     p["rcs_forward"], p["rcs_up"], p["rcs_right"], p["until_apt_s"]))


def last_json(text, keys):
    """The last JSON object in a reply that has one of the keys."""
    found, decoder, i = None, json.JSONDecoder(), text.find("{")
    while i >= 0:
        try:
            value, end = decoder.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(value, dict) and any(k in value for k in keys):
            found = value
        i = text.find("{", end)
    return found


def brief(o):
    return {k: o.get(k) for k in ("t", "alt_m", "vspeed", "hspeed", "veast", "vnorth", "aoa", "pitch", "bank", "heading", "mach", "orb_speed",
                                  "inc_deg", "apt_s", "pet_s", "fuel_kg", "pe_km", "ap_km",
                                  "dynp_pa", "landed", "event", "restart")}


def http_json(url, body, timeout):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


GUIDE = """OSG MEMORY (OSG Multi, context shuttlepb/knowledge): what every run and setup learned. Why use it: every
flight costs real time and the simulator is slow, so do not rediscover what is already stored.
Ask with {"op":"notes","kind":KIND,"limit":N} (newest last).
kind | answers | use it
guide | this text | first
debrief | how a run ended, its best plan, how flights ended, speed | before planning from the pad
evidence | from a state, what was commanded and what it gained | in a similar situation: repeat gains, avoid failures
lesson | why flights failed or succeeded | when a problem repeats
skill | stages that worked in the simulator (tested blocks), their start state, gain, failures | fly them again with {"use":id}
revision | why a plan was revised: what failed, why, what was changed | do not repeat a change that did not help
plan, flight | plans and what each reached | to fly or improve the best one
rejected | plans whose forecast missed orbit | do not propose them again
review | the commander's advice on a calculated climb while it flew | before replanning
reasoning, note | the commander's reasoning; specialists' objections | to see why a plan was chosen or doubted
air_steady | drag and lift the simulator reported in steady flight vs the forecast model, per 5 km band | to forecast
candidates | climbs calculated to reach orbit from a state | to choose from instead of calculating
calculation | exact finishing burn from a state [altitude m, climb m/s, east inertial m/s, mass kg, fuel kg] | instead of calculating it
knowledge, manual, handbook | vehicle facts and how to fly | for how the simulator behaves
physics, prediction, policy, finding | air force seen, forecasts, commands, specialists' lookups | for detail
Also: compute receipts in compute runs orbit-*; full trajectories in the telemetry streams."""

USE_MEMORY = """OSG MEMORY is what earlier flights learned; flights are slow, so use it before guessing. In your input:
`blocks` (stages that worked: reuse them), `revisions` (changes already tried and their result),
`previous_runs` (start from the best plan, do not repeat how they ended), `similar_past` (repeat what gained,
avoid what failed), `rejected` (do not propose these again), `lessons`, `osg_compute` (trust it over your own
arithmetic)."""


class Record:
    """The full log: every call of System 0, 1, 2 and OSG with its complete input and output."""
    def __init__(self, path):
        self.f, self.lock, self.n = open(path, "a", encoding="utf-8"), threading.Lock(), 0

    def __call__(self, system, call, agent, given, got, seconds=None):
        with self.lock:
            self.n += 1
            self.f.write(json.dumps({"n": self.n, "at": round(time.time(), 3), "system": system, "call": call,
                                     "agent": agent, "seconds": seconds, "input": given, "output": got},
                                    separators=(",", ":"), default=str) + "\n")
            self.f.flush()


class Store:
    """The OSG Multi bridge, with every request and reply written to the full log."""
    def __init__(self, lines, record):
        self.io, self.record = lines, record

    def ask(self, obj):
        t = time.time()
        r = self.io.ask(obj)
        given = obj
        if obj["op"] == "telemetry":                 # the samples themselves are in samples.jsonl
            given = {**obj, "samples": {"count": len(obj["samples"]), "first": obj["samples"][0]["t"],
                                        "last": obj["samples"][-1]["t"]}}
        self.record("osg_multi", obj["op"], obj.get("actor"), given, r, round(time.time() - t, 4))
        return r


class Lines:
    """A child process that answers one JSON line per JSON line."""
    def __init__(self, argv):
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.lock = threading.Lock()

    def read(self):
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError(f"child exited: {self.p.args}")
        return json.loads(line)

    def send(self, obj):
        self.p.stdin.write(json.dumps(obj) + "\n")
        self.p.stdin.flush()

    def ask(self, obj):
        with self.lock:
            self.send(obj)
            return self.read()


class Compute:
    """One OSG Compute MCP server per agent."""
    def __init__(self, runtime, store):
        self.io = Lines([sys.executable, str(runtime / "server.py"), "--store", str(store), "--allow-publish"])
        self.id = 0
        self.rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                "clientInfo": {"name": "orbit-crew", "version": "1"}})
        self.io.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.tools = {t["name"]: t for t in self.rpc("tools/list", {})["tools"]}

    def rpc(self, method, params):
        self.id += 1
        r = self.io.ask({"jsonrpc": "2.0", "id": self.id, "method": method, "params": params})
        if "error" in r:
            return {"error": r["error"]["message"]}
        return r["result"]

    def call(self, name, args):
        if name == "schema":
            tool = self.tools.get(args.get("name"))
            return tool["inputSchema"] if tool else {"error": "unknown tool"}
        r = self.rpc("tools/call", {"name": name, "arguments": args})
        return json.loads(r["content"][0]["text"]) if "content" in r else r


class Crew:
    def __init__(self, a):
        self.a = a
        self.io = Path(a.io)
        self.out = Path(a.out)
        self.out.mkdir(parents=True, exist_ok=True)
        here = Path(__file__).parent
        self.record = Record(self.out / "calls.jsonl")
        self.record("harness", "start", None, {"run": a.run, "code": os.environ.get("GITHUB_SHA"),
                    "compute": str(a.compute), "multi": str(a.multi), "minutes": a.minutes}, None)
        lines = Lines(["node", str(here / "osg_bridge.mjs"), a.multi, str(Path(a.data) / "multi")])
        ready = lines.read()
        self.osg = Store(lines, self.record)
        self.unchecked, self.last_sample = [], None      # flown steps waiting for the physics check
        self.air = {"steps_checked": 0, "explained_by_gravity_and_engines": 0, "other_force_up_to_km": 0.0,
                    "largest_other_force_m_s2_per_10km": {}}
        self.lock = threading.Lock()
        print("OSG notes carried in:", ready["notes"], flush=True)
        (Path(a.data) / "compute").mkdir(parents=True, exist_ok=True)
        # One OSG Compute server for all agents: its query cache and receipt index are common to them.
        self.compute = Compute(Path(a.compute), Path(a.data) / "compute" / "shared.sqlite")
        self.laya = None
        try:
            import laya
            self.laya = laya.load("convaiinnovations/laya-multilingual")
        except Exception as e:                      # recorded, never silent
            self.log({"laya_error": repr(e)})
        for n in self.notes("physics", 1):
            self.air = json.loads(n["text"])
        self.calculated = {}             # inputs -> result, shared by all agents and kept in OSG
        for n in self.notes("calculation", 10**6):
            c = json.loads(n["text"])
            if isinstance(c["inputs_h_vr_vt_mass_fuel"], list):
                self.calculated[json.dumps(c["inputs_h_vr_vt_mass_fuel"])] = {"by": c["by"], "result": c["result"]}
        self.sample_offset = 0
        self.running = None            # (policy record, observation at its start)
        self.plan = None               # {"record", "values", "policies", "ends", "stage", "from"}
        self.leg = None                # {"policy", "t0"}: the stage being flown, checked in slices
        self.prev = None               # previous observation of this attempt
        self.muted = {}                # warning -> (sim time until which it stays quiet, next quiet gap)
        self.planned_t = -1e9          # sim time of the last plan made in the air
        self.reviewer = None           # the commander's review running beside the flight
        self.coasting = None           # problem waiting for the ship to move before planning again
        self.flights = {}              # plan id -> flown value choices this run
        self.air_table = {}              # measured drag and lift by altitude, from all flights
        for n in self.notes("air_steady", 1):
            self.air_table = json.loads(n["text"])
        self.air_unsaved = 0
        self.started, self.model_seconds, self.thought = time.time(), 0.0, ""
        sys.path.insert(0, str(Path(a.compute).resolve()))
        from compute6 import pack                          # the runtime's own receipt journal format
        self.pack, self.receipts, self.batches = pack, {}, 0
        if [n["text"] for n in self.notes("guide", 1)] != [GUIDE]:
            self.note("harness", "guide", GUIDE)
        self.stats = {"decisions": 0, "system1_calls": 0, "system1_choices": 0, "escalations": 0,
                      "model_calls": 0, "empty_replies": 0, "tool_calls": 0, "tool_errors": 0,
                      "plans_created": 0, "second_opinions": 0, "system1_seconds": 0.0, "refinements": 0, "predicted_flights": 0,
                      "restarts": 0, "warnings": 0, "checks": 0, "calculations_reused": 0, "receipts_stored": 0, "best_alt_m": 0, "best_pe_km": -1e9, "orbit": False}
        # Add whatever the OSG store does not hold yet, so new knowledge reaches a store that has old runs.
        known = {n["text"] for n in self.notes("knowledge", 100)}
        for fact in json.loads((here.parent / "knowledge.json").read_text(encoding="utf-8")):
            if fact not in known:
                self.note("harness", "knowledge", fact)
        titles = {n["text"].split("\n", 1)[0] for n in self.notes("manual", 40)}
        text = (here.parent / "flight-manual.md").read_text(encoding="utf-8").split("\n## License")[0]
        for section in text.split("\n## ")[1:]:
            title, chunk = section.split("\n", 1)[0], ""
            if f"## {title}" in titles:
                continue
            for line in section.split("\n")[1:]:          # one OSG record holds about 3000 characters
                if len(chunk) + len(line) > 2600:
                    self.note("harness", "manual", f"## {title}\n{chunk}")
                    chunk = ""
                chunk += line + "\n"
            self.note("harness", "manual", f"## {title}\n{chunk}".strip())
        self.seed_manual(here.parent / "simulator-manual.md")
        # the shared text is read by Granite once, before the first decision
        self.shared = self.shared_prompt()
        self.record("system2", "shared_prompt", None, self.shared, None)
        self.llm("Reply with OK.", 4, False)

    def shared_prompt(self):
        return f"{MISSION}\n{USE_MEMORY}\nFLIGHT MANUAL:\n{self.manual()}\n{PLAN_HELP}"

    def log(self, entry):
        with open(self.out / "crew.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def note(self, actor, kind, text, outcome=None, requires=None):
        r = self.osg.ask({"op": "note", "run": self.a.run, "actor": actor, "kind": kind,
                          "text": text, "outcome": outcome, "requires": requires})
        if not r["ok"]:
            self.log({"osg_error": r["error"]})
        return r

    def notes(self, kind, limit):
        return self.osg.ask({"op": "notes", "kind": kind, "limit": limit})["items"]

    def manual(self):
        """The flight manual as stored in OSG, without sections that were since replaced."""
        text = (Path(__file__).parent.parent / "flight-manual.md").read_text(encoding="utf-8")
        titles = {"## " + x.split("\n", 1)[0] for x in text.split("\n## ")[1:]}
        return "\n".join(n["text"] for n in self.notes("manual", 40) if n["text"].split("\n", 1)[0] in titles)

    def seed_manual(self, path):
        """The whole simulator manual, once per OSG store, as records of one section part each."""
        if self.notes("handbook", 1):
            return
        chapter = section = ""
        chunk = []

        def store():
            if chunk:
                self.note("harness", "handbook", f"{chapter} > {section}\n" + "\n".join(chunk))
                chunk.clear()
        for line in path.read_text(encoding="utf-8").split("\n# Manual\n", 1)[1].splitlines():
            head = re.match(r"(#+) (.*)", line)
            if head:
                store()
                if len(head[1]) == 2:
                    chapter = head[2]
                section = head[2]
                continue
            for part in [line[i:i + 2400] for i in range(0, len(line), 2400)]:
                if sum(map(len, chunk)) + len(part) > 2400:
                    store()
                chunk.append(part)
        store()

    # ---- capability records -------------------------------------------------
    def plans(self):
        """Plan records from OSG with their flights, newest last."""
        out = {}
        for n in self.notes("plan", 1000):
            p = json.loads(n["text"])
            out[p["id"]] = {**p, "elementId": n["elementId"], "version": n["version"], "flown": []}
        for n in self.notes("flight", 1000):
            f = json.loads(n["text"])
            if f["plan"] in out and f.get("run"):
                out[f["plan"]]["flown"].append(f)
        return out

    def record_evidence(self, obs, restarted):
        if not self.running:
            return
        policy, start = self.running
        end = obs
        if restarted:
            lines = (self.io / "restarts.jsonl").read_text().splitlines()
            end = json.loads(lines[-1])
        evidence = {"policy": policy["name"], "run": self.a.run, "attempt": start["attempt"],
                    "ended_by": "restart:" + obs["restart"] if restarted else obs["event"],
                    "did": {k: policy[k] for k in ("mode", "pitch0", "pitch1", "main", "hover", "max_s") if k in policy},
                    "from": brief(start), "to": brief(end)}
        requires = [{"elementId": policy["elementId"], "version": policy["version"]}] if "elementId" in policy else []
        self.note("harness", "evidence", json.dumps(evidence, separators=(",", ":")), requires=requires)
        if restarted:
            self.note("harness", "lesson", f'Policy {policy["name"]} ({policy["why"]}) ended in {evidence["ended_by"]} '
                      f'from {json.dumps(evidence["from"])} at {json.dumps(evidence["to"])}', obs["restart"])

    # ---- tested blocks and revisions ----------------------------------------------
    def note_block(self, obs, restarted):
        """A stage that reached its limit in the simulator is stored as a block; a stored block that
        ended in a restart is counted against it. Forecasts are never used here."""
        if not (self.plan and self.leg and "expected" in self.leg["policy"]):
            return
        if not restarted and obs["event"] != self.leg["policy"]["expected"]:
            return
        stage = chosen(self.plan["record"], self.plan["values"])[self.plan["stage"]]
        key = block_key(stage)
        if restarted:
            known = [s for s in (json.loads(n["text"]) for n in self.notes("skill", 10**6)) if s["key"] == key]
            if not known:
                return
            record = {**known[-1], "ok": False, "ended": obs["restart"], "run": self.a.run}
        else:
            start, end = brief(self.plan["from"]), brief(obs)
            if any(x.get(k) is None for x in (start, end) for k in ("alt_m", "veast", "ap_km", "pe_km", "fuel_kg")):
                return
            g = gain(start, end)
            thrust = stage["main"] > 0 or stage["hover"] > 0
            useful = g["alt_km"] > 0.01 or g["east_m_s"] > 5 or g["pe_km"] > 1 or g["ap_km"] > 1
            if end["landed"] or obs.get("rate", 0) > 0.05 or (thrust and g["east_m_s"] < -100) or not useful:
                return
            record = {"key": key, "phase": phase(stage, start, end), "ok": True, "stage": stage,
                      "from": {k: start[k] for k in ("alt_m", "veast", "vspeed", "fuel_kg", "landed")},
                      "gives": g, "plan": self.plan["record"]["id"], "run": self.a.run}
        self.note("harness", "skill", json.dumps(record, separators=(",", ":")))

    def blocks(self, obs):
        """The best tested block of each kind: id -> stage, and what the commander reads about it."""
        found = {}
        for n in self.notes("skill", 10**6):
            s = json.loads(n["text"])
            k = found.setdefault(s["key"], {"worked": 0, "failed": 0})
            k.update(s)
            k["worked" if s["ok"] else "failed"] += 1
        best = {}
        score = lambda s: (s["worked"] - s["failed"], s["gives"]["east_m_s"] + 10 * s["gives"]["ap_km"])
        for s in found.values():
            if s["failed"] > s["worked"] or (s["phase"] == "liftoff" and not obs["landed"]):
                continue
            if s["phase"] not in best or score(s) > score(best[s["phase"]]):
                best[s["phase"]] = s
        stages, shown = {}, []
        for s in best.values():
            name = f'{s["phase"]}-{s["key"]}'
            stages[name] = s["stage"]
            shown.append({"id": name, "from_alt_km": round(s["from"]["alt_m"] / 1000, 1),
                          "from_east_m_s": round(s["from"]["veast"]), "gives": s["gives"],
                          "until": f'{s["stage"]["until"]} {s["stage"]["value"]}', "worked": s["worked"], "failed": s["failed"]})
        return stages, shown

    def revisions(self, limit=2):
        """The last revisions of any run, with what the revised plan reached when it flew."""
        plans, out = self.plans(), []
        for n in self.notes("revision", limit):
            r = json.loads(n["text"])
            flown = plans.get(r["plan"], {}).get("flown")
            out.append({**{k: r[k] for k in ("plan", *REVISION)},
                        "result": self.summary(plans[r["plan"]])[-110:] if flown else r["forecast"]})
        return out

    def revise(self, plan_id, of, problem, reason, forecast):
        self.note("commander", "revision", json.dumps({"plan": plan_id, "of": of, "problem": problem[:200],
                  "run": self.a.run, **reason, "forecast": forecast}, separators=(",", ":")))

    @staticmethod
    def summary(p):
        if not p["flown"]:
            return f'{p["why"]}; never flown'
        f = max(p["flown"], key=lambda f: (f["best_pe_km"], f["best_ap_km"]))
        return (f'{p["why"]}; flown {len(p["flown"])}x, best apoapsis {f["best_ap_km"]} km, periapsis '
                f'{f["best_pe_km"]} km, ended {f["ended"]} in stage {f["stage"]}')

    # ---- calculations -----------------------------------------------------------
    def compute_call(self, agent, tool, args):
        """Every OSG Compute call goes through here, so each one is logged."""
        t = time.time()
        r = self.compute.call(tool, args)
        if tool == "osg_interval" and isinstance(r, dict) and r.get("receipt"):
            with self.lock:
                self.receipts[r["receipt"]["id"]] = r["receipt"]
            self.keep_receipts(128)
        self.record("compute", tool, agent, args, r, round(time.time() - t, 4))
        with self.lock:
            self.stats["tool_calls"] += 1
            if not isinstance(r, dict) or r.get("error") or r.get("ok") is False:
                self.stats["tool_errors"] += 1
        return r

    def keep_receipts(self, at_least=1):
        """OSG Multi checks the receipts itself and stores them as compute runs (at most 128 each)."""
        with self.lock:
            if len(self.receipts) < at_least:
                return
            batch = list(self.receipts.values())[:128]
            for r in batch:
                del self.receipts[r["id"]]
            self.batches += 1
            name = f"orbit-{self.a.run[-11:]}-{self.batches}"
        r = self.osg.ask({"op": "compute", "name": name, "journal": self.pack(batch)})
        if r.get("ok"):
            self.stats["receipts_stored"] += len(batch)
        else:
            self.log({"osg_error": r.get("error")})

    def finishing(self, agent, h, vr, vt, mass, fuel):
        """calc.finish on the shared OSG Compute server. A result any agent already has, in this run or
        an earlier one, is taken over; every new one goes into OSG for later runs and other setups."""
        inputs = [round(float(x), 3) for x in (h, vr, vt, mass, fuel)]
        key, receipts = json.dumps(inputs), []
        known = self.calculated.get(key)
        if known:
            self.record("osg_shared", "reuse", agent, {"inputs": inputs, "calculated_by": known["by"]}, known["result"])
            with self.lock:
                self.stats["calculations_reused"] += 1
            return dict(known["result"])

        def ev(coefficients, x):
            pair = lambda v: [str(v.numerator), str(v.denominator)]
            r = self.compute_call(agent, "osg_interval", {"coefficients": [pair(Fraction(c)) for c in coefficients],
                                                          "domain": [pair(Fraction(x)), pair(Fraction(x))]})
            try:
                low = r["receipt"]["body"]["bounds"][0]
            except (KeyError, TypeError):            # recorded; the flight must not stop over one call
                self.log({"compute_error": r, "evaluated": "locally"})
                return sum(Fraction(c) * Fraction(x) ** i for i, c in enumerate(coefficients))
            receipts.append(r["receipt"]["id"])
            return Fraction(int(low[0]), int(low[1]))
        result = calc.finish(ev, *inputs)
        self.calculated[key] = {"by": agent, "result": result}
        self.publish(agent, inputs, result, receipts[-2:])
        return dict(result)

    def publish(self, agent, inputs, result, receipts=()):
        self.note(agent, "calculation", json.dumps({"by": agent, "method": "orbit-finish-1", "inputs_h_vr_vt_mass_fuel": inputs,
                                                    "result": result, "receipts": list(receipts)},
                                                   separators=(",", ":")))

    def finishing_from(self, agent, state):
        """The same from an observation or a forecast state: orbital speed split into climb and level."""
        h, vr = state["alt_m"], state["vspeed"]
        if state.get("orb_speed"):
            vt = math.sqrt(max(0.0, state["orb_speed"] ** 2 - vr ** 2))
        else:
            vt = state.get("veast", state["hspeed"]) + predict.SPIN * (predict.RE + h) / predict.RE
        return self.finishing(agent, h, vr, vt, state.get("mass_kg", predict.EMPTY + state["fuel_kg"]),
                              state["fuel_kg"])

    def rehearse(self, plan, obs):
        """Forecast every value choice inside the plan's own bounds; the four agents share out the
        calculation of where each one ends up on the common OSG Compute server. Best not yet flown first."""
        flown = ([f["values"] for f in plan.get("flown", []) if f["ended"] not in ("replanned", "time_up")]
                 + self.flights.get(plan["id"], []))
        flights = []
        for values in variants(plan):
            ends, path = predict.fly(to_policies(plan, values), obs, predict.air_factors(self.air_table))
            self.stats["predicted_flights"] += 1
            if values not in flown:
                flights.append((values, ends, path))

        def share(k):
            out = []
            for values, ends, path in flights[k::4]:
                f = self.finishing_from(AGENTS[k], ends[-1])
                ground = math.hypot(ends[-1]["hspeed"], ends[-1]["vspeed"])
                out.append((calc.score(ends[-1], f, ground), values, ends, path, f))
            return out
        with ThreadPoolExecutor(4) as pool:
            tried = [x for part in pool.map(share, range(4)) for x in part]
        return max(tried, key=lambda x: (lifts(obs, x[3]), x[0])) if tried else None

    def certify(self, path):
        """All four Compute servers bound the altitude of the forecast in parallel, exactly."""
        pieces, group = [], []
        step = max(1, len(path) // 24)
        for i in range(0, len(path), step):
            t, _, h, v, a = path[i]
            span = sum(x[1] for x in path[i:i + step])
            pieces.append(([h, v, a / 2], span))
        rational = lambda x: [str(round(x * 1000)), "1000"]

        def work(item):
            k, (coefficients, span) = item
            r = self.compute_call(AGENTS[k % 4], "osg_interval", {
                "coefficients": [rational(c) for c in coefficients], "domain": [["0", "1"], rational(span)]})
            return r

        def share(k):
            return [work((i, p)) for i, p in enumerate(pieces) if i % 4 == k]
        with ThreadPoolExecutor(4) as pool:
            group = [r for part in pool.map(share, range(4)) for r in part]
        bad = [r for r in group if not isinstance(r, dict) or r.get("error") or r.get("ok") is False]
        if bad:
            self.log({"compute_error": bad[0]})
        ids = [r["receipt"]["id"] for r in group if isinstance(r, dict) and isinstance(r.get("receipt"), dict)]
        return {"bounded_segments": len(group) - len(bad), "receipts": ids[:4]}

    def debrief(self):
        """What a later run or another setup should know about this one."""
        flights = [f for f in (json.loads(n["text"]) for n in self.notes("flight", 10**6))
                   if f.get("run") == self.a.run]
        best = max(flights, key=lambda f: (f["best_pe_km"], f["best_ap_km"]), default=None)
        ended = {}
        for f in flights:
            ended[f["ended"]] = ended.get(f["ended"], 0) + 1
        keys = ("orbit", "decisions", "restarts", "plans_created", "model_calls", "empty_replies", "system1_calls",
                "tool_errors", "calculations_reused", "best_alt_m", "best_pe_km")
        self.note("historian", "debrief", json.dumps({
            "run": self.a.run, "code": os.environ.get("GITHUB_SHA", "local")[:7],
            **{k: self.stats[k] for k in keys}, "flights_ended": ended,
            "best": best and {"plan": best["plan"], "values": best["values"], "ap_km": best["best_ap_km"],
                              "pe_km": best["best_pe_km"], "ended": best["ended"]},
            "minutes": round((time.time() - self.started) / 60),
            "seconds_per_model_call": round(self.model_seconds / max(1, self.stats["model_calls"]))},
            separators=(",", ":")))

    def previous_runs(self):
        """The last debrief of each of the three latest runs."""
        last = {}
        for n in self.notes("debrief", 10**6):
            d = json.loads(n["text"])
            last.pop(d["run"], None)
            last[d["run"]] = {k: d[k] for k in ("run", "orbit", "best", "flights_ended", "minutes",
                                               "seconds_per_model_call")}
        return list(last.values())[-3:] or None

    def similar(self, obs):
        """What any flight, in any run, did from a situation like this one, and what came of it."""
        scale = {"alt_m": 5000, "vspeed": 100, "veast": 500, "fuel_kg": 150}
        found = []
        for n in self.notes("evidence", 1000):
            e = json.loads(n["text"])
            a, b = e["from"], e["to"]
            if any(a.get(k) is None for k in scale) or "did" not in e or a.get("landed") != obs.get("landed"):
                continue
            far = sum(((a[k] - (obs.get(k) or 0)) / v) ** 2 for k, v in scale.items())
            if far < 8:
                found.append({"did": e["did"], "from_alt_km": round(a["alt_m"] / 1000, 1),
                              "gained_ap_km": round((b.get("ap_km") or 0) - (a.get("ap_km") or 0), 1),
                              "gained_east_m_s": round((b.get("veast") or 0) - a["veast"]),
                              "fuel_used_kg": round(a["fuel_kg"] - (b.get("fuel_kg") or 0)),
                              "ended_by": e["ended_by"]})
        best = sorted(found, key=lambda x: -(x["gained_ap_km"] + x["gained_east_m_s"] / 10))[:3]
        failed = [x for x in found if x["ended_by"].startswith("restart")][-2:]
        return {"matches": len(found), "best": best, "failed": [x for x in failed if x not in best]} if found else None

    def lessons(self, query):
        """OSG's own ranked retrieval over the lessons of all runs, within a token budget."""
        r = self.osg.ask({"op": "context", "query": query, "tokens": 300})
        found = r.get("lessons")
        if not found:
            hits = self.osg.ask({"op": "search", "kind": "lesson", "query": query, "n": 3}).get("items") or []
            found = [h["text"][:300] for h in hits] or [n["text"][:300] for n in self.notes("lesson", 2)]
        return found or None

    # ---- System 1 -------------------------------------------------------------
    def system1(self, state, instructions, criteria):
        """Laya picks one of the allowed options. None when it cannot answer."""
        if not self.laya:
            return None
        try:
            t = time.time()
            r = self.laya.predict(state, {"q": {"type": "choice", "instructions": instructions, "criteria": criteria}})
            self.stats["system1_calls"] += 1
            self.stats["system1_seconds"] = round(self.stats["system1_seconds"] + time.time() - t, 2)
            self.record("system1", "laya", state.get("role"), {"state": state, "instructions": instructions,
                        "criteria": criteria}, r, round(time.time() - t, 3))
            return r["answers"]["q"]["choice"]
        except Exception as e:
            self.log({"laya_error": repr(e)})
            return None

    def handbook(self, agent, problem):
        """System 1 picks which section of the full manual this agent reads."""
        hits = self.osg.ask({"op": "search", "kind": "handbook", "n": 5, "query":
                             f"{problem} {ROLES.get(agent, '')} orbit launch apoapsis periapsis atmosphere"})["items"]
        if not hits:
            return []
        titles = {f"s{i}": h["text"].split("\n", 1)[0][:120] for i, h in enumerate(hits)}
        pick = self.system1({"role": ROLES.get(agent, "commander pilot"), "problem": problem},
                            "Which manual section helps `role` with `problem`?", titles)
        return hits[int(pick[1:])]["text"][:1200] if pick in titles else hits[0]["text"][:1200]

    def observe(self, agent, obs, attempt, problem=""):
        """Active perception: System 1 selects what this agent looks up in OSG."""
        options = {"debriefs": "how earlier runs ended and their best plans: before planning from the pad",
                   "advice": "what specialists objected to and plans that missed orbit: when a plan missed orbit",
                   "trend": "recent flight samples of this attempt",
                   "events": "moments where policies ended or the flight restarted",
                   "policies": "plans flown so far and how they ended",
                   "lessons": "lessons from failed flights",
                   "skills": "stages that worked before and can be flown again",
                   "revisions": "why earlier plans were changed and whether that helped",
                   "knowledge": "vehicle facts and measurements",
                   "calculations": "what any agent calculated with OSG Compute, and where the air acted on flown steps",
                   "manual": "a section of the full simulator manual"}
        what = self.system1({"role": ROLES.get(agent, "commander pilot"), "telemetry": json.dumps(brief(obs))},
                            "Which record does `role` most need to judge `telemetry`?", options) or "policies"
        if what == "trend":
            r = self.osg.ask({"op": "recent", "run": self.a.run, "attempt": attempt, "n": 60})
            data = [brief(s) for s in r.get("samples", [])[::-1][::10][::-1]]
        elif what == "events":
            data = [brief(s) for s in self.osg.ask({"op": "events", "n": 8}).get("events", [])]
        elif what == "calculations":
            data = [n["text"][:400] for k in ("calculation", "physics") for n in self.notes(k, 4 if k == "calculation" else 1)]
        elif what == "debriefs":
            data = self.previous_runs()
        elif what == "skills":
            data = self.blocks(obs)[1]
        elif what == "revisions":
            data = self.revisions(3)
        elif what == "advice":
            data = [n["text"][:300] for k in ("note", "rejected") for n in self.notes(k, 3)]
        elif what == "manual":
            data = self.handbook(agent, problem)
        elif what == "policies":
            data = {n: self.summary(p) for n, p in list(self.plans().items())[-6:]}
        else:
            data = [n["text"][:400] for n in self.notes("lesson" if what == "lessons" else "knowledge", 6)]
        self.log({"agent": agent, "system1_observes": what})
        return what, data

    # ---- System 2 -------------------------------------------------------------
    def llm(self, task, max_tokens, think, schema=None):
        """One Granite call. The long shared text comes first so the server reads it only once."""
        body = {"messages": [{"role": "system", "content": self.shared}, {"role": "user", "content": task}],
                "temperature": 1.0, "top_p": 0.95, "max_tokens": max_tokens, "cache_prompt": True,
                "chat_template_kwargs": {"enable_thinking": True, "low_effort": True} if think
                else {"enable_thinking": False}}
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}
        t = time.time()
        r = http_json(self.a.llm + "/v1/chat/completions", body, 1800)
        self.model_seconds += time.time() - t
        self.stats["model_calls"] += 1
        choice = r["choices"][0]
        text, thought = choice["message"].get("content") or "", choice["message"].get("reasoning_content") or ""
        self.thought = thought or getattr(self, "thought", "")
        if not text.strip():
            self.stats["empty_replies"] += 1
        timings = r.get("timings") or {}
        self.record("system2", "granite", None, {"task": task, "max_tokens": max_tokens, "thinking": think,
                    "schema": bool(schema), "system": "the shared_prompt record"},
                    {"thought": thought, "reply": text, "finish": choice.get("finish_reason"), "timings": timings},
                    round(time.time() - t, 1))
        self.log({"llm_seconds": round(time.time() - t, 1), "thinking": think, "finish": choice.get("finish_reason"),
                  "read": timings.get("prompt_n"), "reused": timings.get("cache_n"), "written": timings.get("predicted_n"),
                  "tokens_per_s": timings.get("predicted_per_second"), "thought": thought[-1500:], "reply": text[-2500:]})
        return text

    def ingest(self):
        path = self.io / "samples.jsonl"
        if not path.exists():
            return
        with open(path, "rb") as f:
            f.seek(self.sample_offset)
            chunk = f.read()
        chunk = chunk[:chunk.rfind(b"\n") + 1]
        self.sample_offset += len(chunk)
        by_attempt = {}
        for line in chunk.decode().splitlines():
            s = json.loads(line)
            for k in ("static_pa", "air_density", "temp_k", "slip", "sma_km", "lan_deg", "argpe_deg",
                      "true_anomaly_deg", "period_s", "pitch_rate", "yaw_rate", "roll_rate"):
                s.pop(k, None)
            by_attempt.setdefault(s["attempt"], []).append(s)
            self.stats["best_alt_m"] = max(self.stats["best_alt_m"], s["alt_m"])
            if not s["landed"]:
                self.stats["best_pe_km"] = max(self.stats["best_pe_km"], s["pe_km"])
                if self.plan and s["attempt"] == self.plan["attempt"]:
                    best = self.plan["best"] or (s["ap_km"], s["pe_km"])
                    self.plan["best"] = (max(best[0], s["ap_km"]), max(best[1], s["pe_km"]))
        for attempt, samples in by_attempt.items():
            for s in samples:
                if self.last_sample and self.last_sample["attempt"] == s["attempt"]:
                    self.unchecked.append((self.last_sample, s))
                self.last_sample = s
            self.air_unsaved += predict.measure(self.air_table, samples)
            self.save_air(60)
            for i in range(0, len(samples), 1000):
                r = self.osg.ask({"op": "telemetry", "run": self.a.run, "attempt": attempt,
                                  "samples": samples[i:i + 1000]})
                if not r["ok"]:
                    self.log({"osg_error": r["error"]})

    def calculations(self, obs):
        """Navigator: where the ship is heading now. Historian: what earlier flights still lacked at
        their end. Both calculate at once; the engineer then puts fuel and timing on the result."""
        def now():
            return None if obs["landed"] else self.finishing_from("navigator", obs)

        def earlier():
            out = []
            for n in self.notes("flight", 40)[-4:]:
                flight = json.loads(n["text"])
                end = flight.get("end") or {}
                if "fuel_kg" in end and "vspeed" in end:
                    out.append({"plan": flight["plan"], **self.finishing_from("historian", end)})
            return out
        with ThreadPoolExecutor(3) as pool:
            a, b, c = pool.submit(now), pool.submit(earlier), pool.submit(self.physics)
            here, before, air = a.result(), b.result(), c.result()
        if here and here.get("apoapsis_reaches_200km") and here["finishing_burn_m_s"] > calc.SHORT_BURN:
            here["note"] = ("too much for one burn at apoapsis: keep gaining eastward speed; this figure "
                            "does not count the fall during a long burn")
        elif here and here.get("apoapsis_reaches_200km"):
            here["seconds_to_apoapsis"] = round(obs.get("apt_s", -1))
            here["start_burn_at_time_to_apoapsis_s"] = round(here["burn_seconds"] / 2)
            here["how"] = ("coast with engines off until time_to_apoapsis_s is that value, then mode prograde, "
                           "main 1 until periapsis_km 201")
        return {"now": here, "earlier_flights": before,
                "physics": air if air["steps_checked"] else None}

    def save_air(self, at_least):
        if self.air_unsaved >= at_least:
            self.air_unsaved = 0
            self.note("engineer", "air_steady", json.dumps(self.air_table, separators=(",", ":")))

    def physics(self):
        """Engineer: OSG Compute checks every step flown since the last time. Where gravity and the
        engines do not explain a step, the air or something else pushed the ship, and by how much."""
        todo, self.unchecked = self.unchecked, []
        for a, b in todo:
            c = physics.certificate(a, b)
            if not c:
                continue
            r = self.compute_call("engineer", "osg_cert_check", {"certificate": c})
            check = r.get("check") if isinstance(r, dict) else None
            if not check:
                continue
            self.air["steps_checked"] += 1
            if check["ok"]:
                self.air["explained_by_gravity_and_engines"] += 1
            elif "rocket_equation" in check["failed"]:
                km = a["alt_m"] / 1000
                band, size = str(int(km // 10 * 10)), round(physics.unexplained(a, b, check), 2)
                table = self.air["largest_other_force_m_s2_per_10km"]
                table[band] = max(size, table.get(band, 0.0))
                self.air["other_force_up_to_km"] = max(round(km, 1), self.air["other_force_up_to_km"])
        if todo:
            self.note("engineer", "physics", json.dumps(self.air)[:2900])
        return self.air

    def finding(self, name, obs, attempt, last, problem):
        """What each agent works out from OSG without Granite."""
        what, data = self.observe(name, obs, attempt, problem)
        if name == "navigator" and last:
            own = [{"stage": i + 1, "predicted": {k: e.get(k) for k in ("alt_m", "veast", "ap_km", "pe_km", "event")},
                    "flown": {k: o.get(k) for k in ("alt_m", "veast", "ap_km", "pe_km", "event")}}
                   for i, (e, o) in enumerate(zip(last["ends"], last["log"]))]
        elif name == "engineer":
            own = {"measured_air_drag_lift_factor_by_alt_km": predict.air_factors(self.air_table), "full_main_engine_acceleration_m_s2": {
                "now": round(predict.MAIN / obs["mass_kg"], 1), "empty": 60.0},
                "speed_still_needed_m_s": round(7790 - 408 - obs.get("veast", obs["hspeed"])),
                "seconds_of_full_main_thrust_for_it": round((obs["mass_kg"] - obs["mass_kg"] / math.exp(
                    max(0, 7382 - obs.get("veast", obs["hspeed"])) / predict.VEX)) / 0.6)}
        elif name == "historian":
            own = {i: self.summary(p) for i, p in list(self.plans().items())[-5:]}
        else:
            own = "no earlier flight"
        self.note(name, "finding", json.dumps({"looked_up": what, "worked_out": own})[:2900])
        return {"looked_up": {what: data}, "worked_out": own}

    def second_opinion(self, task, problem, obs):
        """Only when the commander's plan misses orbit in the forecast: System 1 picks one specialist."""
        who = self.system1({"problem": problem, "telemetry": json.dumps(brief(obs))},
                           "Which specialist should advise on `problem`?", ROLES)
        who = who if who in ROLES else "navigator"
        advice = self.llm(f"{task}\nYou are now the {who}. {ROLES[who]}\nDo not write a plan. Say in under 80 words "
                          "what is wrong with this plan and what to change.", THINK + 160, True).strip()[:900]
        if advice:
            self.stats["second_opinions"] += 1
            self.note(who, "note", advice)
        return advice

    def system2(self, problem, obs, attempt):
        """The specialists' OSG lookups and calculations run in parallel, then the commander thinks."""
        self.stats["escalations"] += 1
        last = self.plan
        with ThreadPoolExecutor(3) as pool:
            found = dict(zip(ROLES, pool.map(lambda n: self.finding(n, obs, attempt, last, problem), ROLES)))
        stages, shown = self.blocks(obs)
        offered, calculated = self.candidates(obs)
        stages = {**stages, **offered}
        previous = self.previous_runs()
        failed_plan = last and {"plan": last["record"]["id"], "in_stage": last["stage"] + 1,
                                "stages": chosen(last["record"], last["values"])}
        situation = fit({"now": brief(obs), "problem": problem, "calculated": calculated, "failed_plan": failed_plan, "blocks": shown,
                                "revisions": self.revisions(), "osg_compute": self.calculations(obs),
                                "previous_runs": previous, "similar_past": self.similar(obs),
                                "rejected": [n["text"][:250] for n in self.notes("rejected", 2)],
                                "lessons": self.lessons(problem),
                                "review": [n["text"][:300] for n in self.notes("review", 1)],
                                "findings": found})
        task = (f"{situation}\nYou are the commander and pilot. Write the flight plan that starts from the state in "
                "`now`. Answer with the plan JSON only.")
        best, base = None, task
        earlier = last["record"]["id"] if last else previous and previous[-1]["best"] and previous[-1]["best"]["plan"]
        for attempt_no in range(5 if obs["landed"] else 2):  # on the pad, ask until a plan lifts off
            revising = bool(earlier) or attempt_no > 0
            schema = plan_schema(stages, revising)
            text = self.llm(task, THINK + 850, True, schema)
            raw = last_json(text, ("stages",))
            if not raw:                                      # thinking used up the reply: answer directly
                raw = last_json(self.llm(task, 850, False, schema), ("stages",))
            plan = clean_plan(raw, stages) if raw else None
            if not plan:
                continue
            reason = revision_of(raw)
            if revising and not reason:
                task += ('\nYour reply was not flown: "revision" must say what failed, because of what, '
                         "and what you change.")
                continue
            self.stats["plans_created"] += 1
            plan["id"] = f'{re.sub("[^a-z0-9]+", "-", plan["name"].lower())}-{self.a.run[-5:]}-{self.stats["plans_created"]}'
            plan, tried = self.with_finish(plan, self.rehearse(plan, obs), obs)
            if self.thought:
                self.note("commander", "reasoning", json.dumps({"plan": plan["id"], "problem": problem[:200],
                          "reasoning": self.thought[-2400:]}))
                self.thought = ""
            flies = lifts(obs, tried[3])
            if reason:
                self.revise(plan["id"], earlier, problem, reason, "forecast reaches orbit" if tried[0] > 0
                            else "forecast misses orbit" if flies else "forecast never leaves the pad")
                earlier = plan["id"]
            if tried[0] <= 0 or not flies:
                self.note("commander", "rejected", json.dumps({"plan": plan["id"], "stages": plan["stages"],
                          "never_leaves_pad": not flies,
                          "best_forecast_end": brief(tried[2][-1])}, separators=(",", ":")))
            r = self.note("commander", "plan", json.dumps({**plan, "problem": problem[:200], "on_pad": obs["landed"]},
                                                          separators=(",", ":")))
            plan.update(elementId=r.get("elementId"), version=r.get("version"), flown=[])
            if flies and (not best or tried[0] > best[1][0]):
                best = (plan, tried)
            self.log({"plan": plan, "best_values": tried[1], "predicted_end": tried[2][-1], "score": round(tried[0], 1)})
            self.record("harness", "plan_choice", "commander", {"plan": plan, "choices": len(variants(plan))},
                        {"values": tried[1], "end": tried[2][-1], "osg_compute": tried[4], "score": tried[0]})
            if best and best[1][0] > 0:                      # the forecast reaches orbit
                break
            if not flies:
                task = (f"{base}\nYour plan {json.dumps(plan['stages'])} never leaves the pad in the forecast, so it is "
                        "not flown. main and hover are engine throttles from 0 (off) to 1 (full). Write a plan "
                        "that lifts off.")
                continue
            if best and attempt_no:
                break
            task += (f"\nYour plan {json.dumps(plan['stages'])} was calculated with {len(variants(plan))} value choices. "
                     f"Best forecast, stage by stage: {json.dumps(tried[2])}. It does not reach orbit. "
                     f"OSG Compute on its end state: {json.dumps(tried[4])}.")
            if attempt_no == 0:
                task += f"\nAdvice: {self.second_opinion(task, problem, obs)}\nWrite a better plan."
        return best

    # ---- one decision ----------------------------------------------------------
    def start_plan(self, plan, tried, obs):
        """Store forecast and stage policies in OSG, then hand the first stage to System 0."""
        value, values, ends, path, at_end = tried
        self.publish("commander", {"plan": plan["id"], "values": values}, at_end)
        bounds = self.certify(path)
        self.note("engineer", "prediction", json.dumps({"plan": plan["id"], "values": values, "score": round(value, 1),
                  "air_bands": len(predict.air_factors(self.air_table)), "end": ends[-1], "osg_compute": at_end, **bounds}, separators=(",", ":")))
        requires = [{"elementId": plan["elementId"], "version": plan["version"]}] if plan.get("elementId") else []
        policies = []
        for p in to_policies(plan, values):
            r = self.note("commander", "policy", json.dumps({**p, "status": "proposed", "receipts": bounds["receipts"]},
                                                            separators=(",", ":")), requires=requires)
            policies.append({**p, **({"elementId": r["elementId"], "version": r["version"]} if r.get("ok") else {})})
        self.flights.setdefault(plan["id"], []).append(values)
        self.end_flight("replanned", obs)
        self.plan = {"attempt": obs["attempt"], "best": None, "record": plan, "values": values, "policies": policies, "ends": ends, "stage": 0,
                     "from": obs, "log": []}
        return policies[0]

    def end_flight(self, ended, end):
        """What the plan in force reached while it was flying. Written once, also when it is replaced."""
        if not self.plan or self.plan.get("closed"):
            return
        self.plan["closed"] = True
        plan, best = self.plan["record"], self.plan["best"] or (end["ap_km"], end["pe_km"])
        flight = {"run": self.a.run, "plan": plan["id"], "values": self.plan["values"], "attempt": self.plan["attempt"],
                  "ended": ended, "stage": self.plan["stage"] + 1, "best_ap_km": best[0], "best_pe_km": best[1],
                  "end": brief(end)}
        requires = [{"elementId": plan["elementId"], "version": plan["version"]}] if plan.get("elementId") else []
        self.note("historian", "flight", json.dumps(flight, separators=(",", ":")), requires=requires)
        self.log({"flight": flight})

    def close_flight(self, obs, attempt):
        """After a restart: learn from the flight before deciding again."""
        if not self.plan:
            return
        lines = [json.loads(x) for x in (self.io / "restarts.jsonl").read_text().splitlines()]
        self.end_flight(obs["restart"], lines[-1])
        self.save_air(1)
        self.keep_receipts()
        self.debrief()

    # ---- calculated climbs ------------------------------------------------------
    def climb_target(self):
        """The apoapsis a climb aims at: 201 km plus the most the air took off it after engine cut in the
        latest flights, plus 5 km. Read from the evidence records of coasts that left the air."""
        lost = []
        for n in self.notes("evidence", 10**6):
            e = json.loads(n["text"])
            a, b, did = e["from"], e["to"], e["did"]
            if (not did.get("main") and not did.get("hover") and not e["ended_by"].startswith("restart")
                    and 200 <= a["ap_km"] < 990 and a["alt_m"] < 100000 <= b["alt_m"]):
                lost.append(a["ap_km"] - b["ap_km"])
        worst = max(lost[-5:], default=0)
        return round(201 + min(worst + 5, 100)) if worst > 0 else 201

    def candidates(self, obs, skip=()):
        """A grid of pitch profiles flown in the forecast from here. Those that end in orbit after a coast
        and a burn are offered to the commander, stage by stage, as blocks it can use."""
        factors = predict.air_factors(self.air_table)
        lead = [stage(0, 1, 0, 0, 1, "altitude_m", 200)] if obs["landed"] else []
        fly = lambda stages, air: predict.fly(to_policies({"id": "calc", "why": "", "stages": stages, "vary": []}, []),
                                              obs, air)[0][-1]
        climbs, target = [], self.climb_target()
        named = lambda p0, p1, ramp: f"{p0} to {p1} over {ramp} s to {target} km"
        for p0, p1, ramp in itertools.product((80, 60, 45, 30, 20), (20, 10, 5, 0, -5, -10), (60, 120, 200)):
            if named(p0, p1, ramp) in skip:
                continue
            stages = lead + [stage(1, 0, p0, p1, ramp, "apoapsis_km", target)]
            end = fly(stages, factors)
            if end["event"] == "apoapsis_reached" and end["vspeed"] > -20:
                climbs.append((end["veast"], p0, p1, ramp, stages, end))
        climbs.sort(key=lambda c: -c[0])      # fastest eastward first: the others need too long a last burn
        found = []
        for k, (_, p0, p1, ramp, stages, end) in enumerate(climbs[:16]):
            f = self.finishing_from(AGENTS[k % 4], end)
            if not finishable(end, f):
                continue
            full = stages + finish_stages(f)
            last, clean = fly(full, factors), fly(full, {})
            if last["pe_km"] >= 200 and last["ap_km"] < 990:
                found.append((clean["pe_km"] >= 200, last["fuel_kg"], p0, p1, ramp, full, last))
        found.sort(key=lambda c: (c[0], c[1]), reverse=True)
        chosen_ones = list({c[2]: c for c in reversed(found)}.values())      # one per starting pitch
        chosen_ones.sort(key=lambda c: (c[0], c[1]), reverse=True)
        stages, shown = {}, []
        for n, (robust, fuel, p0, p1, ramp, full, last) in enumerate(chosen_ones[:3], 1):
            names = [f"c{n}s{j}" for j in range(1, len(full) + 1)]
            stages.update(zip(names, full))
            shown.append({"candidate": f"c{n}", "write_stages": [{"use": x} for x in names],
                          "climb_pitch": named(p0, p1, ramp), "forecast_pe_km": last["pe_km"],
                          "forecast_ap_km": last["ap_km"], "fuel_left_kg": fuel, "also_orbit_without_measured_air": robust})
        if shown:
            self.note("navigator", "candidates", json.dumps({"run": self.a.run, "from": brief(obs),
                      "orbit_forecasts": len(found), "best": shown}, separators=(",", ":")))
        return stages, shown

    def with_finish(self, plan, tried, obs):
        """A plan that climbs far enough but lacks the last burn gets the calculated coast and burn."""
        if tried[0] > 0:
            return plan, tried
        stages = chosen(plan, tried[1])
        while stages and not stages[-1]["main"] and not stages[-1]["hover"]:
            stages.pop()
        if not stages:
            return plan, tried
        base = {**plan, "stages": stages, "vary": []}
        end = predict.fly(to_policies(base, []), obs, predict.air_factors(self.air_table))[0][-1]
        if end["event"] == "hits_ground":
            return plan, tried
        f = self.finishing_from("engineer", end)
        if not finishable(end, f):
            return plan, tried
        longer = {**base, "id": plan["id"] + "-f", "stages": stages + finish_stages(f)}
        if "blocks" in plan:
            longer["blocks"] = {i: b for i, b in plan["blocks"].items() if i <= len(stages)}
        better = self.rehearse(longer, obs)
        return (longer, better) if better and better[0] > 0 else (plan, tried)

    def calculated_finish(self, obs):
        """In the air with the climb done: coast to apoapsis and burn, by calculation alone."""
        if obs["landed"] or obs["vspeed"] <= -20 or obs["pe_km"] >= 200:
            return None
        f = self.finishing_from("navigator", obs)
        if not finishable(obs, f):
            return None
        self.stats["plans_created"] += 1
        plan = {"id": f'finish-{self.a.run[-5:]}-{self.stats["plans_created"]}', "name": "finish",
                "why": "coast to apoapsis and burn prograde", "stages": finish_stages(f), "vary": []}
        tried = self.rehearse(plan, obs)
        if not tried or tried[0] <= 0:
            return None
        r = self.note("navigator", "plan", json.dumps({**plan, "problem": "climb done", "on_pad": 0}, separators=(",", ":")))
        plan.update(elementId=r.get("elementId"), version=r.get("version"), flown=[])
        return self.start_plan(plan, tried, obs)

    def next_stage(self, obs):
        """The following stage of the plan. A burn to raise the periapsis cannot succeed with the apoapsis
        below 200 km, so there the apoapsis is raised first, then coast to it and burn."""
        following = self.plan["policies"][self.plan["stage"] + 1]
        if following["until_pe_km"] and following["main"] > 0 and obs["alt_m"] > 100000 and obs["ap_km"] < 200:
            self.stats["plans_created"] += 1
            plan = {"id": f'raise-{self.a.run[-5:]}-{self.stats["plans_created"]}', "name": "raise",
                    "why": "apoapsis below 200 km: raise it, coast to it, then burn", "vary": [],
                    "stages": [stage(1, 0, 0, 0, 1, "apoapsis_km", 210, "prograde"),
                               stage(0, 0, 0, 0, 1, "time_to_apoapsis_s", 10, "prograde"),
                               stage(1, 0, 0, 0, 1, "periapsis_km", 201, "prograde")]}
            tried = self.rehearse(plan, obs)
            r = self.note("navigator", "plan", json.dumps({**plan, "problem": "apoapsis below 200 km", "on_pad": 0},
                                                          separators=(",", ":")))
            plan.update(elementId=r.get("elementId"), version=r.get("version"), flown=[])
            self.log({"plan": plan})
            return self.start_plan(plan, tried, obs)
        self.plan["stage"] += 1
        self.plan["from"] = obs
        return following

    def carry_on(self, obs, why, max_s):
        """Wait without cutting the engines: a stage interrupted by a warning keeps flying."""
        if self.leg and obs["event"].startswith("warning: "):
            p = {k: v for k, v in self.slice(obs).items() if k != "expected"}
            return {**p, "name": "continue", "why": why, "max_s": max_s}
        return clean_policy({"name": "coast", "why": why, "max_s": max_s})

    def on_course(self, obs):
        """True when the forecast of the rest of the plan still gets the apoapsis to 200 km."""
        if not self.plan or not self.leg or "expected" not in self.leg["policy"]:
            return False
        p, done = self.leg["policy"], obs["t"] - self.leg["t0"]
        now = {**p, "pitch0": p["pitch0"] + (p["pitch1"] - p["pitch0"]) * min(1.0, done / p["ramp_s"]),
               "ramp_s": max(1, p["ramp_s"] - done), "max_s": max(1, p["max_s"] - done)}
        ends, path = predict.fly([now] + self.plan["policies"][self.plan["stage"] + 1:], obs,
                                 predict.air_factors(self.air_table))
        last = ends[-1]
        floor = min(obs["alt_m"] - 5000, 30000)
        return (last["event"] != "hits_ground" and max(last["ap_km"], last["pe_km"]) >= 200
                and all(x[2] >= floor for x in path))

    def calculated_climb(self, problem, obs):
        """From the pad: when a calculated climb reaches orbit, System 1 picks one and it flies at once,
        without waiting for a model plan. A climb that was already flown is not offered again."""
        prefix = "calculated climb "
        flown = {p["why"][len(prefix):] for p in self.plans().values()
                 if p["why"].startswith(prefix) and any(f["ended"] != "time_up" for f in p["flown"])}
        offered, shown = self.candidates(obs, flown)
        if not shown:
            return None
        criteria = {c["candidate"]: f'climb pitch {c["climb_pitch"]}, forecast orbit {c["forecast_pe_km"]:.0f} by '
                    f'{c["forecast_ap_km"]:.0f} km, {c["fuel_left_kg"]:.0f} kg fuel left'
                    + (", orbits even if the measured air is wrong" if c["also_orbit_without_measured_air"] else "")
                    for c in shown}
        pick = self.system1({"problem": problem, "telemetry": json.dumps(brief(obs))},
                            "Which calculated climb should fly now?", criteria)
        chosen_one = next((c for c in shown if c["candidate"] == pick), shown[0])
        self.stats["plans_created"] += 1
        plan = {"id": f'climb-{self.a.run[-5:]}-{self.stats["plans_created"]}', "name": "climb",
                "why": prefix + chosen_one["climb_pitch"], "vary": [],
                "stages": [offered[x["use"]] for x in chosen_one["write_stages"]]}
        tried = self.rehearse(plan, obs)
        if not tried or tried[0] <= 0 or not lifts(obs, tried[3]):
            return None
        r = self.note("navigator", "plan", json.dumps({**plan, "problem": problem[:200], "on_pad": obs["landed"]},
                                                      separators=(",", ":")))
        plan.update(elementId=r.get("elementId"), version=r.get("version"), flown=[])
        if self.plan:
            was = self.plan["record"]["id"]
            self.revise(plan["id"], was, problem, {"failed": problem[:160],
                        "because": f"plan {was} did not reach orbit in the simulator"[:160],
                        "change": f'fly {plan["why"]}, not flown before'[:160]}, "forecast reaches orbit")
        self.record("harness", "plan_choice", "laya" if pick else "rule", {"plan": plan, "offered": criteria},
                    {"picked": chosen_one["candidate"], "values": tried[1], "end": tried[2][-1], "score": tried[0]})
        self.log({"plan": plan, "picked_by": "system1" if pick else "rule", "predicted_end": tried[2][-1]})
        self.stats["system1_choices"] += bool(pick)
        policy = self.start_plan(plan, tried, obs)
        self.review(plan, tried, obs)
        return policy

    def review(self, plan, tried, obs):
        """The commander looks at the climb while it flies; its advice is read at the next replan."""
        task = (json.dumps({"now": brief(obs), "flying_now": plan["stages"], "forecast_end": brief(tried[2][-1])},
                           separators=(",", ":"))
                + "\nYou are the commander. This calculated climb is flying now. In under 80 words: what to watch "
                "on the instruments, and what to change if it fails.")

        def work():
            try:
                text = self.llm(task, 200, False)
                self.note("commander", "review", json.dumps({"run": self.a.run, "plan": plan["id"],
                                                             "advice": text.strip()[:600]}))
            except Exception as e:
                self.log({"review_error": repr(e)})
        self.reviewer = threading.Thread(target=work, daemon=True)
        self.reviewer.start()

    def next_plan(self, problem, obs, attempt, fresh):
        """Refine a known plan by calculation, or escalate to System 2."""
        if not fresh:
            policy = self.calculated_finish(obs)
            if policy:
                return policy, "calculation"
        if fresh:
            policy = self.calculated_climb(problem, obs)
            if policy:
                return policy, "system1+calculation"
        if fresh:                                            # on the pad: known plans can be reused
            options = {}
            known = list(self.plans().items())
            reached = lambda p: max(((f["best_pe_km"], f["best_ap_km"]) for f in p["flown"]), default=(-1e9, -1e9))
            ranked = sorted(known, key=lambda x: reached(x[1]), reverse=True)[:8]
            for i, p in dict(ranked + known[-4:]).items():
                if p.get("on_pad") and len(self.flights.get(i, [])) < 4:
                    tried = self.rehearse(p, obs)
                    if tried and tried[0] > 0:
                        options[i] = (p, tried)
            options = dict(sorted(options.items(), key=lambda x: -x[1][1][0])[:4])
            if options:
                criteria = {i: f"{self.summary(p)[:160]}; new values are forecast to reach orbit" for i, (p, _) in options.items()}
                criteria["escalate"] = "all of these plans have failed for a reason that new values cannot fix"
                pick = self.system1({"problem": problem, "telemetry": json.dumps(brief(obs))},
                                    "Which plan should fly next given `problem`?", criteria)
                if pick in options or not pick:
                    self.stats["system1_choices"] += 1
                    self.stats["refinements"] += 1
                    plan, tried = options[pick or next(iter(options))]
                    if plan["flown"]:
                        was = plan["flown"][-1]
                        self.revise(plan["id"], plan["id"], problem, {
                            "failed": f'it ended {was["ended"]} in stage {was["stage"]}'[:160],
                            "because": f'values {was["values"]} did not reach orbit in the simulator'[:160],
                            "change": f"same stages, values {tried[1]} forecast to reach orbit"[:160]},
                            "forecast reaches orbit")
                    return self.start_plan(plan, tried, obs), "system1+calculation"
        elif obs["t"] - self.planned_t < 30:                 # exact rule: let the flight move on first
            self.coasting = problem
            return self.carry_on(obs, "move before planning again", 30), "rule"
        else:
            self.planned_t = obs["t"]
        try:
            best = self.system2(problem, obs, attempt)
        except Exception as e:
            self.log({"system2_error": repr(e)})
            best = None
        if best:
            return self.start_plan(*best, obs), "system2"
        policy = self.carry_on(obs, "no plan available", 5)
        self.end_flight("replanned", obs)
        self.plan = None
        return policy, "fallback"

    def warning(self, obs):
        """What a pilot would notice on the instruments since the last check, or None."""
        prev = self.prev
        if not prev or obs["landed"] or obs["pe_km"] >= 200:
            return None
        dt = obs["t"] - prev["t"]
        thrust = obs["main"] > 0 or obs["hover"] > 0
        east, before = obs.get("veast", obs["hspeed"]), prev.get("veast", prev["hspeed"])
        need = obs["mass_kg"] * (1 - math.exp(-max(0.0, 7382 - east) / predict.VEX))
        found = []
        if dt >= 5 and thrust and east < 7400 and (east - before) / dt < -0.5:
            found.append(("west", f"the engines are pushing you WEST: veast went from {before:.0f} to {east:.0f} m/s"))
        if dt >= 5 and thrust and east > -408 and (obs["pe_km"] - prev["pe_km"]) / dt < -0.5:
            found.append(("periapsis", f'periapsis is falling under thrust: {prev["pe_km"]:.0f} to {obs["pe_km"]:.0f} km'))
        if obs["vspeed"] < -50 and obs["alt_m"] < 100000 and not self.on_course(obs):
            found.append(("falling", f'falling into the air: altitude {obs["alt_m"] / 1000:.0f} km, vspeed {obs["vspeed"]:.0f} m/s'))
        apt = obs.get("apt_s", -1)
        burning_up = obs["main"] > 0 and obs["pe_km"] > prev["pe_km"]
        burn_planned = self.plan and any(p["until_pe_km"] for p in self.plan["policies"][self.plan["stage"]:])
        if not burn_planned and 200 <= obs["ap_km"] < 1000 and 0 <= apt <= 600 and obs["vspeed"] > -50 and not burning_up:
            f = self.finishing_from("navigator", obs)
            if (f.get("apoapsis_reaches_200km") and 0 < f["finishing_burn_m_s"] <= calc.SHORT_BURN
                    and apt <= f["burn_seconds"] / 2 + 120):
                found.append(("finish", f'apoapsis in {apt:.0f} s: a prograde burn of {f["finishing_burn_m_s"]:.0f} m/s '
                                        f'({f["burn_seconds"]:.0f} s, {f["burn_fuel_kg"]:.0f} kg) raises periapsis to 200 km'))
        if obs["fuel_kg"] < need:
            found.append(("fuel", f'fuel {obs["fuel_kg"]:.0f} kg is less than the {need:.0f} kg still needed for orbit'))
        for key, text in found:
            until, gap = self.muted.get(key, (-1e9, 60))
            if obs["t"] >= until:                            # quiet longer each time it repeats
                self.muted[key] = (obs["t"] + gap, gap * 2)
                return text
        return None

    def checkin(self, obs):
        """True when this is only an instrument check inside the stage being flown."""
        return bool(self.leg) and obs["event"] == "heartbeat" and obs["t"] - self.leg["t0"] < self.leg["policy"]["max_s"] - 0.5

    def slice(self, obs):
        """The rest of the stage, cut at the next instrument check."""
        p, done = self.leg["policy"], obs["t"] - self.leg["t0"]
        part = min(1.0, done / p["ramp_s"])
        check = CHECK_BURN if p["main"] > 0 or p["hover"] > 0 else CHECK_COAST
        return {**p, "pitch0": round(p["pitch0"] + (p["pitch1"] - p["pitch0"]) * part, 2),
                "ramp_s": max(1, p["ramp_s"] - done), "max_s": max(1, min(check, p["max_s"] - done))}

    def decide(self, obs, attempt, restarted):
        if obs["pe_km"] >= 200:                              # exact rule, no model
            return clean_policy({"name": "cutoff", "why": "in orbit, engines off", "max_s": 30}), "rule"
        if restarted:
            self.muted, self.planned_t, self.coasting = {}, -1e9, None
        if self.coasting:
            problem, self.coasting = self.coasting, None
            return self.next_plan(problem, obs, attempt, False)
        if obs["event"].startswith("warning: "):
            if self.plan:
                self.plan["log"].append(obs)
            return self.next_plan(f'{obs["event"]}; before: {json.dumps(brief(self.prev))}', obs, attempt, False)
        if restarted or not self.plan:
            problem = f'the flight restarted: {obs["restart"]}' if restarted else "no plan yet"
            return self.next_plan(problem, obs, attempt, bool(obs["landed"]))
        current, stages = self.plan["stage"], self.plan["policies"]
        self.plan["log"].append(obs)
        more = current + 1 < len(stages)
        if obs["event"] == stages[current]["expected"] and more:       # exact rule: stage done
            return self.next_stage(obs), "rule"
        # novelty: the stage ended early, ran out of time, or the plan is over without orbit
        options = {"escalate": "the plan no longer fits the situation, create a new plan from here"}
        if more:
            options["next_stage"] = "the ship is close enough to what the stage wanted, continue the plan"
        if obs["event"] == "heartbeat" and stages[current]["expected"] != "heartbeat":
            options["keep_flying"] = "the stage is working but needs more time"
        forecast = self.plan["ends"][min(current, len(self.plan["ends"]) - 1)]
        pick = "escalate"
        if len(options) > 1:
            pick = self.system1({"telemetry": json.dumps(brief(obs)), "forecast": json.dumps(forecast)},
                                "The stage ended with an unexpected event. What next, given `telemetry` and `forecast`?", options)
        if pick == "keep_flying":
            self.plan["log"].pop()
            self.stats["system1_choices"] += 1
            return {**stages[current], "pitch0": stages[current]["pitch1"]}, "system1"
        if pick == "next_stage":
            self.stats["system1_choices"] += 1
            return self.next_stage(obs), "system1"
        reason = "the plan is over without orbit" if not more else f'stage {current + 1} ended with {obs["event"]}'
        return self.next_plan(reason, obs, attempt, False)

    def answer(self, seq, policy):
        line = command_line(seq, policy)
        self.record("system0", "command", None, self.obs, {"policy": policy, "line": line})
        (self.io / "cmd.tmp").write_text(line)
        for _ in range(50):                        # the plugin may hold the old file for a moment
            try:
                (self.io / "cmd.tmp").replace(self.io / "cmd.txt")
                return
            except PermissionError:
                time.sleep(0.02)

    def reached(self, obs):
        """Whether this orbit ends the run."""
        return True

    def run(self):
        obs_path, seen, deadline = self.io / "obs.json", 0, time.time() + self.a.minutes * 60
        attempt = 1
        while time.time() < deadline:
            try:
                obs = json.loads(obs_path.read_text())
            except (OSError, ValueError):
                time.sleep(0.5)
                continue
            if obs["seq"] == seen:
                time.sleep(0.2)
                continue
            seen = obs["seq"]
            self.obs = obs
            self.ingest()
            restarted = obs["attempt"] != attempt
            if restarted:
                self.prev = None
            self.note_block(obs, restarted)                  # before a warning renames the event
            if restarted:
                self.leg = None
            alarm = None if restarted else self.warning(obs)
            if alarm:
                obs = {**obs, "event": "warning: " + alarm}
                self.stats["warnings"] += 1
                self.log({"warning": alarm, "t": obs["t"]})
            elif not restarted and obs["pe_km"] < 200 and self.checkin(obs):
                self.answer(obs["seq"], self.slice(obs))
                self.prev = obs
                self.stats["checks"] += 1
                continue
            self.record_evidence(obs, restarted)
            if restarted:
                self.close_flight(obs, attempt)
                self.stats["restarts"] += obs["attempt"] - attempt
                attempt = obs["attempt"]
            if (obs["pe_km"] >= 200 and obs["ap_km"] < 1000 and obs["main"] == 0 and obs["hover"] == 0
                    and self.reached(obs)):
                self.stats["orbit"] = True
                self.end_flight("ORBIT", obs)
                self.note("harness", "lesson", f'ORBIT reached: pe {obs["pe_km"]} km, ap {obs["ap_km"]} km, '
                          f'attempt {attempt}.', "orbit")
                break
            policy, source = self.decide(obs, attempt, restarted)
            self.leg = {"policy": policy, "t0": obs["t"]}
            self.answer(obs["seq"], self.slice(obs))
            self.prev = obs
            self.running = (policy, obs)
            self.stats["decisions"] += 1
            self.log({"obs": obs, "policy": policy["name"], "source": source})
            print(f'#{obs["seq"]} a{attempt} {obs["event"]} alt {obs["alt_m"]:.0f} m ap {obs["ap_km"]:.1f} km '
                  f'-> {policy["name"]} ({source})', flush=True)
        self.ingest()
        if seen:
            self.end_flight("time_up", self.obs)
        if self.reviewer:
            self.reviewer.join(180)
        self.stats["physics"] = self.physics()
        self.save_air(1)
        while self.receipts:
            self.keep_receipts()
        self.debrief()
        self.stats["osg_notes_total"] = self.osg.ask({"op": "notes", "limit": 1})["total"]
        self.stats["osg_streams"] = self.osg.ask({"op": "streams"}).get("streams")
        (self.out / "summary.json").write_text(json.dumps(self.stats, indent=1))
        print(json.dumps(self.stats))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("io", "out", "data", "multi", "compute", "run"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--llm", default="http://127.0.0.1:8080")
    p.add_argument("--minutes", type=float, default=30)
    Crew(p.parse_args()).run()
