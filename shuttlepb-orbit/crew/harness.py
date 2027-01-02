#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The small harness between the crew, the simulator, OSG Multi and OSG Compute. The rules of the task are not in
the code: they are stored in OSG Multi (seeded once from rules.json) and read back from there."""
import json, queue, subprocess, sys, threading, time, urllib.request
from pathlib import Path

HERE = Path(__file__).parent


def http_json(url, body, timeout):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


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


class Memory:
    """OSG Multi: the crew's one shared memory, across agents, flights, runs and setups."""
    def __init__(self, multi, data, record, run):
        lines = Lines(["node", str(HERE / "osg_bridge.mjs"), multi, str(Path(data) / "multi")])
        print("OSG notes carried in:", lines.read()["notes"], flush=True)
        self.store, self.run = Store(lines, record), run

    def ask(self, obj):
        return self.store.ask(obj)

    def note(self, actor, kind, text, outcome=None, task=None):
        r = self.ask({"op": "note", "run": self.run, "actor": actor, "kind": kind, "text": text,
                      "outcome": outcome, "task": task})
        if not r["ok"]:
            print(json.dumps({"osg_error": r["error"]}), flush=True)
        return r

    def notes(self, kind, limit):
        return self.ask({"op": "notes", "kind": kind, "limit": limit})["items"]

    def recall(self, kind, n):
        out = []
        for note in self.notes(kind, n):
            try:
                out.append(json.loads(note["text"]))
            except ValueError:
                out.append(note["text"])
        return out

    def rules(self):
        """The rules as OSG holds them. One record per rule, so that one can be replaced on its own."""
        held = {r["key"]: r for r in self.recall("rules", 10 ** 6)}
        seed = json.loads((HERE / "rules.json").read_text(encoding="utf-8"))
        for key, value in seed.items():
            if key != "version" and (key not in held or held[key]["v"] < seed["version"]):
                held[key] = {"key": key, "v": seed["version"], "value": value}
                self.note("harness", "rules", json.dumps(held[key], separators=(",", ":")))
        return {k: r["value"] for k, r in held.items()}

    def seed(self, guide):
        """What a crew needs to know and does not find here yet: the guide, vehicle facts and both manuals."""
        if [n["text"] for n in self.notes("guide", 1)] != [guide]:
            self.note("harness", "guide", guide)
        known = {n["text"] for n in self.notes("knowledge", 100)}
        for fact in json.loads((HERE.parent / "knowledge.json").read_text(encoding="utf-8")):
            if fact not in known:
                self.note("harness", "knowledge", fact)
        for kind, name in (("manual", "flight-manual.md"), ("handbook", "simulator-manual.md")):
            if self.notes(kind, 1):
                continue
            text = (HERE.parent / name).read_text(encoding="utf-8").split("\n## License")[0]
            for part in text.split("\n## ")[1:]:
                title, chunk = part.split("\n", 1)[0], ""
                for line in part.split("\n")[1:]:           # one record holds a few thousand characters
                    if len(chunk) + len(line) > 2600:
                        self.note("harness", kind, f"## {title}\n{chunk}")
                        chunk = ""
                    chunk += line + "\n"
                self.note("harness", kind, f"## {title}\n{chunk}".strip())


class Computers:
    """Several OSG Compute servers on one store, so that burns are rehearsed at once and share what they know."""
    def __init__(self, runtime, store, n, record):
        self.record, self.free = record, queue.Queue()
        self.all = [Compute(runtime, store) for _ in range(n)]
        for c in self.all:
            self.free.put(c)
        self.tools = self.all[0].tools

    def __call__(self, name, args):
        c = self.free.get()
        try:
            began = time.time()
            out = c.call(name, args)
        finally:
            self.free.put(c)
        if name != "schema":
            self.record("compute", name, "pilot", args, out, round(time.time() - began, 3))
        return out


class Simulator:
    """The files the plugin writes and reads."""
    def __init__(self, io):
        self.io, self.obs, self.seq, self.offset = Path(io), None, 0, 0

    def send(self, text, name="cmd.txt"):
        tmp = self.io / (name + ".tmp")
        tmp.write_text(text)
        end = time.time() + 30
        while True:                                 # the plugin may hold the old file for a moment
            try:
                return tmp.replace(self.io / name)
            except PermissionError:
                if time.time() > end:
                    raise
                time.sleep(0.001)

    def read(self):
        """The next observation."""
        heard = time.time()
        while True:
            try:
                obs = json.loads((self.io / "obs.json").read_text())
            except (OSError, ValueError):
                obs = None
            if obs and obs["seq"] != self.seq:
                self.obs, self.seq = obs, obs["seq"]
                return obs
            if time.time() - heard > 600:
                raise SystemExit("the simulator sent nothing readable for ten minutes")
            time.sleep(0.001)

    def store_path(self, memory):
        """The flown path goes into OSG Multi."""
        path = self.io / "samples.jsonl"
        if not path.exists():
            return
        with open(path, "rb") as f:
            f.seek(self.offset)
            chunk = f.read()
        chunk = chunk[:chunk.rfind(b"\n") + 1]
        self.offset += len(chunk)
        flights = {}
        for line in chunk.decode().splitlines():
            s = json.loads(line)
            flights.setdefault(s["attempt"], []).append(s)
        for attempt, samples in flights.items():
            for i in range(0, len(samples), 1000):
                memory.ask({"op": "telemetry", "run": memory.run, "attempt": attempt, "samples": samples[i:i + 1000]})
