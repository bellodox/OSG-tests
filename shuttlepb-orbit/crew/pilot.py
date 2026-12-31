#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Pilot mode: System 1 (Laya) flies, by answering five questions with a save point at each.

A flight is five choices: hover height, nose leaving hover, nose above 20 km, engine cut, orbit burn time.
System 0 (the plugin) holds the chosen command until that part of the flight ends; the engine is not
touched between questions. The ship's exact state is saved at every question and stored in OSG with each
choice tried from it and how it ended: a flight tree. A failure marks the choice that led to it and the
ship goes back to the nearest save point with a choice left. Laya's preference and the tree's results
pick the next choice together. System 2 (Granite) is asked only when every choice at a save point has
failed, for other values to try. Orbit found through save points is flown again from the pad."""
import argparse, json, time

from crew import Crew, MODES, clean_policy

GOAL = "orbit: low side over 200 km, peak under 990 km, then engine off"
TREE = 1                    # stored trees are read only if their moments mean the same
# name, question, first options, range for values System 2 proposes, option text
MOMENTS = [
    ("hover", "how high to hover after take-off?", [200, 1000], (100, 3000), "hover to {} m"),
    ("nose", "nose angle when leaving hover?", [10, 20, 30, 45, 60], (5, 85), "main engine, nose {} deg up"),
    ("nose20", "nose angle above 20 km?", [0, 5, 15, 30], (-10, 45), "nose {} deg up"),
    ("cut", "at what peak height cut the engine?", [150, 205, 250, 400, 1000], (120, 990), "cut at {} km peak"),
    ("lead", "how long before the peak start the orbit burn?", [300, 60, 12, 0], (0, 900),
     "burn {} s before the peak"),
]
STAGES = ["hover", "nose", "nose20", "cut", "coast"]      # what System 0 flies after each choice
SEEN = ("alt_m", "vspeed", "veast", "pitch", "fuel_kg", "ap_km")
SHARED = f"""You are the commander of ShuttlePB PB-01, to be flown from the pad at Cape Canaveral into orbit.
{GOAL}
Vehicle: empty 500 kg, full fuel 750 kg, main engine 30000 N along the nose, hover engine 15000 N upward,
small wings. A pilot flies it in five choices: hover height, nose angle leaving hover, nose angle above
20 km, the peak height at which the engine is cut, and how long before the peak the orbit burn starts.
You are asked only when every value tried at one of these has failed: propose other values."""


def parts(key):
    return key.split("/") if key else []


def seen(obs):
    return {k: obs.get(k, 0) for k in SEEN}


def differs(before, after):
    """What a restore did not give back. The second reading is one physics step later."""
    limit = {"alt_m": 5 + 0.05 * abs(before["vspeed"]), "vspeed": 3, "veast": 3, "pitch": 2, "fuel_kg": 1,
             "ap_km": 2 + 0.01 * abs(before["ap_km"])}
    return {k: round(after.get(k, 0) - before[k], 2) for k in SEEN if abs(after.get(k, 0) - before[k]) > limit[k]}


class Pilot(Crew):
    def __init__(self, a):
        super().__init__(a)
        if not self.laya:
            raise SystemExit("pilot mode needs System 1 (Laya), and it did not load")
        self.path, self.forced, self.winning = [], [], []
        self.stage = self.target = None
        self.started_tree = self.checked = self.confirm = self.confirming = self.halted = False
        self.can_restore = self.continuous = True
        self.stats.update(pilot_choices=0, crashes=0, restores=0, rewinds=0, laya_errors=0, commander_proposals=0)
        self.load_tree()

    def shared_prompt(self):
        return SHARED

    # ---- the flight tree, kept in OSG ------------------------------------------------
    def stored(self, kind):
        return [r for r in (json.loads(n["text"]) for n in self.notes(kind, 10**6)) if r.get("t") == TREE]

    def load_tree(self):
        """Save points, choices and results of every earlier run."""
        self.tree, self.counts = {}, {}
        for r in self.stored("savepoint"):
            self.tree.setdefault(r["k"], self.blank(r["k"], r["save"], r["seen"]))
        for r in self.stored("flight_tree"):
            if r["k"] in self.tree:
                self.tree[r["k"]]["o"].update(r["o"])
                self.tree[r["k"]]["x"] = r["x"]
        for r in self.stored("outcome"):
            self.counts.setdefault((r["q"], r["v"]), [0, 0])[0 if r["ok"] else 1] += 1
        self.log({"tree_loaded": len(self.tree)})

    @staticmethod
    def blank(key, save, state):
        return {"save": save, "seen": state, "x": False,
                "o": {str(v): "untried" for v in MOMENTS[len(parts(key))][2]}}

    def put(self, actor, kind, record):
        self.note(actor, kind, json.dumps({"t": TREE, **record}, separators=(",", ":")))

    def keep(self, key):
        self.put("historian", "flight_tree", {"k": key, "o": self.tree[key]["o"], "x": self.tree[key]["x"]})

    def count(self, depth, value, ok, why):
        name = MOMENTS[depth][0]
        self.counts.setdefault((name, value), [0, 0])[0 if ok else 1] += 1
        self.put("historian", "outcome", {"q": name, "v": value, "ok": ok, "why": why})

    def alive(self, key):
        p = parts(key)
        return all(self.tree.get("/".join(p[:i]), {}).get("o", {}).get(p[i]) != "dead" for i in range(len(p)))

    def deepest(self):
        """The save point furthest into a flight that still has a choice left."""
        if "" not in self.tree:
            return ""
        left = [k for k, n in self.tree.items() if self.alive(k) and any(s != "dead" for s in n["o"].values())]
        return max(left, key=lambda k: len(parts(k))) if left else None

    def labels(self, path):
        return [MOMENTS[i][4].format(v) for i, v in enumerate(path)]

    def fail(self, reason):
        """A branch ended without orbit: blame its last choice, then whatever has no choice left."""
        if self.confirming:          # the save points did not stand for a whole flight
            self.confirming, self.can_restore = False, False
            self.stats["full_flight_failed"] = reason
        self.stage, self.forced = None, []
        if not self.path:
            return
        self.log({"branch": self.labels(self.path), "end": reason})
        self.put("historian", "branch", {"run": self.a.run, "path": self.path, "end": reason})
        self.kill(self.path, reason)
        self.path = []

    def kill(self, path, reason):
        depth, key, value = len(path) - 1, "/".join(path[:-1]), path[-1]
        node = self.tree[key]
        node["o"][value] = "dead"
        self.count(depth, value, False, reason)
        if all(s == "dead" for s in node["o"].values()) and not node["x"]:
            node["x"] = True
            for v in self.propose(depth, node, reason):
                node["o"][v] = "untried"
        self.keep(key)
        if depth and all(s == "dead" for s in node["o"].values()):
            self.kill(path[:-1], "every choice after it failed")

    # ---- System 2: only when a save point has nothing left -------------------------------
    def propose(self, depth, node, reason):
        name, question, _, (low, high), _ = MOMENTS[depth]
        task = (f"Question: {question}\nTried and failed: {', '.join(node['o'])}. Last failure: {reason}.\n"
                f"State at this question: {json.dumps(node['seen'])}\n"
                f"Propose two other values between {low} and {high}. Reply with JSON.")
        schema = {"type": "object", "required": ["values"], "properties": {
            "values": {"type": "array", "maxItems": 2, "items": {"type": "number"}}}}
        try:
            raw = json.loads(self.llm(task, 100, False, schema))["values"]
            values = [f"{v:g}" for v in (round(float(x)) for x in raw) if low <= v <= high]
        except Exception as e:
            self.log({"system2_error": repr(e)})
            values = []
        new = [v for v in dict.fromkeys(values) if v not in node["o"]][:2]
        self.stats["commander_proposals"] += len(new)
        self.put("commander", "proposal", {"q": name, "tried": list(node["o"]), "new": new})
        return new

    # ---- System 1: the five questions -------------------------------------------------
    def brief_now(self, obs):
        return (f"{'on the pad, ' if obs['landed'] else ''}height {obs['alt_m'] / 1000:.1f} km, climbing "
                f"{obs['vspeed']:.0f} m/s, east speed {obs.get('veast', 0):.0f} m/s, peak of path {obs['ap_km']:.0f} km, "
                f"fuel {obs['fuel_kg']:.0f} kg, nose {obs['pitch']:.0f} deg")

    def choose(self, obs, depth, node):
        name, question, _, _, text = MOMENTS[depth]
        left = [v for v, s in node["o"].items() if s != "dead"]
        known = [v for v in left if node["o"][v] == "orbit"]
        if known or len(left) == 1:
            return (known or left)[0], "osg"
        counts = {v: self.counts.get((name, v), [0, 0]) for v in left}
        criteria = {v: f"{text.format(v)} - " + (f"worked {ok}, failed {bad}" if ok + bad else "never tried")
                    for v, (ok, bad) in counts.items()}
        state = {"now": self.brief_now(obs), "goal": GOAL, "record": "each option says how it ended before"}
        questions = {name: {"type": "choice", "criteria": criteria, "instructions": "Pilot: " + question}}
        began, r = time.time(), None
        try:
            r = self.laya.predict(state, questions)
            answer = r["answers"][name]
            own, p = answer["choice"], answer["probabilities"]
        except Exception as e:                        # recorded; the tree's results alone decide
            self.stats["laya_errors"] += 1
            self.log({"laya_error": repr(e)})
            own, p = None, {v: 1.0 for v in left}
        took = time.time() - began
        score = {v: p.get(v, 0) * (counts[v][0] + 1) / (sum(counts[v]) + 2) for v in left}
        value = max(left, key=score.get)
        self.stats["system1_calls"] += 1
        self.stats["pilot_choices"] += 1
        self.stats["system1_seconds"] = round(self.stats["system1_seconds"] + took, 2)
        self.record("system1", "laya", "pilot", {"state": state, "questions": questions,
                    "fit": self.fit_of(state, questions)}, r, round(took, 3))
        self.put("pilot", "choice", {"q": name, "laya": own, "flown": value, "p": p, "counts": counts})
        return value, "system1+osg"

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

    # ---- System 0 commands ----------------------------------------------------------
    def command(self, name, obs):
        v = [float(x) for x in self.path]
        if name == "hover":
            p = {"hover": 1, "until_alt_m": v[0]}
        elif name == "nose":
            p = {"main": 1, "pitch0": v[1], "pitch1": v[1], "until_alt_m": 20000}
        elif name == "nose20":
            p = {"main": 1, "pitch0": v[2], "pitch1": v[2], "until_ap_km": 100}
        elif name == "cut":
            p = {"main": 1, "pitch0": v[2], "pitch1": v[2], "until_ap_km": min(v[3], 990)}
        elif name == "coast":
            p = {"until_apt_s": max(v[4], 1)}
        elif name == "burn":
            p = {"main": 1, "mode": MODES.index("prograde"), "until_pe_km": 201,
                 "until_ap_km": 990 if obs["ap_km"] < 985 else 0}
        else:
            p = {}                              # cutoff: everything off
        return clean_policy({"name": f"pilot-{name}", "why": " > ".join(self.labels(self.path))[:300],
                             "heading": 90, "ramp_s": 1, "max_s": 5 if name == "cutoff" else 3600, **p})

    def begin(self, name, obs):
        expect, limit = {"hover": ("altitude_reached", 300), "nose": ("altitude_reached", 900),
                         "nose20": ("apoapsis_reached", 1500), "cut": ("apoapsis_reached", 1500),
                         "coast": ("apoapsis_time_reached", 3600), "burn": ("periapsis_reached", 900),
                         "cutoff": (None, 60)}[name]
        self.stage = {"name": name, "expect": expect, "limit": limit, "t0": obs["t"],
                      "policy": self.command(name, obs)}
        return self.stage["policy"]

    def hold(self, obs, why, seconds=1):
        return clean_policy({"name": "hold", "why": why, "max_s": seconds, "pitch0": obs["pitch"],
                             "pitch1": obs["pitch"]}), "harness"

    def request(self, obs, kind, save=()):
        """Read by the plugin together with the command that answers this observation."""
        (self.io / "restore.txt").write_text(" ".join([str(obs["seq"]), str(kind), *(repr(float(x)) for x in save)]))

    def restore(self, obs, key, why):
        self.stage, self.target = None, key
        self.stats["restores"] += 1
        self.request(obs, 1, self.tree[key]["save"])
        self.log({"restore": self.labels(parts(key)), "why": why, "t": obs["t"]})
        return self.hold(obs, why)

    def rewind(self, obs, why):
        self.stage, self.path = None, []
        self.stats["rewinds"] += 1
        self.request(obs, 0)
        self.log({"rewind": why, "t": obs["t"]})
        return self.hold(obs, why)

    def go(self, obs):
        """Continue from the deepest save point that has a choice left."""
        key = self.deepest()
        self.stage, self.path, self.forced = None, [], []
        if key is None:
            self.halted = self.stats["search_exhausted"] = True
            return self.hold(obs, "every choice has failed", 60)
        if key and self.can_restore and self.tree[key]["save"]:
            return self.restore(obs, key, "next choice from a save point")
        self.forced = parts(key)                    # flown again from the pad
        if obs["landed"] and self.continuous:
            return self.moment(obs)
        return self.rewind(obs, "back to the pad")

    def arrived(self, obs):
        key, self.target, self.continuous = self.target, None, False
        off = differs(self.tree[key]["seen"], obs)
        self.log({"restored": self.labels(parts(key)), "not_restored": off})
        self.put("harness", "restore_check", {"k": key, "off": off})
        if off:                                     # the same commands are then flown from the pad
            self.can_restore, self.stats["restore_failed"] = False, off
            self.forced = parts(key)
            return self.rewind(obs, "the restore did not give back the saved state")
        self.stats["restore_checks_passed"] = self.stats.get("restore_checks_passed", 0) + 1
        self.path, self.forced = parts(key), []
        return self.moment(obs)

    def moment(self, obs):
        depth, key = len(self.path), "/".join(self.path)
        node = self.tree.get(key)
        if node is None:
            node = self.tree[key] = self.blank(key, obs.get("save") if depth else None, seen(obs))
            self.put("historian", "savepoint", {"k": key, "save": node["save"], "seen": node["seen"]})
        if (depth == 1 and not self.checked and self.can_restore and node["save"] and not (self.forced or self.confirming)
                and "orbit" not in node["o"].values()):
            self.checked = True
            return self.restore(obs, key, "check that a restore gives back the same state")
        if depth < len(self.forced):
            value, source = self.forced[depth], "replay"
        elif all(s == "dead" for s in node["o"].values()):
            return self.go(obs)
        else:
            value, source = self.choose(obs, depth, node)
        if node["o"].get(value) == "untried":
            node["o"][value] = "open"
            self.keep(key)
        self.path.append(value)
        return self.begin(STAGES[depth], obs), source

    def fly(self, obs):
        """A heartbeat within a stage keeps the command; its end asks the next question."""
        name, event = self.stage["name"], obs["event"]
        if name in STAGES[:4] and event == self.stage["expect"]:
            self.stage = None
            return self.moment(obs)
        if name == "coast" and event == self.stage["expect"]:
            return self.begin("burn", obs), "system0"
        if name == "burn" and (event == self.stage["expect"] or obs["pe_km"] >= 200):
            return self.begin("cutoff", obs), "rule"
        if name == "cutoff":
            reason = f"no orbit after cut-off: low side {obs['pe_km']:.0f} km, peak {obs['ap_km']:.0f} km"
        elif name == "burn" and event == "apoapsis_reached":
            reason = "peak reached 990 km during the burn"
        elif name in ("coast", "burn") and obs["vspeed"] < 0 and obs["alt_m"] < 100000 and obs["pe_km"] < 100:
            reason = "fell back"
        elif event == "not_moving":
            reason = "stopped on the ground"
        elif obs["t"] - self.stage["t0"] > self.stage["limit"]:
            reason = f"{name} did not finish in time"
        else:
            return self.stage["policy"], "system0"
        self.fail(reason)
        return self.go(obs)

    def decide(self, obs, attempt, restarted):
        if restarted:
            if obs["restart"] == "restored" and self.target is not None:
                return self.arrived(obs)
            self.continuous, self.target, self.stage = True, None, None          # back on the pad
            if obs["restart"] == "rewind":
                self.path = []
                return self.moment(obs)
            self.stats["crashes"] += 1
            self.fail("crash: " + obs["restart"])
            return self.go(obs)
        if self.target is not None:                                             # the restore did not happen
            self.can_restore, self.forced, self.target = False, parts(self.target), None
            return self.rewind(obs, "the plugin did not restore")
        if self.confirm:
            self.confirm, self.confirming, self.forced = False, True, list(self.winning)
            return self.rewind(obs, "flying the orbit choices again from the pad")
        if self.halted:
            return self.hold(obs, "every choice has failed", 60)
        if not self.started_tree:
            self.started_tree = True
            if "orbit" not in self.tree.get("", {}).get("o", {}).values():      # else follow it from the pad
                return self.go(obs)
        if self.stage is None:
            return self.moment(obs)
        return self.fly(obs)

    def reached(self, obs):
        """Orbit ends the run only when it was one flight from the pad."""
        if not self.confirming:
            self.put("historian", "branch", {"run": self.a.run, "path": self.path, "end": "orbit"})
            for depth, value in enumerate(self.path):
                key = "/".join(self.path[:depth])
                self.tree[key]["o"][value] = "orbit"
                self.keep(key)
                self.count(depth, value, True, "orbit")
        self.log({"orbit": self.labels(self.path), "from_pad": self.continuous})
        if self.continuous:
            return True
        self.stats["orbit_after_restores"] = True
        self.winning, self.confirm = list(self.path), True
        return False

    # ---- the loop's other hooks -------------------------------------------------
    def warning(self, obs):
        return None

    def checkin(self, obs):
        return False

    def record_evidence(self, obs, restarted):
        if not (restarted and obs["restart"] in ("restored", "rewind")):        # a requested reset is no evidence
            super().record_evidence(obs, restarted)

    def close_flight(self, obs, attempt):
        self.ingest()
        self.save_air(1)
        self.keep_receipts()

    def run(self):
        super().run()
        self.stats["save_points"] = len(self.tree)
        (self.out / "summary.json").write_text(json.dumps(self.stats, indent=1))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("io", "out", "data", "multi", "compute", "run"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--llm", default="http://127.0.0.1:8080")
    p.add_argument("--minutes", type=float, default=30)
    Pilot(p.parse_args()).run()
