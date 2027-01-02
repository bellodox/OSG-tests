# ShuttlePB flown by an AI crew

One Metaverse Simulator and one unmodified ShuttlePB with full fuel. An agent crew works the real cockpit controls and
learns to fly from its own flights. No program flies the ship: no attitude program, no trajectory, no automatic cut-off.

**Status: in development.** The method below has run only against test stand-ins, not yet as a whole in the simulator.

## The goal, in two parts
1. From the pad at Cape Canaveral to one orbit: low side over 200 km, peak under 990 km, engines off.
2. From that orbit to an orbit of the Moon: low side over 50 km, peak under 1000 km, engines off.

Each part is done after one success. Both share one run of at most 5.5 hours, the simulator and what is stored in OSG.
Goals are settings (`crew/goals.json`), so another body is another entry. The same pilot (`crew/pilot.py`) flies both;
away from the pad's body `crew/far.py` gives it that body's instruments and forecast.

## Who does what
| Layer | What it does |
|---|---|
| System 0, body | The plugin puts the controls it is sent on the ship and reports the cockpit: instruments, screens, HUD markers, map, radios, where every control stands |
| System 1, reflex | The state is put into a coarse cell. When the ship enters a cell for which OSG holds a proven setting, it is flown at once |
| System 1, judgement | Otherwise, and for as long as the ship stays there, Laya reads the instruments and chooses: keep the controls, a setting flown here or in a similar situation (each with its forecast), change one control, read another screen, or ask the commander |
| System 2, commander | Granite writes the flight plan, answers when asked, and after a failed flight revises the plan and notes a lesson. It advises; it moves no control |

**Controls:** main and hover throttle, stick (pitch, yaw, roll), control surfaces, translation thrusters, the autopilot
buttons (killrot, level, prograde, retrograde, normal, antinormal, hold altitude), reference and target, both radios,
time acceleration and undock. Camera views are not given: the models read text only.

**Time:** the simulator runs at clock speed, also while Laya decides. It is paused only while Granite thinks. The ship
keeps the controls where they were set. Time acceleration is refused with an engine or the stick on, and in the air.

## The flight plan (`crew/planning.py`)
The flight manual opens with a short briefing for this ship (take-off on the hover engine, then to orbit and to the Moon). Granite gets it with every planning and advice call.
Granite thinks in every planning, advice and lesson call (up to 2048 thinking tokens, several minutes each on the runner; the
simulator is paused for up to an hour). A flight with no progress for 5 minutes, on the pad too, asks Granite by itself. Granite rethinks the plan after every third
failed flight. "records of run <id>" in the trigger file starts a run with what that run stored.
`system3.py` planted the readings of one real orbit flight and one real Moon flight (both flown with the earlier controls) into
OSG Multi as System 3's findings. A success in a run seeded this way is assisted.

Before the first flight Granite reads what OSG holds (manuals, documents, lessons), writes steps (controls to hold and
the instrument reading that ends each), and improves them one change at a time. Every change is rehearsed with OSG
Compute before it is flown. Laya sees the current step with each decision, and is told when the forecast says flying it
on would end the flight. The plan is advice.

## Forecasts (OSG Compute)
- Near the pad's body: `crew/foresee.py` solves the motion as a power series with OSG Compute; `crew/predict.py` covers
  what that method does not. Differences from what was flown are stored and correct later forecasts where that has
  proved closer.
- Away from it: `crew/moon.py` asks OSG Compute (`osg_mission`) for the ship under Earth, Moon and Sun. A burn is forecast
  only along the orbit, with the hover engine off.
- The options Laya weighs are forecast side by side, one OSG Compute server per processor core, up to four.

## Learning
Every flight, failed ones too, gives each (situation, setting) flown the progress that followed. A flight that ended
badly is worth 0.3 of what it passed through. Practice restarts from saved states. Laya's decision layers are retrained
between flights on these results (`crew/learn_laya.py`). Reflexes and similar situations are rebuilt from OSG, so a
later run starts with what earlier ones learned.

## OSG is the memory
OSG Multi holds the vehicle facts, the instructions and every document (this one, the flight manual, the simulator
manual) as linked records, read by words, by meaning and along the links. During flights the crew adds the plan,
lessons, what each setting led to, forecast errors, finishing-burn calculations, the talk between pilot and commander,
and the flown paths. OSG Compute keeps its receipts.

## Restarts
The ship is put back, keeping everything in OSG, when it stays tilted over 60° on the ground for 10 s, hits the ground
faster than 10 m/s, lands again after 60 s, runs out of fuel short of orbit (or on an impact course away from the pad's
body), or goes above the height limit.

## Starting a run
Workflow `orbit-run` starts on a change to `trigger` on branch `orbit-test`, or by hand. Words in `trigger`:

| Words | Effect |
|---|---|
| `both parts` | part 1, then part 2 |
| `moon` | part 2 only, from a fixed starting orbit; records in `moon-data/` |
| `NN minutes` | length of the run (default 335) |
| `empty records` | start with nothing flown stored; records go to `results/run-<id>/data`, `data/` stays as it is |
| `start date MJD <day>` | the same start on another date |

The pilot may ask the commander once per situation and once per flight; after 5 minutes without progress the flight asks again by itself.

Progress is published to `progress.txt` on branch `orbit-progress` while it runs. `results/run-<id>/` holds the summary, one line per flight
(`flights.jsonl`), every call of all layers (`calls-*.jsonl.gz`), telemetry and the replay (`replay.tar.gz`: copy its
`Flights` and `Scenarios` into the simulator folder and open a scenario under `Playback`).

## Files
| File | What it is |
|---|---|
| `plugin/` | OrbitCrew simulator plugin (C++), System 0 |
| `crew/pilot.py` | The pilot: reflex, judgement, commander calls, learning |
| `crew/crew.py` | Records, radio, model calls and other shared parts |
| `crew/rules.json` | Vehicle and body facts and the crew guide, loaded into OSG |
| `crew/harness.py`, `crew/osg_bridge.mjs` | Links to the simulator, OSG Multi and OSG Compute |
| `flight-manual.md`, `simulator-manual.md`, `knowledge.json` | What the crew reads (manual texts are MIT licensed) |
| `crew/test_checks.py` | Checks of the forecasts' use and the planner, no simulator needed |
| `smoke.py`, `smoke.ps1` | Scripted check of the plugin, no agents (workflow `orbit-smoke`) |
| `orbit.scn`, `setup-sim.ps1`, `run.ps1` | Scenario, simulator setup, run |
| `runtime/multi`, `runtime/compute` | OSG Multi 0.4.0-compute.15 and OSG Compute 0.4.0-compute.17 (Apache-2.0) |
| `data/`, `data-faulty-runs/` | OSG stores of earlier runs; the second is from a faulty harness and is not loaded |
