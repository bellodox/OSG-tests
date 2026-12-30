"""The go/no-go: do the two identical legs of a case give the same numbers? usage: compare.py <results dir> <out dir>"""
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

results = [json.loads(p.read_text()) for p in sorted(Path(sys.argv[1]).rglob("result.json"))]
out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
expected = int(os.environ.get("EXPECTED_RUNS", len(results)))
cases = defaultdict(list)
for r in results:
    cases[r["case"]].append(r)

report = {"runs": len(results), "expected_runs": expected, "cases": {}}
lines = ["# DeltaGlider impact: repeatability", "",
         "| case | runner | arch | MPI | rep | CPU | frames hash | history hash | energy balance | s |",
         "|---|---|---|---|---|---|---|---|---|---|"]
for case, rows in sorted(cases.items()):
    for r in rows:
        lines.append(f"| {case} | {r['runner']} | {r['arch']} | {r['np']} | {r['rep']} | {r['cpu']} | "
                     f"`{r['frames_sha256'][:12]}` | `{r['time_history_sha256'][:12]}` | "
                     f"{r['energy']['balance']} | {r['seconds']} |")
    x64 = [r for r in rows if r["arch"] == "x86_64"]
    frame_hashes = sorted({r["frames_sha256"] for r in x64})
    history_hashes = sorted({r["time_history_sha256"] for r in x64})
    other = {r["arch"]: {"frames_match_x86_64": frame_hashes == [r["frames_sha256"]],
                         "history_matches_x86_64": history_hashes == [r["time_history_sha256"]]}
             for r in rows if r["arch"] != "x86_64"}
    energy_ok = all(0.95 <= r["energy"]["balance"] <= 1.05 and r["energy"]["hourglass_fraction"] < 0.05
                    for r in rows)
    report["cases"][case] = {
        "x86_64_runs": len(x64), "cpus": sorted({r["cpu"] for r in x64}),
        "frames_identical": len(frame_hashes) == 1, "history_identical": len(history_hashes) == 1,
        "frames_sha256": frame_hashes, "time_history_sha256": history_hashes,
        "other_architectures": other, "energy_ok": energy_ok,
        "energy": x64[0]["energy"] if x64 else None,
        "ruptured_shells": sorted({r["ruptured_shells"] for r in x64}),
        "render_mesh": next((r["render_mesh"] for r in x64 if r.get("render_mesh")), None),
    }

complete = len(results) == expected
passed = complete and all(c["frames_identical"] and c["history_identical"] and c["energy_ok"]
                          for c in report["cases"].values())
report["verdict"] = "peer-recheckable" if passed else "trusted-operator-only"
lines += ["", f"**Verdict: {report['verdict']}** ({len(results)}/{expected} runs)", ""]
for case, c in report["cases"].items():
    lines.append(f"- {case}: frames identical={c['frames_identical']}, history identical={c['history_identical']}, "
                 f"energy ok={c['energy_ok']}, CPUs={len(c['cpus'])}, other arch={c['other_architectures']}")

(out / "report.json").write_text(json.dumps(report, indent=1) + "\n")
(out / "report.md").write_text("\n".join(lines) + "\n")
print("\n".join(lines))
# Annotations are readable through the API without downloading artifacts.
print(f"::notice title=verdict::{report['verdict']} {len(results)}/{expected}")
for case, c in report["cases"].items():
    print(f"::notice title={case}::{json.dumps(c, separators=(',', ':'))}")
