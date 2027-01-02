# OSG Compute Tools v0.4.0 — family computation engine

**Compute.20:** `osg_mission` also does the crew's other sums: `place`, `period`, `features`, `mean`; `forecast` returns the distance to the target.

**Compute.19:** `osg_mission` on top of `osg_flight` (Compute.18): score values against goal bands, forecast with an optional burn, rehearse one burn, list the untried changes to a burn or an even spread. Floating point, not an exact proof.

**Compute.15:** [publication recovery and independent verification](../../docs/COMPUTE15.md).

**Compute.14:** [native synchronization and atomic batch publication](../../docs/COMPUTE14.md).

**Compute.13:** [messaging and discovery swarm validation](../../docs/COMPUTE13.md). Use the matching Multi build. The original discovery harness and integrated journal/messaging benchmark are in `benchmarks/`.

**Current Compute.9 guide:** [proof ledger, certificate checks and Lean scan](../../docs/compute9/README.md); settings `OSG_LEAN_ROOTS` and `OSG_PROOF_LEDGER`.

**Current Compute.7 guide:** [complete documentation and agent instructions](../../docs/compute7/README.md).


**Compute.7 experimental:** [local batch coordination, incremental transport, verification and instructions](../../docs/COMPUTE7.md).

Compute.6 extensions and security boundaries are documented in [../../docs/COMPUTE6.md](../../docs/COMPUTE6.md).
Embedded in the 0.4.0-compute.5 source checkout; see [native integration](../../docs/COMPUTE-INTEGRATION.md). An executable extension of the v0.1.0 active MCP service, focused on an AI's repeated investigation of related mathematical problems. Compile and retain families, lift repeated angle edits into parameter axes, reuse compatible checkpoints and resolve only relevant observables. The engine is classical mathematics, not a general quantum simulator, quantum computer or cryptanalytic system.

## Start here

