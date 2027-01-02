#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The flight plan, for any goal. System 2 (Granite) reads what OSG Multi holds and writes the steps; OSG Compute
rehearses them; the plan is kept in OSG Multi; System 1 reads the current step with every decision; after a failed
flight System 2 revises it. Nothing about a body, craft or manoeuvre is written here: the goal, the actions, the
instruments and the way to rehearse are handed in."""
import json, re, time

from harness import http_json

COMMANDER = ("You are the commander of this spacecraft. You plan the flight from its manual, from what earlier flights "
             "left in the crew's memory, and from rehearsals of your own plan. Each step of a plan names one action, "
             "and the instrument reading at which it is over. 'until' ENDS the step: the next step begins as soon as it "
             "is true, so it must still be false when its step begins, and become true by doing the step's action. "
             "It is not a limit to stay within. Reply with JSON only.")


def met(step, readings, seconds):
    """Whether a step's end condition holds."""
    value = seconds if step["until"] == "seconds_in_step" else readings.get(step["until"])
    if value is None:
        return False
    return value > step["value"] if step["is"] == "above" else value < step["value"]


def said(step, number, of):
    return (f"Plan step {number}/{of}: {step['do']}: {step['action']} until {step['until']} {step['is']} "
            f"{step['value']:g}.")


