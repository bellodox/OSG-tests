# ShuttlePB: pad to 200 km orbit with a four-agent crew

One Metaverse Simulator, one unmodified ShuttlePB with full fuel at Cape Canaveral. Goal:
periapsis of at least 200 km with engines off, within 6 hours of wall-clock time.

**Status: in development. No orbit flight has been achieved.**

## Crew
A commander who also pilots, plus navigator, engineer and historian. System 1 is Laya
Multilingual, System 2 is Granite 4.2 3B (llama.cpp). All four use OSG: shared notes, lessons and
telemetry in OSG Multi, calculations in OSG Compute.

## How it flies
The plugin holds the commander's pitch, heading, throttle and cut-off with the ship's own
thrusters. It adds no forces and computes no trajectory. The simulation is held while the crew
decides.

The flight restarts, keeping all OSG knowledge, when the ship: stays tilted over 60° on the ground
for 10 s; hits the ground faster than 10 m/s; lands again after 60 s; runs out of fuel out of
orbit; or goes above 1000 km.

## Files
| File | What it is |
|---|---|
| `plugin/` | OrbitCrew simulator plugin (C++) |
| `orbit.scn` | Launch scenario |
| `crew/crew.py` | Crew loop |
| `crew/osg_bridge.mjs` | Bridge to OSG Multi |
| `setup-sim.ps1` | Fetches simulator v0.1.6a and builds the plugin |
| `smoke.ps1`, `smoke.py` | Scripted simulator check, no agents (workflow `orbit-smoke`) |
| `run.ps1` | Crew run (workflow `orbit-run`) |

## OSG runtimes and data
| Folder | What it is |
|---|---|
| `runtime/multi` | OSG Multi 0.4.0-compute.15 (Apache-2.0) |
| `runtime/compute` | OSG Compute 0.4.0-compute.17 (Apache-2.0) |
| `data` | OSG stores carried from run to run: notes, lessons, telemetry, compute registries |
| `results/<run>` | Summary, crew log, telemetry and simulator log of each crew run |

## Crew run
Workflow `orbit-run` runs on manual dispatch, or when `runtime/`, `trigger` or the workflow
changes on branch `orbit-test`. The short run uses 20 crew minutes with Granite thinking off.