Python 3.10+ and NumPy (tested with Python 3.13.5, NumPy 2.3.5); Node.js 22+ for the independent exact verifier. No API credentials, LLM or network access required for stdio. NumPy is BSD-3-Clause; no third-party research code is bundled. The original v0.1 exact operations, registry format, proof bundle version, and eight MCP tool names remain supported. New numerical family records require v0.2; do not open a mixed v0.2 registry with v0.1. Back up the database and sibling `.assets` directory together. Never point the compute service at a native OSG database.

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python examples/family_demo.py --out my-family-run
python examples/demo.py --out my-exact-run
```

The demos require new output directories. `run-family/` contains the archived measured calls, summary and exact proof from the earlier standalone benchmark; run the demo to regenerate its registry and numerical arrays. `run-final/` contains historical v0.1 result summaries, not a new benchmark. Use a fresh registry for ordinary work. The exact JS checker (`node verify.mjs run-family/clustered.proof.json`) is independent of the Python dense matrix planner. Its exact polynomial quotient method also groups related indices. It accepts up to 2,048 claims (v0.1 accepted 64). The original optional `verify.mjs --native-import` disposable exact-bundle experiment is retained for historical compatibility. Prefer the native proof/capability journal workflow in the integration guide.

### Connect an AI client

Use `mcp.example.json` as a client-specific stdio configuration template; replace the absolute paths. Start the server explicitly with `--allow-publish` only for an authorized local writer. All calculations are available without publication; a new reusable capability must be explicitly published before later ID-based resolution. A model may use an existing retained family without publication. No automatic OSG Cloud writes.

```sh
python client.py --store my-compute.sqlite --list
python client.py --store my-compute.sqlite --allow-publish --tool osg_transform --input examples/family.json
```

The HTTP transport is a separate, optional, local authenticated MCP endpoint:

```sh
# Generate strong, distinct credentials and set them in the operator's environment.
# Do not put real tokens into source files, command history or shared configs.
python http_mcp.py --store my-compute.sqlite --port 8766
```

`OSG_COMPUTE_READ_TOKEN` is required (at least 32 bytes). `OSG_COMPUTE_PUBLISH_TOKEN` is optional and must be distinct. The gateway binds only to `127.0.0.1`, validates Host/Origin, authenticates every request, binds sessions to the read or publish scope, accepts bounded JSON POST and supports initialization, tools/list, tools/call, ping and session deletion. GET returns 405 (no SSE stream). This is a tested legacy 2025-11-25/2025-06-18 JSON-only Streamable HTTP subset with **static local bearer authentication**, not an OAuth resource server or production remote MCP implementation. No public exposure, automatic remote deployment, official SDK conformance or live ChatGPT connector registration has been performed. See `CLOUD-INTEGRATION.md`.

## Family-level tool contract

All calls use structured JSON. `tools/list` provides strict input schemas. Tool errors return `ok:false`. `status:partial` is a bounded attempt, not a proof of impossibility. For exact capabilities `status:verified` refers to typed mathematical semantics. For rotation families the service returns `numeric_result`, `numerically_checked`, or `retained_numeric_family`, with `verified:false`/`exact_proof:false` where appropriate. A sampled numerical check is not an interval certificate, universal proof, or validation of a natural-language interpretation.

| Tool | v0.2 behavior |
|---|---|
| `osg_compute` | Original exact modular sequence and finite-program relation. |
| `osg_discover` | Original exact recurrence discovery and bounded five-bit program synthesis; indexed composition and parity checks. |
| `osg_transform` | Existing transition/recurrence plus `family_auto`, `family_symbolic`, `family_factorized`, `family_direct`. Optional `lift`, `revisions`, `base_capability_id`, `expected_queries`, `reuse`. |
| `osg_compose` | Original verified finite-program composition. |
| `osg_resolve` | Exact index/input or numeric angle point and selected diagonal observables. |
| `osg_explore` | Up to 2,048 ordered recurrence/program queries, explicit angle points, compact Cartesian grid, or finite hypothesis `probe_plan`. |
| `osg_compute_publish` | Explicitly publish a previously verified exact capability bundle at the caller-reviewed HEAD; retry CAS without re-running discovery. |
| `osg_compute_verify` | Exact bundle/capability or independent direct check of a numeric receipt (one target). For a stored family, verifies its assets and four sample points, not all angles. |
| `osg_compute_inventory` | Original status/list/get/audit plus revision-pinned typed-model/program-table search. See [verified convergence](../../docs/COMPUTE-CONVERGENCE.md). |
| `osg_cert_check`, `osg_lean_graph`, `osg_proof_ledger` | Compute.9: certificate re-check, lexical Lean scan, proof ledger. See [docs/COMPUTE9.md](../../docs/COMPUTE9.md). The table above lists the original tools. |

Optional `budget:{max_work,max_ms}`: default 5,000,000 instrumented work units and 3,000 ms; maxima 30,000,000 and 10,000 ms. Work counts reflect operation-specific proxies (matrix products, state elements, coefficient contractions, lookup, proof checking etc.), not comparable FLOPs, tokens, energy or hard resource limits. Deadlines are cooperative, and I/O/serialization are not charged as mathematical work. Hard process isolation is required for untrusted multi-tenant deployment. `osg_explore` returns `complete`, `resolved`, `next_offset`, and `workload_id`. Resume with the identical immutable capability, query array/grid, strategy/method and return mode, passing both the offset and workload ID. Legacy raw offsets remain supported. Direct execution plans an original-order prefix that fits the budget; symbolic scans try a whole batch for maximum sharing and can return no progress if it is too large. Increase budget or split such a workload. A partial extrema response describes only its returned points.

### 1. Exact recurrence families

Use existing `osg_transform` to publish a recurrence, then call:

```json
{"capability_id":"<stored ID>","queries":[{"index":"100000000000000000000"},{"index":"100000000000000000001"},{"index":"100000000000000000002"},{"index":"100000000000000000003"}],"strategy":"auto"}
```

`auto` chooses Bostan-Mori, cached matrix powers with shared forward windows, or the smaller polynomial quotient ladder. It deduplicates exact indices, clusters nearby indices when forward stepping is cheaper, retains original order, and avoids unsafe int64 arithmetic using a proven dot-product bound. Arbitrary-precision polynomial arithmetic is used for larger moduli when required. Process-local ladders have bounded memory; the certified recurrence persists across process restarts. `legacy` is the original independent Bostan-Mori path; `independent` uses cached matrix powers without grouping where safe; `joint` requests shared windows. A scalar result is modulo a prime. Exact proof bundles can be verified without trusting the output digest alone.

### 2. Compile a circuit family

The typed model starts from the all-zero product state, supports real RY, controlled-X and controlled-Z gates, and diagonal Pauli-Z-product expectations. All angles are **integer microradians** (radians × 1,000,000) within ±100 radians. Qubit 0 is the least-significant state index bit. Observable mask 0 is identity. Axis order is explicit and retained in responses. No arbitrary Python, QASM, complex gates, noise channels, cryptographic inputs, hardware sampling or arbitrary initial states.

```json
{"model":{"kind":"rotation_family","qubits":2,"axes":["theta","phi"],"gates":[{"op":"ry","target":0,"axis":"theta"},{"op":"ry","target":1,"axis":"phi"}],"masks":[1,2,3]},"representation":"family_auto","expected_queries":1024,"publish":true,"expected_head":"ROOT"}
```

Use the actual HEAD from `osg_compute_inventory(action=status)` before publication. `family_auto` compares conservative work estimates and representation caps. `family_symbolic` propagates a homogeneous polynomial-valued state based on RY = cos(a/2) I + sin(a/2) J, then projects to response coefficients. Full state-basis retention enables new observables without propagating again. `family_factorized` computes separate backward light cones, renumbers only relevant qubits, and compiles each observable's local response. Its new-observable fallback computes a direct reduced cone; it does not pretend to have a retained full state. `family_direct` stores the fixed-prefix checkpoint and propagates only requested points. Full and factorized symbolic caps are applied before expansion (128 coefficient vectors, 524,288 state elements, 8 MiB per asset). Maximum 12 qubits, 12 axes, 256 gates, 16 masks, 2,048 points and 16,384 returned scalar values per ordinary request. An internal finite-probe workload has its own bounds. The automatic selector is an estimate, not guaranteed optimal.

### 3. Repeated changes become dimensions

Supply `revisions` to `osg_transform`, together with the original model and `representation`. The service discovers the union of actually changed fixed RY positions and adds deterministic `edit_N` axes. The response includes `lifted_positions` and `revision_assignments_urad`. An omitted patch position keeps its original fixed value. Alternatively use explicit `lift:[{"gate":3,"axis":"gamma"}]`. Gate positions are zero-based. The current implementation lifts **fixed angle edits**, not arbitrary gate insertions/deletions or topology changes. Other structural revisions can be submitted as a new model with `base_capability_id`; only identical prefixes can be reused. Explicit revision lineage is checked against the parent manifest and semantic gate-prefix hash. Compatible old basis axes are aligned to new axes, with new unused dimensions of size one. Retain up to 32 selected checkpoints, within 8 MiB total. Changed gates invalidate downstream work. This is prefix reuse, not general bidirectional tensor-network contraction reuse.

### 4. Resolve many related angles without resimulation

```json
{"capability_id":"<stored family ID>","grid":[{"axis":"theta","values":[0,1000000,2000000]},{"axis":"phi","values":[0,500000]}],"masks":[1,2],"return_mode":"values"}
```

Or supply `points:[[0,0],[1000000,500000]]`. The grid specifies every axis once; expansion follows manifest axis order. Backward dependencies remove irrelevant parameters; assignments are deduplicated per observable. For a full symbolic family, previously unused observables are projected from the retained basis and cached in process memory. To force direct simulation for comparison, use `method:"direct"`. `return_mode:"extrema"` returns extrema and corresponding sampled points without the large result array; these are finite-grid extrema, not a continuous global optimum. Its digest is not a retrievable stored receipt. To independently check numeric values, submit the returned `numeric_receipt` to `osg_compute_verify`; verification cost grows with points and can require smaller batches. The checker recomputes from the embedded typed model using a different direct gate evaluator. Numeric receipt capability ID is a provenance label, not authentication of a stored manifest. Exact bundle verification is separate.

### 5. Find the minimum information path

For a family with two unknown angle axes and four finite candidate assignments, ask which scalar observations distinguish them under a stated error envelope:

```json
{"capability_id":"<stored family ID>","probe_plan":{"unknown_axes":["theta","phi"],"hypotheses":[[0,0],[0,2000000],[1000000,0],[1000000,2000000]],"probe_points":[[]],"masks":[1,2],"noise_ppb":1000}}
```

`hypotheses` lists values in `unknown_axes` order. `probe_points` supplies all remaining axes in manifest order (one empty row when all axes unknown). A scalar probe identifies one point and mask. The service constructs predicted outputs, then uses interval separation to find a minimum fixed separating set if size one or two suffices, otherwise computes a greedy upper bound and a valid pair-coverage lower bound. If bounds meet, minimality is established for that finite fixed probe set under the assumptions. Unseparable hypotheses are reported explicitly. The adaptive next probe minimizes worst remaining overlap among allowed probes; it is not a proof of optimal adaptive strategy. Add `observations:[{"probe":0,"value_ppb":540302306}]` to the same `probe_plan` to continue. Noise and optional `model_margin_ppb` specify an assumed combined absolute error radius in parts per billion; include numerical/measurement quantization in that assumption. The planner is conditional on the supplied envelope, not a rigorous floating-point enclosure. It caches the predicted output table in a bounded in-process LRU so later observations do not re-evaluate the family. The compiled mathematical family survives restart; derived probe cache is rebuilt if needed.

## Persistence and verification

A single local SQLite capability registry remains the versioned identity/dependency authority for this prototype. Family manifests share its append-only head and indexed semantic lookup. Binary little-endian float64 assets use SHA-256 content addresses, validated length/shape/digest and finite values, no pickle or caller-chosen filesystem paths. The sibling `<store>.assets/` directory is required. Publication is explicit, content-addressed and compare-and-swap protected; writes are staged before publication. CAS failures do not persist staged assets. A crash between asset fsync and SQLite commit can leave an orphan, never a partial manifest. Capacity is 512 capabilities and 256 MiB family asset files. No automatic garbage collection or remote asset upload. Back up together, and run `audit` after recovery. The audit checks exact proof semantics and numeric manifests/asset hashes; it does not prove numerical correctness everywhere. Ordinary reads check manifest/lineage and the hashes of used assets. Previously checked process-local projections and predictions can be reused without rereading every checkpoint. No semantic trust is derived solely from hashes.

`context_refs` retains up to eight caller-supplied OSG domain/revision/entity labels on newly compiled capabilities; those are not authenticated or authorization. The live OSG Cloud was consulted for architectural continuity; no domain mutations or production changes are made by this package. The local registry is an execution checkout, not a second production OSG graph. Explicit `native_bridge.py publish` / `checkout` connect retained capabilities to the native run mechanism. Native GraphPort tests passed; the actual LanceDB/CLI adapter remains to be tested. The retained original `LEGACY-v0.1.md` explains the unchanged finite-program and exact scalar interfaces in more detail.

## Evaluation and limitations

See `run-family/summary.json`, `run-family/calls.json`, and `test-results-v0.2.txt` for the actual measurements and validation. The benchmark compares shared exact windows to cached independent calculations, factorized and full symbolic responses to prefix-cached direct simulation, and a twelve-axis separable control to direct execution and analytical cosines. It also checks held-out edit pairs, new observables, a large entangled dependency cone that correctly falls back to direct execution, conditional minimum-probe selection, restart reuse, and compact extrema output. Timings include local MCP request/response overhead and registry reads, exclude process startup, live cloud retrieval, LLM inference and external checking unless reported explicitly. Warm comparisons exclude compilation; report cold compilation separately. All circuit values are numerical cross-checks, with independent direct checker samples; exact recurrence residues are independently verified exhaustively for the requested 1,024 indices. No quantum hardware comparison, general quantum advantage, native OSG performance, live LLM A/B or novel general mathematical law discovery established. A well-specialized classical method (e.g. direct cosine evaluation for the separable example) can be faster. The gain demonstrated here is workload-aware reuse and selective resolution, not uniquely a graph database speedup.

## Compute.18 addition: `osg_flight`

Flies one vessel under the gravity of up to eight point masses, with an optional engine burn, and reports the closest
pass and the orbit round a watched body. The motion is integrated as a power series (Taylor method) in floating point.
The result carries a SHA-256 receipt of input and output; it is not an exact proof and is not a simulator result.

## Compute.5 additions

See [Compute.5 implementation and verification](../../docs/COMPUTE5.md) for active exact fields, rational enclosures, proof tasks, selective Mathlib metadata, and the external checker boundary.
