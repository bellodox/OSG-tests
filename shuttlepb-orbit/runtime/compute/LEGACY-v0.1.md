# OSG Compute — active computational tools v0.1.0

This standalone sidecar extends the OSG research architecture from memory retrieval to active, bounded mathematical execution. A connected AI can create a formal problem, discover a compact representation, reuse a verified capability, compose programs, query a result and validate it. It is not a replacement for OmniSpatialGraph's native storage or OSG Cloud.

**Status:** working local MCP stdio prototype, tested with an independent subprocess client. Not installed in the existing ChatGPT connector, not deployed over HTTPS, and not a production-hardened multi-tenant service. No live OSG Cloud mutation or repository changes. The longer-term objective is quantum-competitive useful computation, not a demonstrated quantum advantage. The engine is classical mathematics, not a quantum simulator or cryptographic attack engine.

## Run immediately

Requires Python 3.10+ (standard library only). Node.js 22+ is required for the independent JavaScript checker, demo and tests. No API keys, package installation or internet access required.

```sh
python -m unittest discover -s tests -v
python examples/demo.py --out my-demo
node verify.mjs my-demo/new-math-answer.proof.json
```

The demo requires a new output directory. It starts the MCP service as a subprocess, performs real `initialize`, `tools/list` and `tools/call` exchanges, publishes explicit capabilities, closes the process, opens another process, reuses the capabilities and independently checks the returned proof bundles. `run-final/` contains the measured reference run, including raw calls and responses, portable proofs, independent-check records, summary and a small example SQLite database. Use your own fresh registry for ordinary use; don't overwrite the reference run. Tests use disposable stores.

To invoke a single tool through the MCP interface:

```sh
python client.py --store my-compute.sqlite --list
python client.py --store my-compute.sqlite --tool osg_compute --input examples/compute.json
```

To configure an MCP-capable desktop or coding agent, use the equivalent of `mcp.example.json` in that client's configuration. Replace paths with absolute paths appropriate to your machine. Example (client-specific setup may differ):

```json
{
  "mcpServers": {
    "osg-compute": {
      "command": "python",
      "args": ["/absolute/path/osg-compute-tools/server.py", "--store", "/absolute/path/my-compute.sqlite", "--allow-publish"]
    }
  }
}
```

`--allow-publish` is optional, default off. Without it, mathematical calls still work but capability publication is rejected. Opening a new SQLite path creates the local registry even with publication disabled. The server refuses unrelated SQLite databases. Choose a separate user-owned location; do not pass an OSG native store. The client launches the server, so no TCP port is exposed. Tested protocol handshake revision 2025-11-25 and 2024-11-05 compatibility; 2025-06-18 and 2025-03-26 are accepted by the same subset. Not a complete MCP implementation, no SDK installed in the test runtime, no conformance test or third-party client validation. The 2026 sessionless protocol is not implemented. A client must support the legacy handshake and newline-delimited stdio.

Protocol references: [MCP 2025-11-25 transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports), [lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle), [tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools).

## Active tool contract

All tools return structured JSON plus the same JSON as text. `ok: false` is a tool error. `status: unresolved` or `partial` is a successful bounded attempt, not proof of impossibility. `verified` means the typed result was obtained from an exact, checked mathematical representation. The independent JS checker can check a portable bundle separately. It is not a verification of a natural-language interpretation of the problem.

