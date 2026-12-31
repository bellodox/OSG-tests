#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Pilot mode: System 1 (Laya) flies.

At every check Laya picks the engine setting and the nose pitch. Each option says what happened when it
was taken in similar moments of earlier flights, read from the telemetry stored in OSG. Nothing is
forecast. System 2 (Granite) writes a short plan before take-off, after a restart, and when Laya asks.
System 0 (the plugin) holds the chosen setting until the next check. Code overrides Laya only to prevent
a crash, and every override is logged."""
import argparse, json, math, time

from crew import Crew, MODES, clean_policy

GOAL = "orbit: low side over 200 km, peak under 990 km, then engine off"
PITCH = {"up30": 30, "up10": 10, "hold": 0, "down10": -10, "down30": -30}
ENGINE = {"hover": "hover up", "main": "engine on", "off": "engine off", "prograde": "orbit burn",
          "ask": "ask commander"}      # short: Laya cuts each option to about 35 tokens
AP_MARKS = (50, 100, 150, 200, 210, 220, 230, 250, 300, 500, 990)    # km: wake Laya when the peak passes
PE_MARKS = (-1000, 0, 100, 201)                                      # km: and when the low side passes
APT_MARKS = (120, 60, 30, 10)                                        # s before the peak, when coasting high
SHARED = f"""You are the commander of ShuttlePB PB-01, to be flown from the pad at Cape Canaveral into orbit.
{GOAL}
Vehicle: empty 500 kg, full fuel 750 kg, main engine 30000 N along the nose, hover engine 15000 N upward,
exhaust velocity 50000 m/s, small wings (air matters below 80 km). The planet turns east; orbit needs about
7380 m/s of east speed at 200 km. You do not fly. A pilot picks, every 10 to 60 seconds, one engine setting
(hover, main, off, prograde burn) and a nose pitch change. You write a short plan in plain words for the
pilot: which setting and pitch at which height or speed, when to cut, when to burn."""


def commanded(applied, pitch, seconds):
    """A command as the pilot's two choices: engine, and the nose pitch it asked for at its end."""
    if applied["main"] > 0:
        if int(applied["mode"]) == MODES.index("prograde"):
            return "prograde", None, pitch
        end = applied["pitch0"] + (applied["pitch1"] - applied["pitch0"]) * min(1.0, seconds / max(1, applied["ramp_s"]))
        d = end - pitch
        move = "up30" if d >= 20 else "up10" if d >= 5 else "down30" if d <= -20 else "down10" if d <= -5 else "hold"
        return "main", move, end
    return ("hover" if applied["hover"] > 0 else "off"), None, pitch


def moment(s, pitch):
    return {"landed": int(bool(s.get("landed"))), "alt": s["alt_m"] / 1000, "veast": s.get("veast", s["hspeed"]),
            "vs": s["vspeed"], "ap": max(0.0, min(1000.0, s["ap_km"])), "pe": max(-1000.0, min(1000.0, s["pe_km"])),
            "apt": max(0.0, min(1000.0, s.get("apt_s", 0))), "pitch": pitch}


SCALE = {"alt": 8, "veast": 600, "vs": 120, "ap": 40, "pe": 200, "pitch": 30}


def far(a, b):
    total = sum(((a[k] - b[k]) / v) ** 2 for k, v in SCALE.items())
    if a["alt"] > 80 and b["alt"] > 80:
        total += ((a["apt"] - b["apt"]) / 200) ** 2
    return math.sqrt(total)


