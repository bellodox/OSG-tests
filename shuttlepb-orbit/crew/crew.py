#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Four-agent crew flying one ShuttlePB to orbit through the OrbitCrew plugin.

System 0 is the plugin: it flies one policy at a time. System 1 is Laya: it selects what to
look up in OSG, picks among the applicable policies and escalates what is new. System 2 is
Granite behind llama-server: on escalation three specialists work in parallel and the
commander-pilot creates a new policy, which is stored in OSG as a capability record.
All four use OSG Multi (telemetry, notes, policies, evidence) and their own OSG Compute server.
"""
import argparse, json, subprocess, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MISSION = """MISSION: fly ShuttlePB PB-01 from the pad at Cape Canaveral to an Earth orbit with
periapsis at least 200 km and engines off. Vehicle: empty 500 kg, full fuel 750 kg, main engine
30000 N, hover engine 15000 N, exhaust velocity 50000 m/s, wings (air matters below 80 km).
You do not steer step by step. A POLICY is executed by System 0 until it ends:
name, why, pitch0 and pitch1 (deg above horizon), ramp_s (time from pitch0 to pitch1),
heading (90 = east), main 0..1, hover 0..1, max_s (heartbeat), until_alt_m, until_ap_km,
until_pe_km, max_dynp_pa (all four off when 0), min_vspeed (m/s, ends the policy when climb
falls below it, -100000 = off), pre_landed (1 only on pad, 0 only airborne), pre_alt_min,
pre_alt_max (where the policy may start).
The flight restarts, ship back on the pad with all knowledge kept, when it tips over, hits the
ground over 10 m/s, lands again after 60 s, empties its tanks out of orbit, or passes 1000 km."""

ROLES = {
    "navigator": "Track altitude, speeds, apoapsis and periapsis. Say what the next policy must do.",
    "engineer": "Check numbers with OSG Compute, watch fuel, attitude and air pressure, set limits.",
    "historian": "Compare with earlier policies and their outcomes. Say what worked and what failed.",
}

TOOL_HELP = """You may call one OSG Compute tool: reply with JSON {"tool":..., "args":...}.
osg_interval gives exact bounds of a polynomial, use it to predict. Example, altitude h0=100 m,
v=20 m/s, half-acceleration 3 m/s2 over 0..30 s:
{"tool":"osg_interval","args":{"coefficients":[["100","1"],["20","1"],["3","1"]],"domain":[["0","1"],["30","1"]]}}
{"tool":"schema","args":{"name":"<tool>"}} returns a tool's input schema.
End your reply with JSON: a tool call, or {"note":"your advice, under 80 words"}."""

# Primitives only, not a solution: System 2 has to create the ascent.
SEEDS = [
    {"name": "lift_off", "why": "hover straight up from the pad", "pitch0": 0, "pitch1": 0, "ramp_s": 1,
     "heading": 90, "main": 0, "hover": 1, "max_s": 30, "until_alt_m": 200, "pre_landed": 1},
    {"name": "coast", "why": "engines off, hold 45 degrees", "pitch0": 45, "pitch1": 45, "ramp_s": 1,
     "heading": 90, "main": 0, "hover": 0, "max_s": 20, "min_vspeed": -50, "pre_landed": 0},
]

# name: (low, high, default)
NUMBERS = {"pitch0": (-90, 90, 0), "pitch1": (-90, 90, 0), "ramp_s": (1, 600, 1), "heading": (0, 360, 90),
           "main": (0, 1, 0), "hover": (0, 1, 0), "max_s": (1, 600, 20), "until_alt_m": (0, 1e6, 0),
           "until_ap_km": (0, 990, 0), "until_pe_km": (0, 990, 0), "max_dynp_pa": (0, 1e7, 0),
           "min_vspeed": (-1e5, 1e4, -1e5), "pre_alt_min": (-1e3, 1e6, -1e3), "pre_alt_max": (-1e3, 2e6, 2e6)}
POLICY_SCHEMA = {"type": "object", "required": ["name", "why", *NUMBERS, "pre_landed"], "properties": {
    "name": {"type": "string", "maxLength": 40}, "why": {"type": "string", "maxLength": 300},
    "pre_landed": {"type": "integer", "enum": [0, 1]}, **{k: {"type": "number"} for k in NUMBERS}}}
LIMIT_EVENTS = ("dynp_limit", "vspeed_limit")


def clean_policy(raw):
    p = {"name": str(raw.get("name") or "policy")[:40], "why": str(raw.get("why") or "")[:300]}
    for k, (lo, hi, default) in NUMBERS.items():
        v = raw.get(k)
        p[k] = min(max(v, lo), hi) if isinstance(v, (int, float)) and v == v else default
    if raw.get("pre_landed") in (0, 1):
        p["pre_landed"] = raw["pre_landed"]
    return p


def applicable(p, obs):
    """Host-side precondition filter: exact rules, no model."""
    if p.get("pre_landed") is not None and p["pre_landed"] != obs["landed"]:
        return False
    if not p["pre_alt_min"] <= obs["alt_m"] <= p["pre_alt_max"]:
        return False
    return not ((p["until_alt_m"] and obs["alt_m"] >= p["until_alt_m"]) or
                (p["until_ap_km"] and obs["ap_km"] >= p["until_ap_km"]) or
                (p["until_pe_km"] and obs["pe_km"] >= p["until_pe_km"]))


def command_line(seq, p):
    return " ".join(str(x) for x in (seq, p["pitch0"], p["pitch1"], p["ramp_s"], p["heading"], p["main"],
                                     p["hover"], p["max_s"], p["until_alt_m"], p["until_ap_km"],
                                     p["until_pe_km"], p["max_dynp_pa"], p["min_vspeed"]))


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
    return {k: o.get(k) for k in ("t", "alt_m", "vspeed", "hspeed", "pitch", "fuel_kg", "pe_km", "ap_km",
                                  "dynp_pa", "landed", "event", "restart")}


def http_json(url, body, timeout):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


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
        self.osg = Lines(["node", str(here / "osg_bridge.mjs"), a.multi, str(Path(a.data) / "multi")])
        ready = self.osg.read()
        print("OSG notes carried in:", ready["notes"], flush=True)
        (Path(a.data) / "compute").mkdir(parents=True, exist_ok=True)
        self.compute = {n: Compute(Path(a.compute), Path(a.data) / "compute" / f"{n}.sqlite")
                        for n in [*ROLES, "commander"]}
        self.laya = None
        try:
            import laya
            self.laya = laya.load("convaiinnovations/laya-multilingual")
        except Exception as e:                      # recorded, never silent
            self.log({"laya_error": repr(e)})
        self.sample_offset = 0
        self.receipts = []
        self.running = None            # (policy record, observation at its start)
        self.repeats = 0
        self.stats = {"decisions": 0, "system1_calls": 0, "system1_choices": 0, "escalations": 0,
                      "model_calls": 0, "tool_calls": 0, "tool_errors": 0, "policies_created": 0,
                      "restarts": 0, "best_alt_m": 0, "best_pe_km": -1e9, "orbit": False}
        if not self.osg.ask({"op": "notes", "kind": "knowledge", "limit": 1})["items"]:
            for fact in json.loads((here.parent / "knowledge.json").read_text(encoding="utf-8")):
                self.note("harness", "knowledge", fact)
        if not self.notes("manual", 1):
            text = (here.parent / "flight-manual.md").read_text(encoding="utf-8").split("\n## License")[0]
            for section in text.split("\n## ")[1:]:
                title, chunk = section.split("\n", 1)[0], ""
                for line in section.split("\n")[1:]:          # one OSG record holds about 3000 characters
                    if len(chunk) + len(line) > 2600:
                        self.note("harness", "manual", f"## {title}\n{chunk}")
                        chunk = ""
                    chunk += line + "\n"
                self.note("harness", "manual", f"## {title}\n{chunk}".strip())
        have = self.policies()
        for seed in SEEDS:
            if seed["name"] not in have:
                self.publish(clean_policy(seed), "harness")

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
        """The flight manual as stored in OSG. Every System 2 agent reads it."""
        return "\n".join(n["text"] for n in self.notes("manual", 20))

    # ---- capability records -------------------------------------------------
    def publish(self, policy, author, receipts=(), parent=None):
        record = {**policy, "status": "proposed", "compute_receipts": list(receipts), "parent_event": parent}
        r = self.note(author, "policy", json.dumps(record, separators=(",", ":")))
        if r.get("ok"):
            record.update(elementId=r["elementId"], version=r["version"])
        return record

    def policies(self):
        out = {}
        for n in self.notes("policy", 1000):
            p = json.loads(n["text"])
            p.update(elementId=n["elementId"], version=n["version"], evidence=[])
            out[p["name"]] = p
        for n in self.notes("evidence", 1000):
            e = json.loads(n["text"])
            if e["policy"] in out:
                out[e["policy"]]["evidence"].append(e)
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
                    "from": brief(start), "to": brief(end)}
        requires = [{"elementId": policy["elementId"], "version": policy["version"]}] if "elementId" in policy else []
        self.note("harness", "evidence", json.dumps(evidence, separators=(",", ":")), requires=requires)
        if restarted:
            self.note("harness", "lesson", f'Policy {policy["name"]} ({policy["why"]}) ended in {evidence["ended_by"]} '
                      f'from {json.dumps(evidence["from"])} at {json.dumps(evidence["to"])}', obs["restart"])

    @staticmethod
    def summary(p):
        flown = p.get("evidence", [])
        if not flown:
            return f'{p["why"]}; never flown'
        e = flown[-1]
        return (f'{p["why"]}; flown {len(flown)}x, last {e["ended_by"]}, '
                f'alt {e["from"]["alt_m"]:.0f}->{e["to"]["alt_m"]:.0f} m, ap {e["from"]["ap_km"]}->{e["to"]["ap_km"]} km')

    # ---- System 1 -------------------------------------------------------------
    def system1(self, state, instructions, criteria):
        """Laya picks one of the allowed options. None when it cannot answer."""
        if not self.laya:
            return None
        try:
            r = self.laya.predict(state, {"q": {"type": "choice", "instructions": instructions, "criteria": criteria}})
            self.stats["system1_calls"] += 1
            return r["answers"]["q"]["choice"]
        except Exception as e:
            self.log({"laya_error": repr(e)})
            return None

    def observe(self, agent, obs, attempt):
        """Active perception: System 1 selects what this agent looks up in OSG."""
        options = {"trend": "recent flight samples of this attempt",
                   "events": "moments where policies ended or the flight restarted",
                   "policies": "policies flown so far and how they ended",
                   "lessons": "lessons from failed flights",
                   "knowledge": "vehicle facts and measurements",
                   "manual": "the simulator's flight manual: how to launch into orbit and change it"}
        what = self.system1({"role": ROLES.get(agent, "commander pilot"), "telemetry": json.dumps(brief(obs))},
                            "Which record does `role` most need to judge `telemetry`?", options) or "policies"
        if what == "trend":
            r = self.osg.ask({"op": "recent", "run": self.a.run, "attempt": attempt, "n": 60})
            data = [brief(s) for s in r.get("samples", [])[::-1][::10][::-1]]
        elif what == "events":
            data = [brief(s) for s in self.osg.ask({"op": "events", "n": 8}).get("events", [])]
        elif what == "manual":
            data = [n["text"][:1200] for n in self.notes("manual", 20) if n["text"].startswith("## Launching")]
        elif what == "policies":
            data = {n: self.summary(p) for n, p in list(self.policies().items())[-8:]}
        else:
            data = [n["text"][:400] for n in self.notes("lesson" if what == "lessons" else "knowledge", 6)]
        self.log({"agent": agent, "system1_observes": what})
        return what, data

    # ---- System 2 -------------------------------------------------------------
    def llm(self, system, user, max_tokens, think, schema=None):
        body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "temperature": 1.0, "top_p": 0.95, "max_tokens": max_tokens,
                "chat_template_kwargs": {"thinking": think}}
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}
        t = time.time()
        r = http_json(self.a.llm + "/v1/chat/completions", body, 1800)
        self.stats["model_calls"] += 1
        message = r["choices"][0]["message"]
        text = message.get("content") or message.get("reasoning_content") or ""
        self.log({"llm_seconds": round(time.time() - t, 1), "thinking": think, "reply": text[-2000:]})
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
            by_attempt.setdefault(s["attempt"], []).append(s)
            self.stats["best_alt_m"] = max(self.stats["best_alt_m"], s["alt_m"])
            if not s["landed"]:
                self.stats["best_pe_km"] = max(self.stats["best_pe_km"], s["pe_km"])
        for attempt, samples in by_attempt.items():
            for i in range(0, len(samples), 1000):
                r = self.osg.ask({"op": "telemetry", "run": self.a.run, "attempt": attempt,
                                  "samples": samples[i:i + 1000]})
                if not r["ok"]:
                    self.log({"osg_error": r["error"]})

    def specialist(self, name, problem, obs, attempt):
        compute = self.compute[name]
        what, data = self.observe(name, obs, attempt)
        system = f"{MISSION}\nFLIGHT MANUAL:\n{self.manual()}\nYou are the {name}. {ROLES[name]}\nOSG Compute tools: {', '.join(compute.tools)}.\n{TOOL_HELP}"
        user = json.dumps({"now": brief(obs), "problem": problem, what: data})
        reply = None
        for round_ in range(self.a.tool_rounds + 1):
            text = self.llm(system, user, self.a.max_tokens, bool(self.a.thinking))
            reply = last_json(text, ("tool", "note"))
            if not reply or not reply.get("tool") or reply["tool"] == "none" or round_ == self.a.tool_rounds:
                break
            result = compute.call(reply["tool"], reply.get("args") or {})
            self.stats["tool_calls"] += 1
            if isinstance(result, dict) and (result.get("error") or result.get("ok") is False):
                self.stats["tool_errors"] += 1
            elif isinstance(result, dict) and isinstance(result.get("receipt"), dict):
                self.receipts.append(result["receipt"].get("id"))
            self.log({"agent": name, "tool": reply["tool"], "args": reply.get("args"), "result": result})
            user = f"{user}\nRESULT of {reply['tool']}: {json.dumps(result)[:1500]}"
        note = (reply or {}).get("note") or (text.strip()[-500:])
        if note:
            self.note(name, "note", note)
        return note

    def system2(self, problem, obs, attempt):
        """The crew deliberates and creates a new policy for a situation System 1 cannot handle."""
        self.stats["escalations"] += 1
        self.receipts = []
        with ThreadPoolExecutor(len(ROLES)) as pool:
            advice = dict(zip(ROLES, pool.map(lambda n: self.specialist(n, problem, obs, attempt), ROLES)))
        what, data = self.observe("commander", obs, attempt)
        existing = {n: self.summary(p) for n, p in list(self.policies().items())[-8:]}
        system = (f"{MISSION}\nFLIGHT MANUAL:\n{self.manual()}\nYou are the commander and pilot. Create ONE new policy that can start now. "
                  "End your reply with the policy as one JSON object with all the fields.")
        user = json.dumps({"now": brief(obs), "problem": problem, "advice": advice, "tried": existing, what: data})
        text = self.llm(system, user, self.a.max_tokens * 2, bool(self.a.thinking))
        raw = last_json(text, ("pitch0",))
        if not raw:                               # format the decision it already made
            text = self.llm(system, user + "\nYour reasoning: " + text[-2500:], 500, False, POLICY_SCHEMA)
            raw = last_json(text, ("pitch0",))
        if not raw:
            return None
        policy = clean_policy(raw)
        policy["name"] = f'{policy["name"]}_{self.stats["policies_created"]}_{self.a.run[-4:]}'[-40:]
        policy["pre_landed"] = obs["landed"]       # it was designed for where the ship is now
        self.stats["policies_created"] += 1
        return self.publish(policy, "commander", self.receipts, problem)

    # ---- one decision ----------------------------------------------------------
    def decide(self, obs, attempt, restarted):
        known = self.policies()
        # exact rules: preconditions hold, and its last flight did not end in a restart
        choices = {n: p for n, p in known.items() if applicable(p, obs) and not
                   (p["evidence"] and p["evidence"][-1]["ended_by"].startswith("restart"))}
        if obs["pe_km"] >= 200:                    # exact rule, no model
            return clean_policy({"name": "cutoff", "why": "in orbit, engines off", "max_s": 30}), "rule"
        problem = None
        previous = self.running[0]["name"] if self.running else None
        if not self.laya:
            problem = "System 1 is unavailable"
        elif obs["event"] in LIMIT_EVENTS:
            problem = f'policy {previous} hit a limit: {obs["event"]}'
        elif not choices:
            problem = "no known policy is applicable here"
        elif self.repeats >= 2:
            problem = f"policy {previous} repeats without progress"
        if not problem:
            _, data = self.observe("commander", obs, attempt)
            criteria = {n: self.summary(p)[:200] for n, p in list(choices.items())[-6:]}
            criteria["escalate"] = "the situation is new or none of these policies gets closer to orbit"
            pick = self.system1({"telemetry": json.dumps(brief(obs)), "record": json.dumps(data)[:1500]},
                                "Which option should fly next given `telemetry` and `record`?", criteria)
            if pick in choices:
                self.stats["system1_choices"] += 1
                return choices[pick], "system1"
            problem = f'System 1 escalated after {obs["event"]}'
        policy = None
        try:
            policy = self.system2(problem, obs, attempt)
        except Exception as e:
            self.log({"system2_error": repr(e)})
        if policy:
            return policy, "system2"
        fallback = choices.get(previous) or next(iter(choices.values()), None)
        return fallback or clean_policy({"name": "hold", "why": "no decision available", "max_s": 10}), "fallback"

    def answer(self, seq, policy):
        (self.io / "cmd.tmp").write_text(command_line(seq, policy))
        for _ in range(50):                        # the plugin may hold the old file for a moment
            try:
                (self.io / "cmd.tmp").replace(self.io / "cmd.txt")
                return
            except PermissionError:
                time.sleep(0.02)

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
            self.ingest()
            restarted = obs["attempt"] != attempt
            self.record_evidence(obs, restarted)
            if restarted:
                self.stats["restarts"] += obs["attempt"] - attempt
                attempt, self.repeats = obs["attempt"], 0
            if obs["pe_km"] >= 200 and obs["main"] == 0 and obs["hover"] == 0:
                self.stats["orbit"] = True
                self.note("harness", "lesson", f'ORBIT reached: pe {obs["pe_km"]} km, ap {obs["ap_km"]} km, '
                          f'attempt {attempt}.', "orbit")
                break
            previous = self.running
            policy, source = self.decide(obs, attempt, restarted)
            same = previous and previous[0]["name"] == policy["name"] and obs["ap_km"] <= previous[1]["ap_km"] + 0.1
            self.repeats = self.repeats + 1 if same and not restarted else 0
            self.answer(obs["seq"], policy)
            self.running = (policy, obs)
            self.stats["decisions"] += 1
            self.log({"obs": obs, "policy": policy["name"], "source": source})
            print(f'#{obs["seq"]} a{attempt} {obs["event"]} alt {obs["alt_m"]:.0f} m ap {obs["ap_km"]:.1f} km '
                  f'-> {policy["name"]} ({source})', flush=True)
        self.ingest()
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
    p.add_argument("--max-tokens", type=int, default=700)
    p.add_argument("--tool-rounds", type=int, default=1)
    p.add_argument("--thinking", type=int, default=1)
    Crew(p.parse_args()).run()