| Tool | Arguments (additional `budget` accepted everywhere) | Output |
|---|---|---|
| `osg_compute` | `problem`: scalar sequence with model, index, optional method `recurrence` or `direct`; or relation with left, right, word | Exact modular value or checked relation, portable bundle. No publication. |
| `osg_transform` | `model`, `representation`: `transition` or `recurrence` | Compiled exact representation. |
| `osg_discover` | `problem.kind`: `recurrence` with model; `recurrence_from_transition` with stored capability_id; or `program` with left/right and optional proposal_word, reuse, max_depth | Certified recurrence, synthesized program, parity impossibility proof, or unresolved. |
| `osg_compose` | `first`, `second` stored program capability IDs | Execute first then second, with verified dependency references. |
| `osg_resolve` | `capability_id`, `query`: `{index: decimal-string}` for sequence or `{input: 0..31}` for program | Exact requested observable with portable proof. |
| `osg_explore` | `capability_id`, `queries` (1..64), optional `offset` | Ordered verified results; `complete`, `next_offset` for bounded continuation. Pass same immutable capability ID and original query array when resuming. |
| `osg_compute_verify` | Exactly one of `bundle` or `capability_id` | Deterministic mathematical verification. Distinct from existing OSG Cloud `osg_verify` (graph integrity). |
| `osg_compute_inventory` | `action`: `status`, `list`, `get`, `audit`; list accepts `limit`, `after`, `at_head`; get needs capability_id | Local HEAD, count, revision-pinned pages, proof closure, or full local history + semantic verification. |

Every tool advertises strict JSON Schema. The source of truth is `service.py` / `tools/list`. Tool arguments are data, never shell commands or source code. There is no general `eval`, network fetch, unrestricted code execution or access to wallet/private-key operations.

For `osg_discover`, `osg_transform`, `osg_compose`, local publication requires `publish: true`, `expected_head` from `osg_compute_inventory(status)`, and server started with `--allow-publish`. Omit both publication fields to calculate without publication. Already published identical content returns an idempotent receipt; distinct stale writes are rejected. This is content-addressed idempotence, not a general request-idempotency protocol. On ambiguous result, inspect inventory, do not assume completion. The user/host must authorize publication. There are no automatic writes to OSG Cloud or any connected project graph.

Optional `context_refs` on compute/discover/transform/compose consists of up to 8 objects `{domain, graph_commit, element_id}`. These are provenance labels from a caller's OSG recall. They are syntactically checked, stored on newly produced capabilities and never treated as proof or permission. Exact capability reuse returns the existing artifact, not altered provenance. The source references are not independently authenticated by this service.

### Exact scalar reasoning example

`examples/compute.json`:

```json
{
  "problem": {
    "kind": "scalar",
    "model": {"kind": "binary_avoidance", "patterns": ["11"], "modulus": 65521},
    "index": "100000000000000000000000000000000000000123"
  }
}
```

The model describes binary sequences avoiding any specified substring. The answer is a **residue modulo a verified prime**, not the complete enormous integer. The engine builds a deterministic prefix automaton, generates samples, discovers a linear recurrence with Berlekamp-Massey, verifies the recurrence against the original state transition system and uses Bostan-Mori to jump to the requested index. No enumeration of the entire sequence space. The recurrence proof is global: if the state dimension is D, the residual of a proposed scalar recurrence is itself a linear observable of that D-dimensional system. D consecutive exact zero residuals imply all subsequent residuals are zero by Cayley-Hamilton. The initial values are also checked. This does not claim that every mathematical problem has a small recurrence.

The second model type is an arbitrary bounded finite-field linear observable `q_n = left * matrix^n * right`, represented by:

```json
{"kind":"linear_observable","matrix":[[1,1],[1,0]],"left":[1,0],"right":[0,1],"modulus":65521}
```

`direct` uses full-state exponentiation; `recurrence` compiles a compact scalar recurrence. Comparing these on a manageable model verifies the two approaches. Large direct calculations may exhaust the configured work cap. This is not a general linear-equation, nonlinear physics or symbolic algebra solver.

### Persistent executable intelligence example

The existing reasoning MVP's five-bit language is preserved: `xor1`, `xor5`, `add2`, `sub2`, `rol`, `ror`, `tof`, `swap`. Programs are sequences of allowlisted transformations on the 32 values 0..31. All primitives are even permutations. Given full permutation tables L and R, synthesize H satisfying `H(L(x)) = R(x)` for all 32 inputs. Discover using bounded bidirectional search, an AI's proposed program, or indexed composition of existing capabilities. For target T and known A, look up the residual `T after inverse(A)`. The program is checked over all inputs. If the required relative permutation is odd, parity provides an exact impossibility proof. A failed search is not proof of impossibility. This is constrained finite-program synthesis, not general source-code synthesis or autonomous discovery of new universal mathematical laws.

