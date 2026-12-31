# Original discovery swarm benchmark

The original scripts (excluding the Compute.14 addition `swarm/retained.py`) are byte-identical copies from the user's OSG-Compute6-Swarm-Evidence.zip (SHA-256 82f9a31e722de861a75e0ab9326c747da33360ce5dfd2bd8d1ce5f0d6319bf6b). They compare stateless five-bit permutation discovery, a reusable word library and verified OSG capabilities on identical targets, budgets and wave boundaries. Each worker pool restarts between waves; retained knowledge is exported and independently reloaded. No generator words are passed to workers. The optional live-LLM mode is not used in Compute.13.

From a merged, built checkout, set OPENBLAS_NUM_THREADS=1 and OMP_NUM_THREADS=1. Use a fresh output directory for each command.

```sh
H=tools/compute-runtime/benchmarks/discovery_swarm/swarm
python "$H/swarm.py" --root . --out /tmp/compute13-repeat
python "$H/swarm.py" --root . --out /tmp/compute13-unique --unique
python "$H/staged.py" --root . --out /tmp/compute13-staged --unique
python "$H/decoupled.py" --root . --out /tmp/compute13-decoupled --unique
python "$H/provenance.py" --root . --out /tmp/compute13-provenance --unique
python "$H/swarm.py" --root . --out /tmp/compute13-native-repeat --native --seeds 7103
python "$H/swarm.py" --root . --out /tmp/compute13-native-unique --native --unique --seeds 7103
python "$H/decoupled.py" --root . --out /tmp/compute13-native-decoupled --native --seeds 7103
python "$H/transfer.py" produce --root . --out /tmp/compute13-transfer
python "$H/transfer.py" consume --root . --out /tmp/compute13-transfer
```

The two original peer scripts use paths relative to a checkout root's tests directory. Copy them to that directory in a scratch checkout and run with Node. The new integrated messaging benchmark is `bench_discovery_messages.py` in the parent benchmark directory.


## Compute.14 retained native workflow

Run the new driver with the same target generator, budgets and worker counts.
The worker pools still terminate at each wave boundary; the coordinator keeps
the audited checkout and the native connection.

```sh
python "$H/retained.py" --root . --out /tmp/14-retained-distinct --native --unique --retained-native --seeds 7103
python "$H/retained.py" --root . --out /tmp/14-coordinated-distinct --native --unique --retained-native --coordinated
python "$H/retained.py" --root . --out /tmp/14-coordinated-repeat --native --retained-native --coordinated
```

The first command retains independent workers and their original CAS retries.
The coordinated variants deduplicate identical target requests inside a wave,
discover against the wave's starting checkout, and commit all distinct verified
capabilities in one local transaction, then independently admit a native graph
commit. Timing includes final native verification; graph initialization before
timing matches the historical harness. This is not a cold-checkout timing.
