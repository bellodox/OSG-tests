# DeltaGlider asteroid impact inside Metaverse Simulator

The OpenCourant crash from `../dg-asteroid` replayed inside SpaceXpanse Metaverse v0.1.6a (x64 release),
on a GitHub Windows runner without a GPU (no pictures). No solver reruns: it uses the artifacts of run
52758749535. Simulator run that produced the results below: 52770577195.

GL-01 (DeltaGlider) and AST-01 (ShuttlePB, marks the asteroid face) orbit the Moon together. The simulator
integrates the 1 s approach itself; then `CrashReplay.cpp` sets the glider to each 1 ms solver frame and
bends its mesh. After the crash it disables thrusters and the docking port where the hull moved permanently
by more than 0.5 m (a rule chosen for this test, not a component failure model) and test-fires them.

| | 5 m/s | 50 m/s |
|---|---|---|
| Approach error at first touch | 0.006 mm | 0.017 mm |
| Frames replayed | 200 / 200 | 201 / 201 |
| Simulator state vs solver frame, max | 0.001 mm | 0.015 mm |
| Mesh length at the end (18.72 m intact) | 18.70 m | 14.31 m |
| Thrusters disabled (of 21) / docking port | 0 / kept | 8 / removed |
| Test fire: disabled / healthy | - / 5000 N | 0 N / 2500 N |
| OSGSim bridge vs plugin log, max | 0.001 mm | < 0.001 mm |
| Native flight recorder samples | 2 | 2 |

The native recorder samples about every 2 s, so it cannot record a 0.2 s crash; the OSGSim bridge got
every step.

## OSG records (run locally, not in Actions)

`osg/record_sim.py` (OSG Compute 0.4.0-compute.17) certifies the last 100 ms of approach plus the crash:
all 100 approach windows are free flight and clear of the face; the rejected (contact) windows are the
same ones as in the solver ledger (40 at 5 m/s, 200 at 50 m/s). `osg/multi_sim.mjs` (OSG Multi
0.4.0-compute.15) adds the simulator run as epoch 1 of the same graph as the solver record (epoch 0);
after a cold reopen 802 glider and face states match between the two within 0.015 mm.
Neither runtime is part of this repository. Certificates cover the recorded numbers, not the physics.

## Watch it (not tested: the runner has no GPU)

Needed for the v0.1.6a release, which is a Debug build: the Visual Studio debug C++ runtime, `libcurl-d.dll`
(`vcpkg install curl:x64-windows`) next to `Modules\Server\SpaceXpanse.exe`, and the VC++ 2010 x64 runtime.
Take `CrashReplay.dll` and `replay/*.bin` from the run's `watch-package` artifact and `watch.cmd`,
`crash.scn` from this folder; copy the DLL to `Modules\Plugin`, then `watch.cmd <release folder> v050`.
