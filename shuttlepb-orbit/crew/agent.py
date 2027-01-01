#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""How the crew's minds reach OSG. System 1 (Laya with a reflex) picks among options in a fraction of a second.
System 2 (Granite) is called only when System 1 escalates: it has every OSG Compute tool, the OSG memory and the
ship's own controls, and calls them itself."""
import json
import time

from crew import http_json
import moon

MEMORY = {
    "guide": "how this memory is organised and why to use it (read first)",
    "lesson": "after every flight: what was tried, what came of it and why it failed or succeeded",
    "departure_flown": "departure burns flown: values, direction and result",
    "braking_flown": "braking burns flown: values, direction and result",
    "correction_flown": "corrections flown on the way to the Moon",
    "trim_flown": "burns flown in orbit round the Moon to repair it",
    "crossing2": "whole flights and how they ended",
    "rehearsals": "what rehearsing found and which changes helped",
    "advice": "what the commander concluded earlier, to reuse",
}
GUIDE = ("OSG MEMORY of the Moon crossing. Why use it: every flight costs real time, so read what earlier flights and "
         "other setups learned before trying anything, and save what you learn so they need not find it again.\n"
         + "\n".join(f"{k}: {v}" for k, v in MEMORY.items()))
SYSTEM = """You are the commander of the spacecraft ShuttlePB, flying from Earth orbit into orbit round the Moon.
Use your tools. First look in OSG memory, then calculate with OSG Compute (forecast flies the ship through OSG's
osg_flight from its present state), then answer with decide. Save anything another crew should know with memory_save.
Directions: prograde, retrograde, normal, antinormal, against_moon. Never guess what a tool can tell you.
OSG Compute tools (osg_schema gives a tool's arguments, osg_call runs it):
"""


def _tool(name, description, properties, required=()):
    return {"type": "function", "function": {"name": name, "description": description, "parameters":
            {"type": "object", "properties": properties, "required": list(required)}}}


TEXT, NUMBER = {"type": "string"}, {"type": "number"}
TOOLS = [
    _tool("memory_notes", "Latest OSG memory records of one kind: " + "; ".join(f"{k} = {v}" for k, v in MEMORY.items()),
          {"kind": TEXT, "n": NUMBER}, ("kind",)),
    _tool("memory_search", "Records of one kind that match words.", {"kind": TEXT, "words": TEXT}, ("kind", "words")),
    _tool("memory_save", "Keep a finding in OSG memory for later flights and other crews.", {"text": TEXT}, ("text",)),
    _tool("osg_multi", "Any other OSG Multi operation: context {query, tokens}; recent {run, attempt, n} and range "
          "{run, attempt, from, n} flight samples; events {n}; streams {} lists the stored flights; similar "
          "{state, n, least} past situations.", {"op": TEXT, "args": {"type": "object"}}, ("op",)),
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


class Mind:
    def __init__(self, crew, compute, fly, say):
        """compute(name, args) runs and logs OSG Compute; fly(controls) flies them and returns the observation."""
        self.crew, self.compute, self.fly, self.say = crew, compute, fly, say
        self.obs, self.examples, self.asked = None, [], None
        if [n["text"] for n in crew.notes("guide", 1)] != [GUIDE]:
            crew.note("harness", "guide", GUIDE)
        self.system = SYSTEM + "\n".join(f"{n}: {t.get('description', '')[:120]}" for n, t in crew.compute.tools.items())

    # ---- System 1 ----
    def pick(self, question, options):
        q = {"a": {"type": "choice", "instructions": question, "criteria": options}}
        began = time.time()
        p = self.crew.laya.predict(question, q)["answers"]["a"]["probabilities"]
        choice = max(options, key=lambda o: p.get(o, 0))
        self.crew.record("system1", "laya", "pilot", q, {"probabilities": p, "flown": choice},
                         round(time.time() - began, 3))
        self.asked = (question, q, choice)
        return choice

    def learned(self, better):
        """What the last choice led to becomes a training example for System 1."""
        if self.asked:
            question, q, choice = self.asked
            options = list(q["a"]["criteria"])
            good = 0.85 if better else 0.02
            p = {o: (good if o == choice else (1 - good) / (len(options) - 1)) for o in options}
            self.examples.append({"state": question, "questions": q, "gold": {"a": {"probabilities": p}}})
            self.asked = None

    def recall(self, kind, n):
        out = []
        for note in self.crew.notes(kind, n):
            try:
                out.append(json.loads(note["text"]))
            except ValueError:
                out.append(note["text"])
        return out

    # ---- System 2 ----
    def tool(self, name, args):
        if name == "memory_notes":
            return [x["text"][:400] for x in self.crew.notes(args["kind"], int(args.get("n") or 3))]
        if name == "memory_search":
            r = self.crew.osg.ask({"op": "search", "kind": args["kind"], "query": args["words"], "n": 3})
            return [x["text"][:400] for x in r.get("items", [])]
        if name == "memory_save":
            return self.crew.note("granite", "advice", args["text"])
        if name == "osg_multi":
            if args["op"] not in ("context", "recent", "range", "events", "streams", "similar"):
                return {"error": "unknown operation"}
            return self.crew.osg.ask({**(args.get("args") or {}), "op": args["op"]})
        if name == "osg_schema":
            return self.crew.compute.call("schema", {"name": args["tool"]})
        if name == "osg_call":
            return self.compute(args["tool"], args.get("args") or {})
        if name == "forecast":
            o, dv = self.obs, float(args["dv"])
            state = moon.state_of(o)
            if float(args["wait_s"]) > 0:
                state = moon.coast(self.compute, state, float(args["wait_s"]))[0]
            after = moon.burn(self.compute, state, dv, o["fuel_kg"], args["direction"], o["tgt_dist_km"] < 60000)[0]
            best = moon.coast(self.compute, after, 6 * 86400.0, stop_past_moon=True)[1]
            return {"closest_to_moon_km": round(best["height_m"] / 1000), "in_h": round(best["in_s"] / 3600, 1),
                    "braking_needed_m_s": round(best.get("capture_dv_m_s", 0)),
                    "orbit_round_moon_now": moon.orbit(self.compute, after)}
        if name == "fly":
            self.obs = self.fly(args)
            return {k: self.obs.get(k) for k in ("t", "alt_m", "tgt_dist_km", "tgt_speed", "tgt_pe_km", "tgt_ap_km",
                                                 "tgt_ecc", "fuel_kg", "rate")}
        return {"error": "unknown tool"}

    def command(self, question, obs, calls=8):
        """System 2 works the question with its tools and returns (direction, x, dv), or None."""
        self.obs = obs
        seen = {k: obs.get(k) for k in ("alt_m", "period_s", "fuel_kg", "tgt_dist_km", "tgt_alt_km", "tgt_speed",
                                        "tgt_pe_km", "tgt_ap_km", "tgt_ecc")}
        messages = [{"role": "system", "content": self.system},
                    {"role": "user", "content": f"{question}\nInstruments: {json.dumps(seen)}"}]
        for turn in range(calls):
            body = {"messages": messages, "tools": TOOLS, "temperature": 0.7, "max_tokens": 300,
                    "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False},
                    "tool_choice": "required"}
            began = time.time()
            try:
                reply = http_json(self.crew.a.llm + "/v1/chat/completions", body, 900)["choices"][0]["message"]
            except (OSError, ValueError, KeyError) as e:
                self.crew.log({"granite_error": repr(e)})
                return None
            self.crew.record("system2", "granite", "commander", {"messages": messages[1:]}, reply,
                             round(time.time() - began, 1))
            calls_made = reply.get("tool_calls") or []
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
