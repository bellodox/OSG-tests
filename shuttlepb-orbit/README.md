# ShuttlePB: pad to 200 km orbit with a four-agent crew

One Metaverse Simulator, one unmodified ShuttlePB with full fuel at Cape Canaveral. Goal:
periapsis of at least 200 km with engines off, within 6 hours of wall-clock time.

**Status: in development. No orbit flight has been achieved.**

## System 0, 1 and 2
| Layer | Implementation |
|---|---|
| System 0 | The simulator plugin executes one policy at a time, every physics step: pitch ramp, heading, main and hover throttle, until an end condition, a limit or a heartbeat. It adds no forces and computes no trajectory |
| System 1 | Laya Multilingual selects what to look up in OSG, picks among the policies whose preconditions hold, and escalates what is new |
| System 2 | Granite 4.2 3B with thinking on, called only on escalation: navigator, engineer and historian advise in parallel, the commander-pilot creates a new policy |
| OSG | Multi holds telemetry, events, notes, policy records (preconditions, limits, dependencies, evidence, status) and lessons. Each agent has its own OSG Compute server for calculations |

Host rules are exact and use no model: preconditions, "a policy whose last flight ended in a
restart is not offered again", and "periapsis 200 km reached: engines off". Only two primitive
policies are seeded (lift off, coast); System 2 has to create the ascent.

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
changes on branch `orbit-test`. The short run uses 30 crew minutes.
