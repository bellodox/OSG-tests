#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Every check of the crew must fire when it must, stay quiet when it must, and see the same in the rehearsal as in
flight. Run: python3 test_checks.py. No simulator, OSG runtimes or models are needed: OSG Compute's interval
evaluation is replaced by exact arithmetic here, and System 2 by a list of answers."""
import sys
from fractions import Fraction
from types import SimpleNamespace

sys.dont_write_bytecode = True
import depart
import pilot
import planning
import predict

failures = []


def check(name, ok, seen=""):
    print(("pass " if ok else "FAIL ") + name + ("" if ok else f"  [{seen}]"))
    if not ok:
        failures.append(name)


def exact(op, args):
    at = Fraction(*map(int, args["domain"][0]))
    value = sum(Fraction(int(n), int(d)) * at ** i for i, (n, d) in enumerate(args["coefficients"]))
    return {"receipt": {"body": {"bounds": [[str(value.numerator), str(value.denominator)]]}}}


def crew():
    p = object.__new__(pilot.Pilot)
    p.compute, p.air_table, p.misses = SimpleNamespace(call=exact), {}, {}
    p.stats, p.record, p.log = {"osg_forecasts": 0}, lambda *a, **k: None, lambda e: None
    p.flight = {"since": 1000.0, "at": 0}
    return p


def state(alt, climb, level, fuel, **more):
    east = level - predict.SPIN * (predict.RE + alt) / predict.RE
    pe, ap = predict.orbit(alt, climb, east)
    return {"alt_m": alt, "vspeed": climb, "veast": east, "hspeed": abs(east), "spin": predict.SPIN, "pitch": 0.0,
            "heading": 90.0, "fuel_kg": fuel, "mass_kg": predict.EMPTY + fuel, "landed": 0, "pe_km": pe, "ap_km": ap,
            "t": 1000.0, **more}


PAD = dict(alt_m=0.0, vspeed=0.0, hspeed=0.0, veast=0.0, vnorth=0.0, pitch=0.0, heading=90.0, fuel_kg=750.0,
           mass_kg=1250.0, landed=1, pe_km=-6363.0, ap_km=0.0, dynp_pa=0.0, t=0.0)
NEVER = {"do": "", "action": "burn", "until": "fuel_kg", "is": "below", "value": 1}
KNOWN = [{"do": "", "action": "lift", "until": "alt_km", "is": "above", "value": 117.8},
         {"do": "", "action": "burn50", "until": "level_m_s", "is": "above", "value": 4807.2},
         {"do": "", "action": "holdalt", "until": "peak_km", "is": "above", "value": 719.6}]


def scripted(over_at, goal_at=1e9):
    """A forecast in which the peak goes over the goal's limit, or orbit is reached, after so many seconds."""
    def ahead(obs, spec, seconds=60, correct=True):
        t = obs.get("_t", 0) + seconds
        orbit = goal_at <= t < goal_at + 6
        return {**state(200e3, 0, 7000, 400), "_t": t, "t": seconds, "event": "heartbeat",
                "ap_km": 250 if orbit else 1500 if t >= over_at else 400, "pe_km": 210 if orbit else -100,
                "fuel_kg": 400 - t}
    return ahead


base = state(200e3, 0, 7000, 500, ap_km=400, pe_km=-100)
for name, over_at, goal_at, step, expected in (
        ("peak over the limit in 10 s is flagged", 10, 1e9, NEVER, True),
        ("peak over the limit in 60 s is left for the next look", 60, 1e9, NEVER, False),
        ("orbit reached before the overshoot is not flagged", 12, 8, NEVER, False),
        ("step ending before the overshoot is not flagged", 16, 1e9,
         {**NEVER, "until": "fuel_kg", "is": "below", "value": 392}, False)):
    p = crew()
    p.ahead = scripted(over_at, goal_at)
    why = p.failing(base, step)
    check(name, bool(why) == expected, why)

# near orbit, with the crew's real forecast
near = state(205e3, 0, 7600, 120)
p = crew()
end = p.walk(near, pilot.ACTIONS["burn"])[0]
check("a burn that passes through orbit is seen to reach it", end == "goal", end)
check("and the plan's burn step is not called failing there", p.failing(near, NEVER) is None)
check("falling is flagged", crew().failing(state(50e3, -500, 500, 100), {**NEVER, "action": "coast"}) is not None)
check("a climb that is going well is not flagged",
      crew().failing(state(40e3, 400, 1500, 600), {**NEVER, "action": "nose20"}) is None)


