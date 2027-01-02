#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The flight plan, for any goal. System 2 (Granite) reads what OSG Multi holds and writes the steps; OSG Compute
rehearses them; the plan is kept in OSG Multi; System 1 reads the current step with every decision; after a failed
flight System 2 revises it. The plan is advice: it moves no control. Nothing about a body or manoeuvre is written here:
the goal, the autopilot buttons, the instruments and the way to rehearse are handed in."""
import json, re, time

from harness import http_json

COMMANDER = ("You are the commander of this spacecraft. You plan the flight from its manual, from what earlier flights "
             "left in the crew's memory, and from rehearsals of your own plan. Each step of a plan says what the engines, "
             "nose, heading and autopilot are to be, and the instrument reading at which it is over. 'until' ENDS the step: the next step begins as soon as it "
             "is true, so it must still be false when its step begins, and become true by flying the step. "
             "It is not a limit to stay within. Reply with JSON only.")


def met(step, readings, seconds):
    """Whether a step's end condition holds."""
    value = seconds if step["until"] == "seconds_in_step" else readings.get(step["until"])
    if value is None:
        return False
    return value > step["value"] if step["is"] == "above" else value < step["value"]


LIMITS = {"main": (0, 1), "hover": (0, 1), "nose": (-30, 90), "heading": (0, 360)}


def settings(step):
    return (f"main {step['main']:g}, hover {step['hover']:g}, nose {step['nose']:g}, heading {step['heading']:g}, "
            f"{step['mode']}")


def short(step):
    return f"{settings(step)} until {step['until']} {step['is']} {step['value']:g}"


def changed(steps, edit):
    """The plan with one step replaced, put in before, or removed."""
    i, out = int(edit["number"]) - 1, [dict(s) for s in steps]
    if edit["change"] == "insert_before":
        out.insert(max(0, min(i, len(out))), edit["step"])
    elif not 0 <= i < len(out):
        return out
    elif edit["change"] == "remove":
        del out[i]
    else:
        out[i] = edit["step"]
    return out


def cut(text, most):
    """A text too long to hand over says so."""
    return text if len(text) <= most else f"{text[:most]} ...[{len(text) - most} characters cut]"


def said(step, number, of):
    return f"Plan step {number}/{of}: {step['do']}: {short(step)}."


THINK = 2048    # Granite's thinking tokens per reply; run.ps1 gives llama-server the same --reasoning-budget


