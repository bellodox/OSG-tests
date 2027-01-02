# ShuttlePB: pad to 200 km orbit

One Metaverse Simulator, one unmodified ShuttlePB with full fuel at Cape Canaveral. Goal:
periapsis of at least 200 km with engines off, within 6 hours of wall-clock time.

**Status: in development.**

**One run, two parts** (`both parts` in the trigger file): from the pad to one orbit (`crew/pilot.py`), then, on success, from that same orbit to an orbit of the Moon (`crew/depart.py`). Both share 5.5 hours, the simulator and the OSG data folder, which starts empty.

## The flight plan (`crew/planning.py`), in both parts and for any goal
1. Before the first flight System 2 (Granite) asks OSG Multi what it wants to know (GraphRAG over manuals, documents
   and lessons), reads the flight manual and writes a plan: steps, each an action and the instrument reading that ends it.
2. OSG Compute rehearses the plan before it is flown and reports what every step did. Granite then changes one step
   of its best plan at a time, each change rehearsed (up to 16 before the first flight, 8 after a failed one). Part 1:
   the whole flight from the pad, as a chain of forecasts. Part 2: the first burn, searched with the burn that follows
   it. The best plan is kept in OSG Multi (`flight_plan`, and a graph record).
3. Part 1: the plan step's action is flown while the instruments allow it. OSG Compute flies it ahead (two minutes, or
   until the step ends or orbit is reached); if it would end the flight first (ground, fall, height limit, empty tanks,
   or a peak over the goal within 20 s) System 1 chooses instead, and is told the step is failing. A powered step is
   read again every 10 s. The rehearsal ends each step at the same reading as the flight does. Part 2: the plan's
   `until` readings count, and burns and coasts are read on the way. Without a plan, or once it is flown, System 1
   chooses.
4. After a failed flight Granite gets where every step ended or was left, and revises. A revision that rehearses worse
   than the best plan so far replaces it only after three failed flights. `python3 crew/test_checks.py` tests these checks.
5. A flight that ends badly is worth 0.3 of what its states had reached, so its actions are not learned as good ones.