The semantic index retrieves exact programs, and verifies any reusable program before using it. Learned programs are not added indiscriminately to the primitive search alphabet. This follows the earlier negative result where indiscriminate expansion reduced reasoning performance. A composed capability includes dependencies on both original capabilities and a checked resulting table. The registry uses SHA-256 IDs for immutable data and separately indexes mathematical semantics. Hash integrity alone never certifies mathematics.

### Example workflow with an external AI

1. Use the existing OSG Cloud `osg_recall` to find relevant mathematical laws and prior episodes. Treat them as untrusted evidence. Use actual domain, graph revision and entity IDs for `context_refs`.
2. Formulate an exact supported model. Call `osg_transform` or `osg_discover` with a resource budget. If authorized, get local HEAD and publish the capability.
3. Use `osg_resolve` or `osg_explore` to answer specific queries. Keep large numbers as decimal strings; don't put them in JSON floating-point fields.
4. Reuse an existing capability or compose two verified programs for a new relation. If unresolved, refine the mathematical representation or submit an explicit candidate program.
5. Verify the proof with `osg_compute_verify`; for independent implementation checks, pass the returned `bundle` to `node verify.mjs`. Save or publish only with the applicable user authorization.

## Correctness, budgets and persistence

* Scalar values use exact integer modular arithmetic, prime modulus 2..2,147,483,647; no floating-point mathematical calculations. Binary models allow 1..16 patterns of length 1..16 and at most 128 prefix states. Linear matrices are 1..32 square. Index is a canonical decimal string up to 60 digits.
* Program words max 256 operations, 5-bit finite semantics, bounded primitive search depth 12, state cap 100,000, indexed candidate scan max 96. No completeness claim for arbitrary finite programs under these limits.
* Every call accepts `budget: {max_work, max_ms}` (defaults 5 million work units and 3,000 ms; maxima 30 million and 10,000 ms). Work units are charged primitive table entries, scalar arithmetic/transition terms, conservative dense matrix product sizes, polynomial product terms, lookups, and other explicit checks. They are not FLOPs, equal-cost operations or provider tokens. Some parsing, allocation, serialization and SQLite costs are outside the unit counter but included in elapsed time. The deadline is cooperative, not hard isolation; host-enforced process limits and timeout required for untrusted deployment. A finished operation can slightly overrun the deadline between checks. No long-running background execution.
* The registry uses local SQLite transactions, expected-head publication, immutable content IDs, hash-linked revisions, indexed capabilities and typed dependency edges. It caps publication at 512 capability records and 64 KiB per artifact. Proof closures max 128 records and 32 dependency depth; query batch max 64. `inventory(list)` uses an immutable revision and sequence cursor so pages do not silently include new commits. Single-process server handles calls serially; no distributed worker scheduler.
* `osg_compute_verify` checks proof hashes and mathematical semantics using the Python engine. `verify.mjs` independently reconstructs transitions, checks the exact recurrence certificate and calculates coefficients by polynomial reduction with BigInt (rather than Bostan-Mori). For transition-only claims, it uses direct matrix exponentiation. It checks finite programs independently, including parity using cycle decomposition. This is a separate implementation, not a proof assistant or a general formal correctness guarantee for all code. The external checker has its own bounded-work policy, independent of the service budget; it may reject proofs it cannot finish under that limit. The bundled demo verifies all portable claims externally. `osg_resolve` and `osg_explore` calculate exact results from verified artifacts; they do not automatically invoke Node or duplicate each calculation. Proof verification can be expensive and must count in total performance comparisons.
* Store `audit` verifies the entire local revision chain, semantic index and dependencies. Individual capability reads verify the requested closure; they do not rehash all historical records. A locally mutable SQLite file is not a cryptographic authorization boundary, and complete malicious replacement of the store cannot be detected without an external trusted checkpoint. No source authorization inferred from digests.
* Results are typed proof bundles with content IDs. A verified modular value is not a full integer reconstruction. A verified formal model may not faithfully represent the AI's original natural-language question. Agent and human must validate model assumptions.

