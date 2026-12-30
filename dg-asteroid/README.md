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

Not included: OSG Compute / Multi records (the Compute.15 package is not available to the workflow),
and the Windows simulator playback build. The mapping onto the render mesh is checked as numbers only.

Source mesh: `model/deltaglider_ns.msh` from SpaceXpanse/Metaverse 3264a944, MIT (`model/LICENSE.Metaverse`).
OpenCourant is AGPL-3.0; it is used unmodified as a container image.