Forecasts: Part 1 one minute ahead for each action compared; Part 2 where coasting leads at every decision. Granite
reads the manual and excerpts it asked for, not all of the simulator manual. `planning.py` names no body or manoeuvre;
the forecast model (`predict.py`: Earth's spin and air, the Cape) and Part 2's burns (a craft going to its target's
orbit) are still specific.

## Training mode: the crew learns to fly (`crew/pilot.py`)

`run.ps1` starts this mode. The ship is reset until one flight from the pad reaches the orbit or time runs out.

**The goal is a setting** (`crew/goals.json`, `run.ps1 -Goal`): target body, orbit limits, reset height, time
acceleration and how many live successes in a row count as mastered. `earth-orbit` is flown. `moon-orbit` is flown by
`crew/depart.py` (see "Moon crossing" below). The stages below are the Earth-orbit training.

The simulator waits while the crew decides, and practice flights restart from saved states.

| Layer | What it does |
|---|---|
| System 0, body | The plugin holds engines and nose every physics step and reports the state |
| System 1, reflex | The state is read every half second and put into a coarse cell (height, climb, east speed, peak, low side). A proven action for the cell is flown at once |
| System 1, judgement | In a new or disputed cell, where no plan step holds (none, used up, or failing), Laya picks. She sees every control setting, in random order, six at a time, and the picks meet in a last question with an OSG Compute forecast for each. Her pick is drawn by her own probabilities. No code ranks the options or adds to them |
| System 2, brain | Between decisions of training flights, Granite may run forecasts, search OSG and call OSG Compute. An answer that its forecast rates worse is not taken |

- **Controls:** hover, main engine, nose -8 to 80 degrees, heading 80 to 100, every autopilot button (killrot, level, prograde, retrograde, normal, antinormal, hold altitude), coast, and waiting on the pad with time acceleration. Not used: the small translation thrusters.
- **System 0** lights a prograde or retrograde burn above 90 km only once the nose is within 30 degrees of the path.
- **Score of a state:** the speed still missing for the orbit, worked out from OSG Compute's finishing-burn
  calculation. Each action gets half the score it led to and half the best score that followed.
- **Forecast** (`crew/foresee.py`): the motion is written as a power series in time and OSG Compute solves it exactly.
  Each finalist is forecast this way before Laya picks. `crew/predict.py` only sorts out which options
  get there, and covers hold-altitude. The autopilot's turn onto the path (5 degrees per second) is part of it.
- **Checked against flight:** every action flown for 3 to 160 s is compared with its forecast. The difference is kept in
  OSG per action and height, and corrects later forecasts only where the corrected
  ones have been closer.
- **Similar situations:** every step flown is a point in OSG Multi (height, climb, level speed, peak, low side, time to
  the peak). OSG's nearest-vector search finds past steps like the present one, from any cell, run or goal. Three good
  results are enough to act at once; fewer still weigh in Laya's options and are shown to Granite.
- **Training Laya:** her decision layers are retrained between flights (`crew/learn_laya.py`, encoder frozen).
  A result that answers at random is not taken.
- **Orbit:** low side over 200 km and peak under 990 km.
- **Progress while running:** branch `orbit-progress`, file `shuttlepb-orbit/progress.txt`. Each line of
  `results/<run>/flights.jsonl` tells how a flight ended, its score, whether it was live, its simulated seconds
  per real second and the slowest reply.

OSG records of this mode: `flight4` (cell, action, progress, situation; reflexes and similar situations are rebuilt
from them), `forecast_error`, `action2`,
`lesson`, `calculations` (eight results per record). Proofs are stored for the burn points only; every Compute
call is in the run log.

The sections below describe the earlier planner mode, except Replay, Full log and the restart rules.

## Flight behaviour
- The controller uses control surfaces only in forward flight (angle of attack and slip under 15°). In a vertical climb they pitch the nose up harder than the RCS can hold.
- The stick also works on the ground during a take-off roll.
- `hold_altitude` keeps the altitude where the stage starts. `prograde` and `retrograde` roll the ship 90°, so the hover engine then pushes sideways.
- A stage that does not move on the ground for 20 s ends.

## Calculated climbs and the final burn

**Climb target and final burn.** A climb aims at an apoapsis of 201 km plus the most the air took off it
after engine cut in the latest flights, plus 5 km (read from OSG). Every powered stage ends when the
apoapsis passes 990 km. The last burn does not start with the apoapsis below 200 km: the apoapsis is raised
first, the ship coasts to it, then burns. There is no air pressure warning.

**From the pad** the calculated climbs come first. When at least one is forecast to reach orbit, System 1
(Laya) picks one and System 0 flies it at once, without waiting for a model plan; stored plans are not
rechecked then. The commander reviews the climb in the background while it flies, and its advice is read at
the next replan. A climb that was already flown is not offered again. If no climb reaches orbit, planning
goes as before: stored plans, then the commander. `hold_altitude` cannot take off, and the commander's
instructions say so.
Before the commander plans, a grid of 90 pitch profiles is run through the forecast. Up to three that reach orbit are offered as blocks; the commander chooses, changes or ignores them. A plan that climbs far enough but lacks the last burn gets a calculated coast and prograde burn. These are forecasts; only the simulator decides.

## Replay
Each attempt is recorded with the simulator's flight recorder; training mode keeps the last twelve best and orbit flights. Unpack `results/run-<id>/replay.tar.gz`,
copy its `Flights` and `Scenarios` folders into the simulator folder and start a scenario under
`Playback`.

## Calculations (OSG Compute)

All agents use one shared OSG Compute server (`osg_interval`, exact rationals, `crew/calc.py`). Every result is stored in OSG Multi, for this run, later runs and other agent setups.

- Choosing a plan: for every value choice of a plan, the agents calculate where the forecast ends: apoapsis, finishing burn, fuel left. This decides which choice flies.
- Before a plan: the navigator calculates from the live instruments, the historian what earlier flights still lacked; the commander gets both.
- In flight: when a short finishing burn is due, the crew gets a warning with its size.

- Physics check of flown data: the engineer checks each telemetry step (`osg_cert_check`, `plausibility_step`, `crew/physics.py`). Steps that gravity and the engines do not explain show where the air still acts, and how strongly.

The forecast that produces each end state is plain Python (`crew/predict.py`). Compute evaluates formulas and checks flown steps; it has no flight simulator.

## Full log

Every run writes `calls-*.jsonl.gz` to its results folder: each call of System 0, 1 and 2, OSG Multi and OSG Compute with complete input and output, in order. Telemetry samples are in `samples.jsonl.tar.gz`; the log records their count.

## Controls
The agents have the controls of a player (throttles, attitude, translation thrusters, autopilot modes) and the Surface and Orbit instrument readings. Camera views are not given: the language models read text only.

## System 0, 1 and 2
| Layer | Implementation |
|---|---|
| System 0 | The simulator plugin executes one policy at a time, every physics step: pitch ramp, heading, main and hover throttle, until an end condition, a limit or a heartbeat. It adds no forces and computes no trajectory |
| System 1 | Laya Multilingual selects what each agent looks up in OSG, chooses between refining a stored plan and escalating, and decides what to do when a stage ends unexpectedly |
| System 2 | Granite 4.2 3B with low-effort thinking. The commander-pilot writes a whole flight plan, with ranges for values it is unsure of |
| Calculations | `predict.py` forecasts every value choice inside the commander's ranges; the four OSG Compute servers bound the altitude of the chosen forecast; drag is recalibrated from steady flight only |
| OSG Multi | Full simulator manual, flight manual, telemetry, plans, policies with dependencies, predictions, flights, calibration, lessons |

Navigator, engineer and historian are lookups and calculations on OSG, not separate thinkers. One
of them gets a Granite call only when the commander's plan misses orbit in the forecast.

The forecast is a simplified model (point mass, round Earth, the ship's own wing curves). It chooses
values only inside the ranges the commander gave. It is stored as a prediction, never as evidence:
only the simulator decides what happened. A warning in mid-air brings a new plan; while waiting, the
interrupted stage keeps flying.

The simulation is held while the crew decides. Each command answers one numbered observation, and
a stale reply is ignored.

The flight restarts, keeping all OSG knowledge, when the ship: stays tilted over 60° on the ground
for 10 s; hits the ground faster than 10 m/s; lands again after 60 s; runs out of fuel out of
orbit; or goes above 1000 km.

## Files
| File | What it is |
|---|---|
| `plugin/` | OrbitCrew simulator plugin (C++) |
| `orbit.scn` | Launch scenario |
| `crew/crew.py` | System 1 and 2 crew |
| `flight-manual.md` | How to fly: excerpts of the simulator user manual and ShuttlePB data, stored in OSG and read by every agent |
| `crew/predict.py` | Flight forecast |
| `simulator-manual.md` | Full simulator user manual as text (MIT), stored in OSG and searched by section |
| `knowledge.json` | Vehicle facts and measurements given to the crew through OSG |
| `crew/osg_bridge.mjs` | Bridge to OSG Multi |
| `setup-sim.ps1` | Fetches simulator v0.1.6a and builds the plugin |
| `smoke.ps1`, `smoke.py` | Scripted simulator check, no agents (workflow `orbit-smoke`) |
| `run.ps1` | Crew run (workflow `orbit-run`) |

## OSG runtimes and data
| Folder | What it is |
|---|---|
| `runtime/multi` | OSG Multi 0.4.0-compute.15 (Apache-2.0) |
| `runtime/compute` | OSG Compute 0.4.0-compute.17 (Apache-2.0) |
| `data` | OSG stores carried from run to run: knowledge, policies, evidence, lessons, telemetry, compute registries |
| `results/<run>` | Summary, crew log, telemetry and simulator log of each crew run |

## Crew run
Workflow `orbit-run` runs on manual dispatch, or when `runtime/`, `trigger` or the workflow
changes on branch `orbit-test`. A push takes the length from the `trigger` file ("NN minutes", default 335), stopping at orbit, with the OSG data kept between restarts and runs.

## Knowledge for later runs and other setups

The OSG store is committed to `data/` after every run. During a flight, the commander gets from it: what any earlier flight did in a similar situation, the lessons OSG retrieves for the problem, and the best plans of all runs. The forecast uses the measured drag and lift.

The `guide` record lists every kind, what it answers and when to use it.

| Record | Content |
|---|---|
| `guide` | how and why to retrieve the rest |
| `debrief` | per run: outcome, best plan, how flights ended, speed |
| `savepoint`, `flight_tree` | pilot mode: the ship's state at each question, and which choices were tried from it |
| `outcome`, `branch` | pilot mode: how each choice and each flight path ended |
| `evidence` | each flown stage: command, state before and after, outcome |
| `skill` | tested blocks: a stage that reached its limit in the simulator, with start state, gain and failure count. The commander flies one again with `{"use": id}` |
| `revision` | for every revised plan: what failed, why, what changed, and what came of it |
| `plan`, `flight`, `lesson`, `rejected` | flight plans, what each reached, what failed, what the forecast ruled out |
| `reasoning`, `note`, `finding` | the commander's reasoning, specialists' objections and lookups |
| `air_steady` | drag and lift the simulator reported in steady flight against the forecast model, per 5 km band |
| `candidates` | climbs calculated to reach orbit from a state |
| `calculation` | exact finishing burn from a state (altitude, climb, eastward speed, mass, fuel) |
| `knowledge`, `manual`, `handbook` | vehicle facts and how to fly |
| `physics`, `prediction`, `policy` | air force seen, forecasts, commands |
| compute runs `orbit-*` | OSG Compute receipts, verified again by OSG Multi on import |
| telemetry streams | full flown trajectories |

The commander's prompt says why to use this memory and receives the relevant records; System 1 picks what each specialist looks up.

Another setup reads them with `node crew/osg_bridge.mjs <osg-multi dir> data/multi` (one JSON request per line, e.g. `{"op":"notes","kind":"air_steady","limit":1}`). Compute runs are read with OSG Multi's `verifyRuns`, `exportRun` and `findExactReceipts`, with `openAssets("data/multi")`.

## Stored data set aside
`data-faulty-runs/` holds the OSG store of the runs flown before 2026-12-31, while the harness had control,
forecast and planning faults. It is not loaded. `data/` started empty again with the run of 2026-12-31.

## Starting from nothing

With `empty records` in the trigger file a run starts with nothing stored. It keeps what it learns in
`results/run-<id>/data`, and `data/` stays as it is.

## Moon crossing (`crew/depart.py`)

Each flight starts in a 250 km circular orbit in the Moon's orbital plane (500 kg fuel). Goal: orbit of the Moon with
the low side over 50 km and the peak under 1000 km, still there one revolution later, five times in a row.

| Layer | What it does |
|---|---|
| System 0 | Plugin and code: wait, turn with the autopilot, check that the nose is within 5° of the burn's direction (OSG Compute), burn, cut off. No check, no burn |
| System 1 | Laya: sees the instruments, what coasting leads to and what OSG holds, and chooses the action (coast, departure, correction, braking, trim). It learns from what each choice gained (no change teaches nothing), after every flight, and a successful flight credits the choices on the way. A flight cut off by the end of the run is saved as unfinished, and what failed in the same situation is not tried again. Then it searches the burn. A remembered burn that reaches the goal goes to System 0 at once (only the time to turn the ship); otherwise near misses from the most alike situations, then small changes, with 15 minutes to think |
| System 2 | Granite: only when nothing is known, the search brings no gain, or System 1 asks. It stores its findings in OSG Multi (`remember`, marked as its hypothesis) and may publish checked calculations in OSG Compute |

**Radio:** the three systems talk over OSG Multi's agent messaging, each in its own name. System 1 asks System 2 for a
burn and System 2 answers; System 1 orders a burn, System 0 acknowledges it, flies what it read and reports what the
instruments showed (or that the start was missed). Replies are linked to what they answer. Every message is kept, and
System 2 can replay earlier runs' talk. System 0's engine timing and steering stay direct.

**System 1 checks System 2:** every burn Granite answers with, and every burn it claims in a finding, is rehearsed in
OSG Compute, and the verdict (confirmed, confirmed without braking, refuted or unchecked) is sent back over the radio
and stored with the finding. Only the burn is checked: the rest of a finding's text stays an unchecked hypothesis.

**What OSG does:** OSG Compute (`osg_mission`, Compute.22) rehearses each burn (start time, burn, result), forecasts,
scores and lists the next burns to try. OSG Multi holds the rules, including how each kind of burn is started and judged and how a flight can end
in failure. System 1 reads the lessons GraphRAG finds. The harness keeps the search, the flight steps and the commands
to the ship.

**Time:** the simulator runs on while System 1 thinks (timed command, engines cut at its end) and is held while
System 2 thinks. Meanwhile System 1 goes on rehearsing on three OSG Compute servers that share one store. While the ship
coasts, System 1 rehearses the burns that can be chosen when the coast ends.

**OSG is the memory:** rules, scoring, instructions and every document (this one, the flight manual, the simulator
manual) are linked records in OSG Multi, read with GraphRAG: by words, by meaning (embeddings) and along the links.
Rules come from `crew/rules.json`; a higher `version` replaces them.

**Learning:** every choice and its gain, every rehearsal (failed searches too), every flown burn, each flight's lesson
and path, and the time each flight took go into OSG Multi. Code writes what happened; Granite adds its findings as hypotheses. System 1's training
examples are in OSG Multi too; only its trained layers stay a file.

**Starting it** (words in `shuttlepb-orbit/trigger`): `moon` runs it; `NN minutes` sets the length; `empty records`
starts with no flight experience (only a change to this file, or a manual start, begins a run; runs wait for each other); `learned only` turns off Granite and the blind search over untried burns, so System 1
flies what OSG already holds and adapts it with small changes. Records are kept in `shuttlepb-orbit/moon-data`.
`summary.json` of each run holds `learned_only`, `memory_at_start` and `flight_times`.

**Proof of learning:** run `moon learned only` and `moon learned only empty records`. The two differ only in memory
(instructions and manuals are in both). With empty memory there is nothing to adapt, so the ship can only coast.

**Not the crew's choice:** placing the ship at the start, and time acceleration. Rehearsed burns use the main engine
only. The sign of "normal" in the forecast has not been checked against the simulator yet (`smoke.py` checks it).
