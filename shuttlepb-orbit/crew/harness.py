#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The small harness between the crew, the simulator, OSG Multi and OSG Compute. The rules of the task are not in
the code: they are stored in OSG Multi (seeded once from rules.json) and read back from there."""
import json, os, queue, subprocess, sys, threading, time, urllib.request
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
        self.inbox, self.inbox_lock = {}, threading.Lock()

    @classmethod
    def over(cls, store, run):
        """The same memory over a bridge that is already open."""
        memory = cls.__new__(cls)
        memory.store, memory.run, memory.inbox, memory.inbox_lock = store, run, {}, threading.Lock()
        return memory

    def ask(self, obj):
        return self.store.ask(obj)

    def note(self, actor, kind, text, outcome=None, task=None, about=None):
        r = self.ask({"op": "note", "run": self.run, "actor": actor, "kind": kind, "text": text,
                      "outcome": outcome, "task": task, "about": about})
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

    # ---- the crew's radio, over Multi's agent messaging ----
    def say(self, sender, verb, fields, answers=()):
        """A message in the sender's name; answers: the messages it replies to. Returns it, to be answered."""
        r = self.ask({"op": "say", "run": self.run, "from": sender, "verb": verb, "fields": [str(f) for f in fields],
                      "answers": list(answers)})
        if not r["ok"]:
            raise RuntimeError(f"OSG radio: {r['error']}")
        return {"elementId": r["elementId"], "version": r["version"]}

    def hear(self, reader, *verbs):
        """The messages of these kinds that reached this system and it has not taken yet, oldest first."""
        with self.inbox_lock:
            r = self.ask({"op": "hear", "run": self.run, "as": reader})
            if not r["ok"]:
                raise RuntimeError(f"OSG radio: {r['error']}")
            pool = self.inbox.get(reader, []) + r["items"]
            self.inbox[reader] = [m for m in pool if m["verb"] not in verbs][-100:]
            return [m for m in pool if m["verb"] in verbs]

    def graph(self, nodes):
        r = self.ask({"op": "graph", "nodes": nodes})
        if not r["ok"]:
            raise RuntimeError(f"OSG graph: {r['error']}")
        return r

    def graphrag(self, question, tokens=900):
        """Multi's GraphRAG over instructions, documents and lessons: by words, by meaning and along the links."""
        return self.ask({"op": "graphrag", "query": question, "tokens": tokens}).get("items", [])

    def rules(self):
        """The rules as OSG's graph holds them: one record per rule; a newer version in rules.json replaces it."""
        held = self.ask({"op": "rules"})["rules"]
        seed = json.loads((HERE / "rules.json").read_text(encoding="utf-8"))
        v = seed.pop("version")
        new = [{"id": f"agent:rule:{k}", "key": k, "v": v, "value": json.dumps(x)} for k, x in seed.items() if k not in held or held[k]["v"] < v]
        if new:
            self.graph(new)
        return {k: r["value"] for k, r in self.ask({"op": "rules"})["rules"].items()}

    def seed(self, R, controls, goal=None):
        """Instructions, controls, vehicle facts and every document, as linked records of the graph."""
        nodes = [{"id": f"agent:control:{k}", "task": f"control {k}", "decision": x, "outcome": "",
                  "tags": [k, "control"]} for k, x in controls.items()]
        goals = json.loads((HERE / "goals.json").read_text(encoding="utf-8"))
        goal = goal or os.environ.get("ORBIT_GOAL") or "moon-orbit"
        others = {mark: name for name, g in goals.items() if name != goal for mark in g.get("stated_in", [])}
        words = {k: k for k in ("prograde", "retrograde", "antinormal", "killrot", "hover", "holdalt") if k in controls}
        words |= {"main engine": "main", "time acceleration": "warp"}

        def add(ident, title, text, tag):
            for mark, name in others.items():       # another goal's statement: the record says whose it is instead
                if mark in title or mark in text:
                    title = title.replace(mark, f"the {name} test")
                    text = f"Belongs to the {name} test, which has a different goal from this flight."
            about = {f"agent:control:{c}" for w, c in words.items() if w in (title + " " + text).lower()}
            nodes.append({"id": f"agent:doc:{ident}", "task": title, "decision": text, "outcome": "", "tags": [tag],
                          "about": sorted(about)})
        add("goal", "goal of this flight", f"The goal of this flight: {goals[goal]['text']}.", "goal")
        add("guide", "instructions: guide", R["guide"], "instructions")
        for name, value in R.items():
            if name != "guide":
                add(f"rule-{name}", f"rule: {name}", json.dumps(value)[:900], "rules")
        for n, fact in enumerate(json.loads((HERE.parent / "knowledge.json").read_text(encoding="utf-8"))):
            add(f"knowledge-{n}", "vehicle knowledge", fact, "knowledge")
        for path in sorted(HERE.parent.rglob("*.md")):
            rel = path.relative_to(HERE.parent).as_posix()
            if rel.startswith("results/") or "node_modules" in rel or "licenses" in rel:
                continue
            n, title, chunk = 0, rel, ""
            for line in path.read_text(encoding="utf-8").split("\n## License")[0].split("\n"):
                heading = line.startswith("#")
                for piece in [line[i:i + 900] for i in range(0, len(line), 900)] or [""]:
                    if chunk.strip() and (heading or len(chunk) + len(piece) > 900):   # what the embedder reads in full
                        add(f"{rel}-{n}", title, chunk.strip(), rel)
                        n, chunk = n + 1, ""
                    if heading:
                        title = f"{rel}: {line.lstrip('# ')}"
                    chunk += piece + "\n"
            if chunk.strip():
                add(f"{rel}-{n}", title, chunk.strip(), rel)
        print("OSG graph:", self.graph(nodes), flush=True)


class Computers:
    """Several OSG Compute servers on one store, so that burns are rehearsed at once and share what they know."""
    def __init__(self, runtime, store, n, record, first=None):
        """first: a server already running, used as one of the n."""
        self.record, self.free = record, queue.Queue()
        self.all = [first] if first else []
        self.all += [Compute(runtime, store) for _ in range(n - len(self.all))]
        for c in self.all:
            self.free.put(c)
        self.tools = self.all[0].tools
        self.solo = threading.Lock()

    def alone(self, name, args):
        """One call with every other server idle, so that it has the machine's time to itself."""
        with self.solo:
            held = [self.free.get() for _ in self.all]
            try:
                began = time.time()
                out = held[0].call(name, args)
            finally:
                for c in held:
                    self.free.put(c)
        self.record("compute", name, "pilot alone", args, out, round(time.time() - began, 3))
        return out

    def call(self, name, args):
        """One call on a free server; the caller records it."""
        c = self.free.get()
        try:
            return c.call(name, args)
        finally:
            self.free.put(c)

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

    def instruments(self):
        """obs.json as it stands. The simulator is a Windows program: names in it, such as Peenemünde, are cp1252."""
        return json.loads((self.io / "obs.json").read_text(encoding="cp1252", errors="replace"))

    def catch_up(self):
        """Take an observation the plugin published unasked (its wait for a held command ran out)."""
        try:
            obs = self.instruments()
        except (OSError, ValueError):
            return
        if obs["seq"] != self.seq:
            self.obs, self.seq = obs, obs["seq"]

    def read(self):
        """The next observation."""
        heard = time.time()
        while True:
            try:
                obs = self.instruments()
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