class Planner:
    def __init__(self, llm, memory, record, log, name, goal, modes, instruments, rehearse):
        """modes: the autopilot buttons a step may ask for. instruments: names a step's end may be read from.
        rehearse: steps -> {"score": 0..1, "text": what OSG Compute says comes of them}."""
        self.llm, self.memory, self.record, self.log = llm, memory, record, log
        self.name, self.goal, self.modes, self.rehearse = name, goal, list(modes), rehearse
        self.instruments = [*instruments, "seconds_in_step"]
        self.steps, self.score, self.text, self.failed, self.version = [], 0.0, "", 0, 0
        self.tried, self.reading, self.top = False, "", 0.0

    def ask(self, user, schema, tokens):
        manual = "\n".join(n["text"] for n in self.memory.notes("manual", 40))[:14000]
        body = {"messages": [{"role": "system", "content": f"{COMMANDER}\nFLIGHT MANUAL:\n{manual}"},
                             {"role": "user", "content": user}],
                "temperature": 0.7, "max_tokens": THINK + tokens, "cache_prompt": True,
                "chat_template_kwargs": {"enable_thinking": True},
                "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}}
        began = time.time()
        said_ = http_json(self.llm + "/v1/chat/completions", body, 1800)["choices"][0]["message"]
        text, thought = said_.get("content") or "", said_.get("reasoning_content") or ""
        self.record("system2", "plan_call", "commander", {"task": user}, {"thought": thought, "reply": text},
                    round(time.time() - began, 1))
        self.log({"plan_call_s": round(time.time() - began, 1), "thought": thought[-1500:], "reply": text[-1500:]})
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
        self.record("system2", "plan_questions", "commander", {"goal": self.goal}, {"questions": questions})
        return self.recall(questions[:5])

    def recall(self, questions):
        """What OSG Multi holds on these questions now, and the latest lessons."""
        found = {}
        for q in questions:
            for item in self.memory.graphrag(q, 600):
                found.setdefault(item["id"], f"- {item['task']}: {cut(item['decision'], 900)}")
        lessons = [f"- {cut(n['text'], 600)}" for n in self.memory.notes("lesson", 8)]
        self.record("system2", "plan_reading", "commander", {"questions": questions}, {"records": list(found)})
        return ("FROM MEMORY:\n" + cut("\n".join(found.values()), 9000) + "\nLESSONS OF FLIGHTS:\n" +
                (cut("\n".join(lessons), 3000) or "- none yet"))

    def clean(self, steps):
        out = []
        for s in steps[:8]:
            if s.get("mode") in self.modes and s.get("until") in self.instruments and s.get("is") in ("above", "below"):
                out.append({"do": re.sub(r"\s+", " ", str(s.get("do", "")))[:80],
                            **{k: round(max(lo, min(hi, float(s.get(k, 0)))), 2) for k, (lo, hi) in LIMITS.items()},
                            "mode": s["mode"], "until": s["until"], "is": s["is"], "value": float(s["value"])})
        return out

    def draft(self, why, tries, budget_s, base=None):
        """A whole plan if there is none to start from; then one step of the best one changed at a time, every
        change rehearsed. Returns the best plan written here."""
        step = {"type": "object", "required": ["do", *LIMITS, "mode", "until", "is", "value"], "properties": {
            "do": {"type": "string", "maxLength": 80}, **{k: {"type": "number"} for k in LIMITS},
            "mode": {"type": "string", "enum": self.modes},
            "until": {"type": "string", "enum": self.instruments},
            "is": {"type": "string", "enum": ["above", "below"]}, "value": {"type": "number"}}}
        whole = {"type": "object", "required": ["steps"], "properties": {"steps": {
            "type": "array", "minItems": 1, "maxItems": 8, "items": step}}}
        one = {"type": "object", "required": ["number", "change", "step"], "properties": {
            "number": {"type": "integer", "minimum": 1, "maximum": 9},
            "change": {"type": "string", "enum": ["replace", "insert_before", "remove"]}, "step": step}}
        controls = ("main and hover are throttles 0..1; nose is degrees above the horizon, which the pilot holds with "
                    f"the stick; heading 90 is east; mode is one of {', '.join(self.modes)} (hold: no autopilot button)")
        task = (f"{self.reading}\nGOAL: {self.goal}\nA STEP: {controls}.\nINSTRUMENTS: {', '.join(self.instruments)}\n"
                f"{why}")
        best, tried, began = None, [], time.time()
        for n in range(tries):
            if n and time.time() - began > budget_s:
                break
            edit = None
            try:
                if base is None:
                    steps = self.clean(self.ask(task + "\nWrite the plan.", whole, 900)["steps"])
                else:
                    numbered = "\n".join(f"{i + 1}. {short(s)}" for i, s in enumerate(base[0]))
                    edit = self.ask(f"{task}\nYOUR BEST PLAN SO FAR:\n{numbered}\nREHEARSED WITH OSG COMPUTE: {base[1]['text']}\n"
                                    + (f"Changes already tried that did not help: {'; '.join(tried[-8:])}\n" if tried else "")
                                    + "Change ONE step, where the rehearsal shows it goes wrong: its number; replace it, "
                                    "put a step in before it (one past the last adds at the end), or remove it; and the step.",
                                    one, 260)
                    steps = self.clean(changed(base[0], edit))
                if not steps or (base and steps == base[0]):
                    continue
                result = self.rehearse(steps)
            except Exception as e:                      # a failed draft must not end the flight
                self.log({"plan_error": repr(e)[:200]})
                continue
            self.record("compute", "plan_rehearsal", "commander", {"steps": steps, "change": edit}, result)
            if best is None or result["score"] > best[1]["score"]:
                best = (steps, result)
            if base is None or result["score"] >= base[1]["score"]:
                base = (steps, result)
            elif edit:
                tried.append(f"{edit['change']} {edit['number']} {short(edit['step'])} ({result['score']:.2f})")
            if result["score"] >= 1:
                break
        return best

    def adopt(self, best, after):
        self.steps, self.score, self.text = best[0], best[1]["score"], best[1]["text"]
        # the mark a later plan is held against: it moves down only when a worse plan had to be taken
        self.top = self.score if self.score < self.top - 0.05 else max(self.top, self.score)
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
            best = self.draft(why, 16, 1500)
            if best:
                self.adopt(best, "reading")
        except Exception as e:                          # System 1 then flies without a plan
            self.log({"plan_error": repr(e)[:200]})

    def revise(self, report):
        """After a failed flight."""
        if not self.steps:                              # no plan was written before: write one now
            self.first(f"a flight failed: {report}")
            return
        self.failed += 1
        try:
            lately = self.recall([f"How is this reached: {self.goal}", report[:200]])    # what was learned since
            now = self.rehearse(self.steps)             # the present plan, as the forecast stands today
            self.score, self.text = now["score"], now["text"]
            best = self.draft(f"SINCE THE LAST PLAN\n{cut(lately, 6000)}\n"
                              f"The plan {json.dumps(self.steps)} was flown and failed: {report}\n"
                              "Change what made it fail.", 8, 900, (self.steps, now))
            # a plan that rehearses worse than the best so far is taken only after several failures
            if best and (best[1]["score"] >= self.top - 0.05 or self.failed >= 3):
                self.adopt(best, report[:300])
        except Exception as e:
            self.log({"plan_error": repr(e)[:200]})
