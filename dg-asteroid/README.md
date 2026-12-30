# DeltaGlider nose impact on an asteroid surface (OpenCourant on GitHub Actions)

Question: do two identical runs on two machines give the same numbers? If yes, any peer can re-check a result.

- Model: closed shell built around the DeltaGlider render mesh (`scripts/make_model.py`), 17,856 triangles,
  11,000 kg smeared into aluminium 2024-T3. It is not a structural model of the vessel.
- Asteroid: fixed rigid wall, friction 0.3, no gravity. Speeds 5 and 50 m/s, 0.2 s, one frame per 1 ms.
- Solver: the published OpenCourant image, pinned by digest, `/PARITH/ON`, no mass scaling.
  Shells that collapse below a 2e-7 s time step are deleted (`/DT/SH3N/DEL`).
- Two identical legs per speed (ubuntu-24.04, x86-64, 1 MPI process), each on its own runner.
- Hashes cover the converted numbers, sorted by node and element number, compared exactly.
- Run: Actions, "DeltaGlider asteroid impact", or push to branch `opencourant-dg-asteroid`.

## OSG records

`osg/record.py` records one case in an OSG Compute 0.4.0-compute.17 proof ledger, outside Actions (the runtime
is not in this repository): `record.py <tools/compute-runtime> <case> <leg1 dir> <leg2 dir> <out>`.
Results in `osg/results/` come from the identical legs of Actions run 52758749535 (ubuntu-24.04, 1 process).

Per 1 ms window: glider centre of mass and its foot point on the wall as `trajectory_segment`s,
`plausibility_step` (free flight, no gravity, tolerance 1e-3 m/s and m) and `segment_separation`
(nose length), then an `interaction_bubble` closed `collided`. Ledger `verify` and `recheck-facts` pass.

| | 5 m/s | 50 m/s |
|---|---|---|
| Windows | 199 | 200 |
| Rejected as free flight (contact) | 40 (10 to 50 ms) | 200 (all) |
| Nose reaches the wall | 9 to 10 ms window | 0 to 1 ms window |

Limits: nodal masses are area-lumped here, not read from the solver. The certificates cover the recorded
numbers, not the solver. The bubble outcome `collided` is the recorder's attestation. The Actions provenance
attestation does not cover these records.

`osg/multi.mjs` then records the same states in an OSG Multi 0.4.0-compute.15 `WorldGraph` and the two legs and
their comparison in a `ParticipationGraph`; after a cold reopen all 802 states equal the ledger states.

Source mesh: `model/deltaglider_ns.msh` from SpaceXpanse/Metaverse 3264a944, MIT (`model/LICENSE.Metaverse`).
OpenCourant is AGPL-3.0; it is used unmodified as a container image.
