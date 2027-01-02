#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew's two minds. System 1 (Laya) picks among options in a fraction of a second and is trained, while the
run goes on, on what its picks led to. System 2 (Granite) is called only when System 1 cannot go on: it has every
OSG Compute tool, the OSG memory and the ship's own controls, and calls them itself."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness import http_json
import moon


def example(state, criteria, probabilities):
    """One training row of Laya: a question as asked and what the answer should have been."""
    return {"state": state, "questions": {"a": {"type": "choice", "instructions": state, "criteria": criteria}},
            "gold": {"a": {"probabilities": probabilities}}}


class System1:
    """Laya. Its decision layers learn from every pick's outcome and are swapped in during the run."""
    def __init__(self, data, memory, out, record, log, train_after):
        import laya
        import learn_laya
        self.laya, self.record, self.log, self.out, self.train_after = laya, record, log, Path(out), train_after
        self.memory, self.heads = memory, Path(data) / "laya_heads.safetensors"
        self.model = None
        if self.heads.exists():                          # what earlier runs taught it
            try:
                self.model = laya.load(str(learn_laya.merge(self.heads, self.out / "laya_carried")))
            except Exception as e:
                log({"laya_error": repr(e)})
        self.model = self.model or laya.load("convaiinnovations/laya-multilingual")
        self.rows, self.unsaved = {}, {}
        for batch in memory.recall("examples", 10 ** 6):  # what earlier flights taught, kept in OSG Multi
            if isinstance(batch, list):
                self.rows.update((e[0], example(*e)) for e in batch)
        self.new, self.training, self.trainings = 0, None, 0

    def pick(self, question, options, k=1):
        """The k options Laya rates highest, best first, and the question as asked."""
        q = {"a": {"type": "choice", "instructions": question, "criteria": options}}
        began = time.time()
        p = self.model.predict(question, q)["answers"]["a"]["probabilities"]
        chosen = sorted(options, key=lambda o: -p.get(o, 0))[:k]
        self.last = p
        self.record("system1", "laya", "pilot", q, {"probabilities": p, "picked": chosen},
                    round(time.time() - began, 3))
        return chosen, q

    def learned(self, q, good):
        """good: {option picked: whether it led to something better}."""
        options = list(q["a"]["criteria"])
        won = [o for o, better in good.items() if better]
        if not won:                  # nothing worked: no option is marked good for that (the failure stays in OSG)
            return
        share = won
        rest = [o for o in options if o not in share]
        p = {o: 0.9 / len(share) if rest else 1 / len(share) for o in share}
        p.update({o: 0.1 / len(rest) for o in rest})
        state = q["a"]["instructions"]
        self.rows[state] = self.unsaved[state] = example(state, q["a"]["criteria"], p)
        self.new += 1

    def save(self):
        """The new examples go into OSG Multi, in records that fit the size of its notes."""
        rows, self.unsaved = list(self.unsaved.values()), {}
        batch = []
        for r in rows:
            e = [r["state"], r["questions"]["a"]["criteria"], r["gold"]["a"]["probabilities"]]
            if batch and len(json.dumps(batch + [e], separators=(",", ":"))) > 5900:
                self.memory.note("laya", "examples", json.dumps(batch, separators=(",", ":")))
                batch = []
            batch.append(e)
        if batch:
            self.memory.note("laya", "examples", json.dumps(batch, separators=(",", ":")))

    def train(self, wait=False, now=False):
        """Train beside the flying; take the new layers over when ready. now: do not wait for a full batch."""
        if wait or now:                          # a flight's end: what it taught is in OSG even if no training follows
            self.save()
        if self.training:
            process, out, began = self.training
            if wait:
                try:
                    process.wait(300)
                except subprocess.TimeoutExpired:
                    process.kill()
            if process.poll() is None:
                return
            self.training = None
            self.record("system1", "training_done", "harness", str(out), {"code": process.returncode},
                        round(time.time() - began))
            if process.returncode == 0:
                self.model = self.laya.load(str(out))
                self.trainings += 1
                for old in self.out.glob("laya*"):            # about 640 MB each: only the one in use stays
                    if old.is_dir() and old != out:
                        shutil.rmtree(old, ignore_errors=True)
            else:
                shutil.rmtree(out, ignore_errors=True)
        if not self.new or not (wait or now) and self.new < self.train_after or len(self.rows) < 20:
            return
        self.new = 0
        self.save()
        batch = self.out / "train.jsonl"
        rows = list(self.rows.values())                  # choices in flight are few: never crowd them out
        choices = [r for r in rows if r["state"].endswith("What now?")][-60:]
        others = [r for r in rows if not r["state"].endswith("What now?")][-(120 - len(choices)):]
        batch.write_text("".join(json.dumps(r) + "\n" for r in choices + others))
        out = self.out / f"laya{self.trainings + 1}"
        log = open(self.out / "training.log", "a")
        process = subprocess.Popen([sys.executable, str(Path(__file__).parent / "learn_laya.py"), str(batch),
                                    str(out), str(self.heads)], stdout=log, stderr=log,
                                   env={**os.environ, "OMP_NUM_THREADS": "1"})
        self.training = (process, out, time.time())
        self.record("system1", "training_started", "harness", {"examples": len(self.rows)}, str(out))
        if wait:                                         # the run is ending: finish this one too
            self.train(wait=True)