def in_ticks(p, obs, action, step, limit=600.0):
    """As the flight reads it: every half second."""
    o, t = dict(obs), 0.0
    while t < limit and not planning.met(step, pilot.readings(o), t):
        f = p.ahead(o, pilot.ACTIONS[action], pilot.TICK)
        o = {**{k: v for k, v in o.items() if k not in ("mass_kg", "event")}, **f}
        t += pilot.TICK
    return t


step = {"do": "", "action": "burn50", "until": "level_m_s", "is": "above", "value": 2200}
start = state(120e3, 100, 1800, 600)
p = crew()
end, _, rehearsed, _ = p.walk(start, pilot.ACTIONS["burn50"], step, 0.0, 120.0)
flown = in_ticks(p, start, "burn50", step)
check("a step ends in the rehearsal when it ends in flight", end == "over" and abs(rehearsed - flown) <= 1.0,
      f"{end} rehearsed {rehearsed:.1f} s flown {flown:.1f} s")

# waiting on the pad
wait = {"do": "", "action": "wait", "until": "alt_km", "is": "above", "value": 1}
timed = {**wait, "until": "seconds_in_step", "value": 600}
p = crew()
p.pad = PAD
check("waiting for what waiting cannot bring is flagged", p.failing(PAD, wait) is not None)
check("waiting for a time is not", p.failing(PAD, timed) is None)
result = p.rehearse_plan([wait] + KNOWN, wall_s=600)
check("and the rehearsal does not score it as reaching the goal", result["score"] < 1, result["text"][:120])

# what is flown without asking, and saved states
p = crew()
p.best_phi = 0.285
check("the best crashed flight's actions can be reflexes", p.proven() <= 0.285)
check("a much worse action cannot", p.proven() > 0.2)
p.planner = SimpleNamespace(steps=KNOWN)
save = {"at": 2, "flown": [dict(s) for s in KNOWN[:2]], "save": [1]}
check("a saved state fits the plan that reached it", p.usable(save))
p.planner.steps = KNOWN[:2] + [NEVER]
check("and still fits when only later steps change", p.usable(save))
p.planner.steps = [NEVER] + KNOWN[1:]
check("but not when an earlier step changes", not p.usable(save))
p.restore_fails, p.can_restore = 0, True
p.restore_failed(save)
check("one failed restore does not end saved-state practice", p.can_restore and save["save"] is None)
p.restore_failed({"save": 1}), p.restore_failed({"save": 1})
check("three do", not p.can_restore)


# the planner
def planner(scores):
    memory = SimpleNamespace(note=lambda *a, **k: None, graph=lambda *a, **k: None, notes=lambda *a: [],
                             graphrag=lambda *a: [])
    out = planning.Planner("", memory, lambda *a, **k: None, lambda e: None, "x", "goal", {"burn": "b"}, ("fuel_kg",),
                           lambda steps: {"score": scores[steps[0]["value"]], "text": ""})
    out.ask = lambda *a: {"questions": []}
    return out


p, called = planner({}), []
p.first = called.append
p.revise("it crashed")
check("a crew without a plan writes one after a failure", len(called) == 1)
p = planner({1.0: 0.9, 2.0: 0.86, 3.0: 0.81})
p.adopt(([{**NEVER, "value": 1.0, "do": ""}], {"score": 0.9, "text": ""}), "x")
for value, kept in ((2.0, 2.0), (3.0, 2.0)):
    p.draft = lambda *a, v=value: ([{**NEVER, "value": v}], {"score": p.rehearse([{"value": v}])["score"], "text": ""})
    p.failed = 0
    p.revise("it crashed")
    check(f"after trying a plan worth {p.rehearse([{'value': value}])['score']} the plan is {kept:g}",
          p.steps[0]["value"] == kept, p.steps[0]["value"])

# the Moon part
facts = {"tgt_dist_km": 100000.0}
steps = [{"action": "coast", "until": "tgt_dist_km", "is": "below", "value": 30000},
         {"action": "braking", "until": "ecc", "is": "below", "value": 1}]
check("a coast step holds until its reading", depart.step_now(steps, 0, 0.0, 10.0, {**facts, "ecc": 2})[0] == 0)
check("and is over once it is reached",
      depart.step_now(steps, 0, 0.0, 10.0, {"tgt_dist_km": 20000, "ecc": 2})[0] == 1)
check("a burn moves the plan past its step", depart.after_burn(steps, 0, "braking") == 2)
worst = []
for total in [x / 10 for x in range(2, 4000)]:
    left, last = total, total
    while left > 1e-9:
        last = depart.piece(left)
        left -= last
    if total > 2:
        worst.append(last)
check("no burn ends in a piece under 2 s", min(worst) >= 2 - 1e-9, min(worst))

print(f"{len(failures)} failed")
sys.exit(1 if failures else 0)
