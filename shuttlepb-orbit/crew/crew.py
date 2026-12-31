#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Four-agent crew flying one ShuttlePB to orbit through the OrbitCrew plugin.

Three specialists work in parallel, then the commander-pilot decides. System 1 is Laya,
System 2 is Granite behind llama-server. All four use OSG: shared notes, lessons and
telemetry in OSG Multi, calculations through their own OSG Compute server.
"""
import argparse, json, subprocess, sys, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MISSION = """MISSION: fly ShuttlePB PB-01 from the pad at Cape Canaveral to an Earth orbit with
periapsis at least 200 km and engines off. Vehicle: empty 500 kg, full fuel 750 kg, main engine
30000 N (thrust along the nose), hover engine 15000 N (thrust along ship up), exhaust velocity
50000 m/s. It has wings, so air matters below 80 km. On the pad it sits level, nose east.
The plugin only holds the commander's command for hold_s seconds of flight, then asks again.
Command: pitch_deg (nose above horizon, -90..90), heading_deg (90 = east), main 0..1, hover 0..1,
hold_s 1..120, cut_ap_km (cut engines at this apoapsis while periapsis is still negative),
cut_pe_km (cut engines at this periapsis). Restarts (same knowledge, ship back on pad): tipped
over, ground hit over 10 m/s, landing again after 60 s, fuel empty out of orbit, above 1000 km.
Orbital speed at 200 km is about 7.79 km/s; Earth rotation gives about 0.41 km/s eastward."""

ROLES = {
    "navigator": "Track altitude, speeds, apoapsis and periapsis. Say what the trajectory needs next.",
    "engineer": "Check numbers with OSG Compute, watch fuel, attitude and air pressure, warn early.",
    "historian": "Compare with earlier notes and lessons. Say what worked, what failed, what to try.",
}

TOOL_HELP = """Optional tool call before your note (set tool to "none" to skip).
osg_interval: exact bounds of a polynomial, use it to predict. args example, altitude h0=100 m,
v=20 m/s, half-acceleration 3 m/s2 over 0..30 s:
{"coefficients":[["100","1"],["20","1"],["3","1"]],"domain":[["0","1"],["30","1"]]}
schema: args {"name":"<tool>"} returns that tool's input schema, then you may call it."""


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
        self.history = []
        self.command = {"pitch_deg": 90, "heading_deg": 90, "main": 0, "hover": 0, "hold_s": 10,
                        "cut_ap_km": 250, "cut_pe_km": 205}
        self.stats = {"decisions": 0, "model_calls": 0, "tool_calls": 0, "tool_errors": 0,
                      "restarts": 0, "best_alt_m": 0, "best_pe_km": -1e9, "orbit": False}

    def log(self, entry):
        with open(self.out / "crew.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def note(self, actor, kind, text, outcome=None):
        r = self.osg.ask({"op": "note", "run": self.a.run, "actor": actor, "kind": kind,
                          "text": text, "outcome": outcome})
        if not r["ok"]:
            self.log({"osg_error": r["error"]})

    def llm(self, system, user, schema, max_tokens):
        body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "temperature": 1.0, "top_p": 0.95, "max_tokens": max_tokens,
                "chat_template_kwargs": {"thinking": bool(self.a.thinking)},
                "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}}
        t = time.time()
        r = http_json(self.a.llm + "/v1/chat/completions", body, 1200)
        self.stats["model_calls"] += 1
        text = r["choices"][0]["message"].get("content") or ""
        self.log({"llm_seconds": round(time.time() - t, 1), "reply": text})
        try:
            return json.loads(text)
        except ValueError:
            return {}

    def reflex(self, obs):
        if not self.laya:
            return "unavailable"
        try:
            r = self.laya.predict({"telemetry": json.dumps(obs)}, {"situation": {
                "type": "choice", "instructions": "What does `telemetry` show?",
                "criteria": {"on_pad": "landed, not moving", "climbing": "airborne and going up",
                             "falling": "airborne and going down", "unstable": "large tilt or fast rotation"}}})
            return r["answers"]["situation"]["choice"]
        except Exception as e:
            self.log({"laya_error": repr(e)})
            return "unavailable"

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

    def context(self, obs, reflex):
        shared = self.osg.ask({"op": "notes", "limit": 10})["items"]
        lessons = self.osg.ask({"op": "notes", "kind": "lesson", "limit": 6})["items"]
        trend = [{k: o[k] for k in ("t", "alt_m", "vspeed", "hspeed", "pitch", "pe_km", "ap_km")}
                 for o in self.history[-4:]]
        return json.dumps({"now": obs, "system1": reflex, "trend": trend, "last_command": self.command,
                           "lessons": [n["text"] for n in lessons],
                           "shared_notes": [f'{n["actor"]}: {n["text"]}' for n in shared]})

    def specialist(self, name, context):
        compute = self.compute[name]
        system = f"{MISSION}\nYou are the {name}. {ROLES[name]}\nTools: {', '.join(compute.tools)}.\n{TOOL_HELP}"
        schema = {"type": "object", "properties": {
            "tool": {"type": "string", "enum": ["none", "schema", *compute.tools]},
            "args": {"type": "object"}, "note": {"type": "string", "maxLength": 500}},
            "required": ["tool", "args", "note"]}
        user, note = context, ""
        for _ in range(self.a.tool_rounds + 1):
            reply = self.llm(system, user, schema, self.a.max_tokens)
            note = reply.get("note", note)
            tool = reply.get("tool", "none")
            if tool == "none":
                break
            result = compute.call(tool, reply.get("args") or {})
            self.stats["tool_calls"] += 1
            if isinstance(result, dict) and (result.get("error") or result.get("ok") is False):
                self.stats["tool_errors"] += 1
            self.log({"agent": name, "tool": tool, "args": reply.get("args"), "result": result})
            user = f"{user}\nRESULT of {tool}: {json.dumps(result)[:1500]}"
        if note:
            self.note(name, "note", note)

    def commander(self, context):
        schema = {"type": "object", "properties": {
            "pitch_deg": {"type": "number", "minimum": -90, "maximum": 90},
            "heading_deg": {"type": "number", "minimum": 0, "maximum": 360},
            "main": {"type": "number", "minimum": 0, "maximum": 1},
            "hover": {"type": "number", "minimum": 0, "maximum": 1},
            "hold_s": {"type": "number", "minimum": 1, "maximum": 120},
            "cut_ap_km": {"type": "number", "minimum": 200, "maximum": 990},
            "cut_pe_km": {"type": "number", "minimum": 200, "maximum": 990},
            "note": {"type": "string", "maxLength": 500}},
            "required": ["pitch_deg", "heading_deg", "main", "hover", "hold_s", "cut_ap_km", "cut_pe_km", "note"]}
        fresh = self.osg.ask({"op": "notes", "limit": 3})["items"]
        reply = self.llm(f"{MISSION}\nYou are the commander and pilot. Decide the next command.",
                         context + "\nCREW NOW: " + json.dumps(fresh), schema, self.a.max_tokens)
        for k in self.command:
            if isinstance(reply.get(k), (int, float)):
                self.command[k] = reply[k]
        if reply.get("note"):
            self.note("commander", "note", reply["note"])

    def run(self):
        obs_path, seen, deadline = self.io / "obs.json", 0, time.time() + self.a.minutes * 60
        attempt = 1
        with ThreadPoolExecutor(len(ROLES)) as pool:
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
                if obs["attempt"] != attempt:
                    last = self.history[-1] if self.history else {}
                    self.stats["restarts"] += obs["attempt"] - attempt
                    self.note("commander", "lesson",
                              f'Attempt {attempt} ended: {obs["restart"]}. Last command {json.dumps(self.command)}. '
                              f'Last state alt {last.get("alt_m")} m, vspeed {last.get("vspeed")}, '
                              f'hspeed {last.get("hspeed")}, pitch {last.get("pitch")}, pe {last.get("pe_km")} km.',
                              obs["restart"])
                    attempt, self.history = obs["attempt"], []
                    self.command.update(pitch_deg=90, main=0, hover=0)
                if obs["pe_km"] >= 200 and obs["main"] == 0 and obs["hover"] == 0:
                    self.stats["orbit"] = True
                    self.note("commander", "lesson", f'ORBIT reached: pe {obs["pe_km"]} km, ap {obs["ap_km"]} km, '
                              f'command {json.dumps(self.command)}.', "orbit")
                    break
                context = self.context(obs, self.reflex(obs))
                try:
                    list(pool.map(lambda n: self.specialist(n, context), ROLES))
                    self.commander(context)
                except Exception as e:              # keep flying on the previous command
                    self.log({"decision_error": repr(e)})
                self.history.append(obs)
                c = self.command
                (self.io / "cmd.tmp").write_text(" ".join(str(x) for x in (
                    obs["seq"], c["pitch_deg"], c["heading_deg"], c["main"], c["hover"], c["hold_s"],
                    c["cut_ap_km"], c["cut_pe_km"])))
                for _ in range(50):        # the plugin may hold the old file for a moment
                    try:
                        (self.io / "cmd.tmp").replace(self.io / "cmd.txt")
                        break
                    except PermissionError:
                        time.sleep(0.02)
                self.stats["decisions"] += 1
                self.log({"obs": obs, "command": c})
                print(f'#{obs["seq"]} a{obs["attempt"]} alt {obs["alt_m"]:.0f} m pe {obs["pe_km"]:.0f} km '
                      f'-> pitch {c["pitch_deg"]} main {c["main"]} hover {c["hover"]} hold {c["hold_s"]}', flush=True)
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
    p.add_argument("--minutes", type=float, default=20)
    p.add_argument("--max-tokens", type=int, default=350)
    p.add_argument("--tool-rounds", type=int, default=1)
    p.add_argument("--thinking", type=int, default=0)
    Crew(p.parse_args()).run()