def _tool(name, description, properties, required=()):
    return {"type": "function", "function": {"name": name, "description": description, "parameters":
            {"type": "object", "properties": properties, "required": list(required)}}}


TEXT, NUMBER = {"type": "string"}, {"type": "number"}
def tools():
    return [
    _tool("memory_graph", "Ask OSG Multi's GraphRAG: instructions, flight and simulator manuals, rules and the lessons "
          "of earlier flights, found by words, meaning and links.", {"question": TEXT}, ("question",)),
    _tool("osg_multi", "Any other OSG Multi operation: context {query, tokens}; recent {run, attempt, n} and range "
          "{run, attempt, from, n} flight samples; events {n}; streams {} lists the stored flights; similar "
          "{state, n, least} past situations; replay {n} the crew's radio messages, earlier runs too.", {"op": TEXT, "args": {"type": "object"}}, ("op",)),
    _tool("remember", "Write a finding of yours into OSG Multi, for later flights and other setups: what you found, when "
          "it holds and how you know. It is stored as your hypothesis; memory_graph finds it. If it is about a burn, give "
          "burn (its kind), direction, x, dv and works (does that burn reach its aim): System 1 rehearses it and the "
          "verdict is stored with the finding.",
          {"topic": TEXT, "finding": TEXT, "burn": TEXT, "direction": TEXT, "x": NUMBER, "dv": NUMBER,
           "works": {"type": "boolean"}}, ("topic", "finding")),
    _tool("osg_schema", "Arguments of one OSG Compute tool.", {"tool": TEXT}, ("tool",)),
    _tool("osg_call", "Run one OSG Compute tool.", {"tool": TEXT, "args": {"type": "object"}}, ("tool", "args")),
    _tool("forecast", "Rehearse one burn with OSG Compute from the present state.",
          {"direction": TEXT, "wait_s": NUMBER, "dv": NUMBER}, ("direction", "wait_s", "dv")),
    _tool("fly", "Use the ship's controls now, as a player: autopilot mode (0 off, 1 kill rotation, 3 prograde, "
          "4 retrograde, 5 normal, 6 antinormal, 8 against the motion relative to the Moon), main and hover throttle "
          "0..1, RCS forward/up/right -1..1, for some seconds. Returns what the instruments then show.",
          {k: NUMBER for k in ("mode", "main", "hover", "rcs_forward", "rcs_up", "rcs_right", "seconds")}, ("seconds",)),
    _tool("decide", "Your answer: the burn to rehearse next. x means what the question says.",
          {"direction": TEXT, "x": NUMBER, "dv": NUMBER}, ("direction", "x", "dv")),
]