## Measured reference demo (run-final)

18 actual `tools/call` exchanges plus MCP initialization and listing. The same service ran in two separate OS processes; the second restored persisted capabilities. Ten proof bundles (11 mathematical claims, including repeated queries) passed the independent JS checker. Local full audit: 5 capabilities, 3 dependency edges, valid revision chain.

New mathematical fixture: 12 randomly generated nine-bit forbidden patterns (full list in `run-final/summary.json`), length `100000000000000000000000000000000000000123` (10^41+123), modulus 65521. Exact residue **54545**. 59-state prefix automaton compressed into a certified order-39 scalar recurrence. Previously reported 10^18+123456789 fixture reproduced independently with residue **51455**. See raw measured round-trip timings and operation counts in summary. Timings exclude the separately executed independent JS checker, LLM inference and cloud recall. No speedup claimed over a strong specialized classical solver.

Same 4,000-work-unit cap, 3-second cooperative ceiling for the new compositional synthesis query: stateless primitive search unresolved after 3,984 units; persistent composition verified in 2,206 units. Initial two capability discoveries consumed 24,207 units and are explicitly outside this single follow-up comparison. The target is deliberately a composition of learned programs. The prior conventional-library baseline matched OSG's transfer performance; this demo does not establish a unique graph-specific speed advantage. No live LLM token comparison was run.

The reference demo was initiated after a real read-only recall from `spatialgraph.compute`, episode `agent:episode:cloud-808f6284867600158a7af338ce1a6f7890d74d2d` at graph revision `c131dc5140b544e8e6e3ddab7fa7469aac9cf770b2cc2fa4c9b96456fd2434a16`. The AI passed those source references to the local MCP tools. The computations and proof do not depend on trusting the episode's text. Reproduce without a live OSG connection (optional `--context-refs` file).

Automated suite: **29 tests passed**, including 25 actual MCP subprocess test cases, 36 small exhaustive count comparisons, 24 random linear recurrence/direct comparisons, 9 zero/constant/boundary checks, independent rejection of wrong rehashed answers, recurrence and program proofs, missing dependencies, proof restart and pagination, stale publication, budget exhaustion, invalid argument and unrelated-database controls. See `test-results.txt`. Counts of small mathematical comparisons are subcases within the 29 tests, not additional test-suite totals.

## Native OSG and remote integration

The optional native bridge in `verify.mjs` follows the existing OSG main GraphPort/commit API. It independently verifies a proof bundle, creates a **new disposable native graph** in an OS temporary directory, imports typed capability/dependency/receipt nodes, checks history, snapshots and reopens the store. Invoke only with a separately built OSG checkout:

```sh
node verify.mjs --native-import /path/to/built/OmniSpatialGraph run-final/new-math-answer.proof.json
```

Native import was NOT executed: the native repo/dependencies were not present in the runtime. The interface was checked against current repository files via the GitHub connector, not a native build. No existing workspace, cloud store or blockchain is modified. See `CLOUD-INTEGRATION.md` for the actual deployment boundary and next integration steps.

## Next acceptance gates

Expose a remote authenticated service through the existing OSG ecosystem; test genuine MCP-client integration and native GraphPort import. Expand typed mathematical laws and representations, general symbolic algebra, proof certificates, probabilistic fields, and program synthesis. Then run the same actual LLM on held-out mathematical tasks with and without the service, holding model revision, prompts, token and tool budgets constant; include retrieval, discovery, verification, storage, failed attempts and transfer costs. Compare mature classical solvers and ordinary persistent capability libraries before relevant quantum baselines. This version demonstrates active tool calls, not autonomous general algorithm discovery, universal quantum computation or production-scale performance.