class Pilot(Crew):
    def __init__(self, a):
        super().__init__(a)
        if not self.laya:
            raise SystemExit("pilot mode needs System 1 (Laya), and it did not load")
        self.pitch, self.plan_text, self.asked, self.last = 0.0, None, 0, "none"
        self.reasons, self.since_plan = set(), 0
        self.stats.update(pilot_choices=0, guard_overrides=0, laya_errors=0, commander_plans=0)
        self.learn()

    def shared_prompt(self):
        return SHARED

    # ---- past flights ---------------------------------------------------------
    def stream(self, run, attempt, count):
        out = []
        for start in range(1, count + 1, 500):
            r = self.osg.ask({"op": "range", "run": run, "attempt": attempt, "from": start, "n": 500})
            out += r.get("samples", [])
        return out

    def learn(self, flying=None):
        """Turn each finished flight in OSG telemetry into one record per command: the moment, the choice,
        what it gained, and how the flight ended. Once per flight; flights of any run count."""
        done = {json.loads(n["text"])["f"] for n in self.notes("pilot_flight", 10**6)}
        streams = self.osg.ask({"op": "streams"}).get("streams") or []
        for x in streams:
            run, attempt, f = x["runId"], x["epoch"], f'{x["runId"]}/{x["epoch"]}'
            if f in done or (run, attempt) == flying:
                continue
            samples = self.stream(run, attempt, x["samples"])
            acts = [i for i, s in enumerate(samples) if "applied" in s]
            if not acts:
                continue
            orbit = any(s["pe_km"] >= 200 and s["ap_km"] < 1000 and not s["main"] and not s["hover"] for s in samples)
            end = "orbit" if orbit else "no orbit"
            later = next((y for y in streams if y["runId"] == run and y["epoch"] == attempt + 1), None)
            if later and not orbit:
                first = self.stream(run, attempt + 1, min(5, later["samples"]))
                end = "crash: " + next((s["restart"] for s in first if s.get("restart")), "restart")
            pitch, path, before = 0.0, [], None
            for n, i in enumerate(acts):
                a = samples[i]
                b = samples[acts[n + 1]] if n + 1 < len(acts) else samples[-1]
                seconds = b["t"] - a["t"]
                if seconds < 0.5:
                    continue
                engine, move, after = commanded(a["applied"], pitch, seconds)
                m = moment(a, pitch)
                gain = [round(b.get("veast", 0) - a.get("veast", 0)), round((b["alt_m"] - a["alt_m"]) / 1000, 2),
                        round(max(-500.0, min(500.0, b["ap_km"] - a["ap_km"])), 1)]
                self.note("historian", "pilot", json.dumps({"f": f, "m": {k: round(v, 1) for k, v in m.items()},
                          "a": [engine, move], "d": gain, "s": round(seconds, 1), "o": end}, separators=(",", ":")))
                step = f"{engine}{f' nose {after:.0f}' if engine == 'main' else ''}"
                if engine != before or (engine == "main" and abs(after - pitch) >= 5 and len(path) < 8):
                    path.append(f"{a['alt_m'] / 1000:.0f} km: {step}")
                pitch, before = after, engine
            self.note("historian", "pilot_flight", json.dumps({"f": f, "end": end, "path": path[:12],
                      "peak_km": round(min(1000, max((s["ap_km"] for s in samples if not s["landed"]), default=0)))},
                      separators=(",", ":")))
        self.records = [json.loads(n["text"]) for n in self.notes("pilot", 10**6)]
        self.flights_seen = [json.loads(n["text"]) for n in self.notes("pilot_flight", 10**6)]

    def similar_moments(self, obs):
        now = moment(obs, self.pitch)
        found = [(far(now, r["m"]), r) for r in self.records if r["m"]["landed"] == now["landed"]]
        return [r for d, r in sorted(found, key=lambda x: x[0])[:40] if d <= 3]

    @staticmethod
    def told(records):
        """What a choice did in similar moments, in words."""
        if not records:
            return "never tried"
        n = len(records)
        orbit = sum(r["o"] == "orbit" for r in records)
        crash = sum(r["o"].startswith("crash") for r in records)
        east, height, peak = (sum(r["d"][k] * 20 / max(20, r["s"]) for r in records) / n for k in range(3))
        return f"{n}x, orbit {orbit}, crash {crash}; east{east:+.0f} up{height:+.0f} peak{peak:+.0f}"

    # ---- the commander --------------------------------------------------------
    def brief_now(self, obs):
        return (f"{'on the pad, ' if obs['landed'] else ''}height {obs['alt_m'] / 1000:.1f} km, climbing "
                f"{obs['vspeed']:.0f} m/s, east speed {obs.get('veast', 0):.0f} m/s, peak of path {obs['ap_km']:.0f} km, "
                f"low side {obs['pe_km']:.0f} km, {obs.get('apt_s', -1):.0f} s to the peak, fuel {obs['fuel_kg']:.0f} kg, "
                f"nose {obs['pitch']:.0f} deg")

    def plan_for(self, obs, problem):
        best = sorted(self.flights_seen, key=lambda x: (x["end"] != "orbit", -x["peak_km"]))[:3]
        history = "\n".join(f'{x["end"]}: ' + "; ".join(x["path"][:8]) for x in best) or "none yet"
        task = (f"EARLIER FLIGHTS (what was commanded at which height):\n{history[:1500]}\n"
                f"NOW: {self.brief_now(obs)}\n{problem}\nWrite the plan for the pilot, at most 80 words, plain text.")
        try:
            text = self.llm(task, 150, False).strip()
        except Exception as e:
            self.log({"system2_error": repr(e)})
            return
        if text:
            self.plan_text = text[:400]
            self.stats["commander_plans"] += 1
            self.note("commander", "pilot_plan", json.dumps({"problem": problem, "plan": self.plan_text}))

    # ---- System 1 flies -------------------------------------------------------
    def choose(self, obs, may_ask):
        near = self.similar_moments(obs)
        if obs["landed"]:
            engines = ["hover", "main"]
        else:
            engines = ["main", "off", "prograde"] + (["hover"] if obs["alt_m"] < 2000 else []) + (["ask"] if may_ask else [])
        criteria = {e: ENGINE[e] + ("" if e == "ask" else " - " + self.told([r for r in near if r["a"][0] == e]))
                    for e in engines}
        pitches = {k: f"nose {max(-30, min(90, self.pitch + d)):.0f} - "
                      + self.told([r for r in near if r["a"] == ["main", k]]) for k, d in PITCH.items()}
        state = {"now": self.brief_now(obs), "goal": GOAL, "key": "Nx = past tries; east m/s, up km, peak km gained",
                 "plan": self.plan_text or "none", "last": self.last}
        questions = {"engine": {"type": "choice", "criteria": criteria, "instructions": "Pilot: engine now?"},
                     "pitch": {"type": "choice", "criteria": pitches, "instructions": "Pilot: nose now?"}}
        began = time.time()
        try:
            r = self.laya.predict(state, questions)
            engine, move = r["answers"]["engine"]["choice"], r["answers"]["pitch"]["choice"]
            assert engine in criteria and move in PITCH
        except Exception as e:                        # recorded; the last setting stays
            self.stats["laya_errors"] += 1
            self.log({"laya_error": repr(e)})
            r, engine, move = None, self.last.split()[0] if self.last.split()[0] in engines else engines[0], "hold"
        took = time.time() - began
        fit = self.fit_of(state, questions)
        self.stats["system1_calls"] += 1
        self.stats["system1_seconds"] = round(self.stats["system1_seconds"] + took, 2)
        self.record("system1", "laya", "pilot", {"state": state, "questions": questions, "similar": len(near), "fit": fit}, r,
                    round(took, 3))
        self.note("pilot", "choice", json.dumps({"t": round(obs["t"]), "now": state["now"], "similar": len(near),
                  "engine": engine, "pitch": move}, separators=(",", ":")))
        return engine, move

    def fit_of(self, state, questions):
        """How much of the question Laya could read: tokens per option if cut, state tokens dropped."""
        try:
            from laya.common import build_sequence
            out = {}
            for k, q in questions.items():
                *_, head, body = build_sequence(self.laya.tok, state, self.laya._to_internal(q),
                                                self.laya.cfg.get("max_len", 512),
                                                self.laya.cfg.get("head_max_len", 192),
                                                return_stats=True, return_truncation_stats=True)
                out[k] = {"tokens_per_option": head["tokens_per_option"], "state_dropped": body["state_tokens_dropped"]}
            return out
        except Exception as e:
            return {"unmeasured": repr(e)[:120]}

    def guard(self, obs):
        """Only what prevents a crash or a restart: (engine, pitch, reason) or None."""
        if not obs["landed"] and obs["alt_m"] < 60000 and obs["vspeed"] < -5 and obs["alt_m"] / -obs["vspeed"] < 60:
            low = obs["alt_m"] < 2000
            return "hover" if low else "main", self.pitch if low else 45.0, "about to hit the ground"
        if obs["ap_km"] >= 900 and (obs["main"] > 0 or obs["hover"] > 0):
            return "off", self.pitch, "peak close to the 1000 km restart limit"
        return None

    def command(self, engine, pitch, obs, why):
        thrust = engine in ("hover", "main", "prograde")
        alt, apt = obs["alt_m"], obs.get("apt_s", -1)
        if thrust:
            seconds = 10 if alt < 2000 else 20
        else:
            seconds = 10 if alt > 80000 and 0 < apt < 150 else 60 if alt > 80000 else 20
        p = {"name": f"pilot-{engine}", "why": why, "heading": 90, "max_s": seconds,
             "main": int(engine in ("main", "prograde")), "hover": int(engine == "hover"),
             "mode": MODES.index("prograde") if engine == "prograde" else 0,
             "pitch0": obs["pitch"] if engine == "main" else 0, "pitch1": pitch if engine == "main" else 0, "ramp_s": 5}
        if thrust:
            p["until_ap_km"] = next((m for m in AP_MARKS if m > obs["ap_km"] + 1), 990)
            p["until_pe_km"] = next((m for m in PE_MARKS if m > obs["pe_km"] + 1), 0)
            if engine == "hover" and alt < 200:
                p["until_alt_m"] = 200
        elif alt > 80000:
            p["until_apt_s"] = next((m for m in APT_MARKS if m < apt - 5), 0)
        floor = -max(5.5, alt / 55)          # falling faster than this leaves under a minute: look at once
        if not obs["landed"] and alt < 60000 and obs["vspeed"] > floor:
            p["min_vspeed"] = floor
            if alt < 2000:
                p["max_s"] = min(seconds, 5)
        return clean_policy(p)

    def decide(self, obs, attempt, restarted):
        if restarted:
            self.pitch, self.last = 0.0, "none"
            self.since_plan += 1
            if obs["restart"] not in self.reasons or self.since_plan >= 3:      # something new, or stuck
                self.reasons.add(obs["restart"])
                self.since_plan = 0
                self.plan_for(obs, f'The flight restarted: {obs["restart"]}.')
        elif self.plan_text is None:
            self.plan_for(obs, "Before take-off.")
        self.asked += 1
        over = self.guard(obs)
        if over:
            engine, pitch, reason = over
            self.stats["guard_overrides"] += 1
            self.log({"guard": reason, "t": obs["t"], "engine": engine})
            self.record("harness", "guard", None, obs, {"engine": engine, "pitch": pitch, "reason": reason})
            source, why = "guard", "crash prevention: " + reason
        else:
            engine, move = self.choose(obs, self.asked >= 10)
            if engine == "ask":
                self.asked = 0
                self.stats["escalations"] += 1
                self.plan_for(obs, "The pilot asks for advice.")
                engine, move = self.choose(obs, False)
            pitch = max(-30.0, min(90.0, self.pitch + PITCH[move])) if engine == "main" else self.pitch
            self.stats["pilot_choices"] += 1
            source, why = "system1", "Laya's choice"
        self.pitch = pitch
        self.last = f"{engine} nose {pitch:.0f}"
        return self.command(engine, pitch, obs, why), source

    # ---- the loop's other hooks -------------------------------------------------
    def warning(self, obs):
        return None                      # Laya sees the instruments at every check

    def checkin(self, obs):
        return False                     # every check is a decision

    def close_flight(self, obs, attempt):
        """After a restart: the flight that just ended becomes past experience at once."""
        self.ingest()
        self.learn((self.a.run, obs["attempt"]))
        self.save_air(1)
        self.keep_receipts()
        self.debrief()

    def run(self):
        super().run()
        self.learn()
        self.stats["osg_notes_total"] = self.osg.ask({"op": "notes", "limit": 1})["total"]
        (self.out / "summary.json").write_text(json.dumps(self.stats, indent=1))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("io", "out", "data", "multi", "compute", "run"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--llm", default="http://127.0.0.1:8080")
    p.add_argument("--minutes", type=float, default=30)
    Pilot(p.parse_args()).run()