class Planner:
    def __init__(self, llm, memory, record, log, name, goal, actions, instruments, rehearse):
        """actions: name -> what it does. instruments: names a step's end may be read from.
        rehearse: steps -> {"score": 0..1, "text": what OSG Compute says comes of them}."""
        self.llm, self.memory, self.record, self.log = llm, memory, record, log
        self.name, self.goal, self.actions, self.rehearse = name, goal, actions, rehearse
        self.instruments = [*instruments, "seconds_in_step"]
        self.steps, self.score, self.text, self.failed, self.version = [], 0.0, "", 0, 0
        self.tried, self.reading = False, ""

    def ask(self, user, schema, tokens):
        manual = "\n".join(n["text"] for n in self.memory.notes("manual", 40))[:14000]
        body = {"messages": [{"role": "system", "content": f"{COMMANDER}\nFLIGHT MANUAL:\n{manual}"},
                             {"role": "user", "content": user}],
                "temperature": 0.7, "max_tokens": tokens, "cache_prompt": True,
                "chat_template_kwargs": {"enable_thinking": False},
                "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}}
        began = time.time()
        text = http_json(self.llm + "/v1/chat/completions", body, 900)["choices"][0]["message"].get("content") or ""
        self.record("system2", "plan_call", "commander", {"task": user}, {"reply": text}, round(time.time() - began, 1))
        return json.loads(text)

    def read(self):
        """Granite says what it wants to know; OSG Multi's GraphRAG answers from manuals, documents and lessons."""
        questions = [f"How is this reached: {self.goal}"]
        try:
            questions += self.ask(f"Goal: {self.goal}\nWhat do you need to look up in the crew's memory before you plan? "
                                  "Up to 4 short questions.",
                                  {"type": "object", "required": ["questions"], "properties": {"questions": {
                                      "type": "array", "maxItems": 4, "items": {"type": "string", "maxLength": 120}}}},
                                  200)["questions"]
        except Exception as e:
            self.log({"plan_error": repr(e)[:200]})
        found = {}
        for q in questions[:5]:
            for item in self.memory.graphrag(q, 600):
                found.setdefault(item["id"], f"- {item['task']}: {item['decision'][:300]}")
        lessons = [f"- {n['text'][:250]}" for n in self.memory.notes("lesson", 8)]
        self.record("system2", "plan_reading", "commander", {"questions": questions}, {"records": list(found)})
        return ("FROM MEMORY:\n" + "\n".join(found.values())[:5000] + "\nLESSONS OF FLIGHTS:\n" +
                ("\n".join(lessons)[:2000] or "- none yet"))

    def clean(self, steps):
        out = []
        for s in steps[:8]:
            if s.get("action") in self.actions and s.get("until") in self.instruments and s.get("is") in ("above", "below"):
                out.append({"do": re.sub(r"\s+", " ", str(s.get("do", "")))[:80], "action": s["action"],
                            "until": s["until"], "is": s["is"], "value": float(s["value"])})
        return out

    def draft(self, why, tries, budget_s):
        """Plans written and rehearsed until one reaches the goal or the tries are used. Returns the best."""
        schema = {"type": "object", "required": ["steps"], "properties": {"steps": {
            "type": "array", "minItems": 1, "maxItems": 8, "items": {
                "type": "object", "required": ["do", "action", "until", "is", "value"], "properties": {
                    "do": {"type": "string", "maxLength": 80}, "action": {"type": "string", "enum": list(self.actions)},
                    "until": {"type": "string", "enum": self.instruments},
                    "is": {"type": "string", "enum": ["above", "below"]}, "value": {"type": "number"}}}}}}
        actions = "\n".join(f"{n}: {d}" for n, d in self.actions.items())
        task = (f"{self.reading}\nGOAL: {self.goal}\nACTIONS:\n{actions}\nINSTRUMENTS: {', '.join(self.instruments)}\n"
                f"{why}")
        best, history, began = None, "", time.time()
        for n in range(tries):
            if n and time.time() - began > budget_s:
                break
            try:
                steps = self.clean(self.ask(task + history + "\nWrite the plan.", schema, 600)["steps"])
                if not steps:
                    continue
                result = self.rehearse(steps)
            except Exception as e:                      # a failed draft must not end the flight
                self.log({"plan_error": repr(e)[:200]})
                continue
            self.record("compute", "plan_rehearsal", "commander", {"steps": steps}, result)
            if best is None or result["score"] > best[1]["score"]:
                best = (steps, result)
            if result["score"] >= 1:
                break
            history = (f"\nYour plan {json.dumps(steps)} was rehearsed with OSG Compute: {result['text']}. "
                       "Write a better one.")
        return best

    def adopt(self, best, after):
        self.steps, self.score, self.text = best[0], best[1]["score"], best[1]["text"]
        self.failed, self.version = 0, self.version + 1
        plan = {"goal": self.name, "version": self.version, "after": after, "steps": self.steps,
                "rehearsal": self.text, "score": round(self.score, 3)}
        self.memory.note("granite", "flight_plan", json.dumps(plan, separators=(",", ":")))
        self.memory.graph([{"id": f"agent:plan:{self.name}", "task": f"flight plan for {self.name}, version {self.version}",
                            "decision": " ".join(said(s, i + 1, len(self.steps)) for i, s in enumerate(self.steps))[:900],
                            "outcome": self.text[:300], "tags": ["plan"]}])
        print(json.dumps({"flight_plan": plan}), flush=True)

    def first(self, now):
        """Before the first flight."""
        self.tried = True
        try:
            held = [json.loads(n["text"]) for n in self.memory.notes("flight_plan", 50)]
            earlier = [p for p in held if p["goal"] == self.name]
            self.reading = self.read()
            why = f"NOW: {now}\n" + (f"An earlier plan in memory: {json.dumps(earlier[-1]['steps'])}; its rehearsal: "
                                     f"{earlier[-1]['rehearsal']}\n" if earlier else "")
            best = self.draft(why, 3, 420)
            if best:
                self.adopt(best, "reading")
        except Exception as e:                          # System 1 then flies without a plan
            self.log({"plan_error": repr(e)[:200]})

    def revise(self, report):
        """After a failed flight."""
        if not self.steps:
            return
        self.failed += 1
        try:
            best = self.draft(f"The plan {json.dumps(self.steps)} was flown and failed: {report}\n"
                              "Change what made it fail.", 2, 150)
            # a revision that rehearses worse replaces the plan only after it has failed several times
            if best and (best[1]["score"] >= self.score - 0.05 or self.failed >= 3):
                self.adopt(best, report[:300])
        except Exception as e:
            self.log({"plan_error": repr(e)[:200]})