class System2:
    """Granite, with tools."""
    def __init__(self, llm, memory, compute, record, log, rules, fly, say):
        self.llm, self.memory, self.compute, self.record, self.log = llm, memory, compute, record, log
        self.fly, self.say, self.obs, self.calls = fly, say, None, 0
        self.check = None                   # System 1's check of a claimed burn
        self.tools, self.quit = tools(), threading.Event()
        self.system = rules["commander"] + "\nOSG Compute tools (osg_schema gives a tool's arguments, osg_call runs it):\n" + \
            "\n".join(f"{n}: {t.get('description', '')[:120]}" for n, t in compute.tools.items())

    # ---- System 2 ----
    def tool(self, name, args):
        if name == "memory_graph":
            return self.memory.graphrag(args["question"], 700)
        if name == "osg_multi":
            if args["op"] not in ("context", "recent", "range", "events", "streams", "similar", "replay"):
                return {"error": "unknown operation"}
            return self.memory.ask({**(args.get("args") or {}), "op": args["op"]})
        if name == "remember":
            topic, finding = str(args["topic"]).strip()[:200], str(args["finding"]).strip()[:1500]
            if not topic or not finding:
                return {"error": "topic and finding are needed"}
            checked = "not checked: no burn given to rehearse"
            if args.get("burn"):
                try:
                    claim = (str(args["burn"]), str(args["direction"]), float(args["x"]), float(args["dv"]),
                             str(args.get("works", True)).lower() != "false")
                    checked = (f"{claim[0]} burn {claim[1]} x {claim[2]:g} dv {claim[3]:g}, said to "
                               f"{'work' if claim[4] else 'fail'}: {self.check(self.obs, *claim)}")
                except Exception as e:
                    checked = f"not checked: {str(e)[:150]}"
            r = self.memory.note("granite", "lesson", f"Granite (System 2), hypothesis. System 1 check: {checked}. "
                                 f"Finding: {finding}", "open", f"System 2 finding: {topic}")
            return {"stored": r["ok"], "system1_check": checked}
        if name == "osg_schema":
            return self.compute("schema", {"name": args["tool"]})
        if name == "osg_call":
            return self.compute(args["tool"], args.get("args") or {})
        if name == "forecast":
            o, direction = self.obs, args["direction"]
            best = moon.forecast(self.compute, moon.state_of(o), 6 * 86400.0, wait_s=max(0.0, float(args["wait_s"])),
                                 burn=moon.push(float(args["dv"]), o["fuel_kg"], direction), near_m=6e7)
            return {"closest_to_moon_km": round(best["pass_km"]), "in_h": round(best["pass_in_s"] / 3600, 1),
                    "braking_needed_m_s": round(best["capture_m_s"]), "orbit_round_moon_now": best["orbit"],
                    **{k: True for k in ("dry", "cut_short") if best.get(k)}}
        if name == "fly":
            self.obs = self.fly(args)
            return {k: self.obs.get(k) for k in ("t", "alt_m", "tgt_dist_km", "tgt_speed", "tgt_pe_km", "tgt_ap_km",
                                                 "tgt_ecc", "fuel_kg", "rate")}
        return {"error": "unknown tool"}

    def command(self, question, obs, calls=8):
        """System 2 works the question with its tools and returns (direction, x, dv), or None."""
        self.obs, self.calls = obs, self.calls + 1
        seen = {k: obs.get(k) for k in ("alt_m", "period_s", "fuel_kg", "tgt_dist_km", "tgt_alt_km", "tgt_speed",
                                        "tgt_pe_km", "tgt_ap_km", "tgt_ecc")}
        messages = [{"role": "system", "content": self.system},
                    {"role": "user", "content": f"{question}\nInstruments: {json.dumps(seen)}"}]
        for turn in range(calls):
            body = {"messages": messages, "tools": self.tools, "temperature": 0.7, "max_tokens": 300,
                    "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False},
                    "tool_choice": "required"}
            began = time.time()
            try:
                reply = http_json(self.llm + "/v1/chat/completions", body, 900)["choices"][0]["message"]
            except (OSError, ValueError, KeyError) as e:
                self.log({"granite_error": repr(e)})
                return None
            self.record("system2", "granite", "commander", {"messages": messages[1:]}, reply,
                             round(time.time() - began, 1))
            calls_made = reply.get("tool_calls") or []
            if self.quit.is_set():          # the search is over: an answer given now is still taken, to be checked
                calls_made = [c for c in calls_made if c["function"]["name"] == "decide"]
            if not calls_made:
                return None
            messages.append(reply)
            for c in calls_made:
                name = c["function"]["name"]
                try:
                    args = json.loads(c["function"]["arguments"] or "{}")
                    if name == "decide":
                        return (str(args["direction"]), float(args["x"]), float(args["dv"]))
                    result = self.tool(name, args)
                except Exception as e:              # a wrong call is answered, not fatal
                    result = {"error": str(e)[:200]}
                self.say({"granite_tool": name, "turn": turn})
                messages.append({"role": "tool", "tool_call_id": c.get("id"), "content": json.dumps(result)[:1500]})
        return None
