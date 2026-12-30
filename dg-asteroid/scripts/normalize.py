"""Hash only the numbers of one run, independent of the order the solver wrote them in.

The solver writes nodes and elements in an order that depends on the MPI domain count, so every
array is sorted by NODE_ID / ELEMENT_ID before hashing. usage: normalize.py <run dir> <case> <out.json>
"""
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

# Momentum and added-mass sums that cancel to zero differ only by round-off between process counts.
# Values below this fraction of the initial impact momentum count as zero; all others are compared exactly.
ROUND_OFF = 1e-8


def read_vtk(path):
    lines = [ln.strip() for ln in open(path) if ln.strip()]
    i, n, section, out = 0, 0, None, {"arrays": {}}
    while i < len(lines):
        s = lines[i].split()
        key = s[0]
        if key == "TIME":
            out["time"] = lines[i + 1]; i += 2
        elif key == "POINTS":
            n = int(s[1]); out["points"] = lines[i + 1:i + 1 + n]; i += 1 + n
        elif key == "CELLS":
            m = int(s[1]); out["cells"] = [ln.split()[1:] for ln in lines[i + 1:i + 1 + m]]; i += 1 + m
        elif key == "CELL_TYPES":
            m = int(s[1]); out["types"] = lines[i + 1:i + 1 + m]; i += 1 + m
        elif key in ("POINT_DATA", "CELL_DATA"):
            section, n = key, int(s[1]); i += 1
        elif key in ("SCALARS", "VECTORS", "TENSORS"):
            start = i + (2 if key == "SCALARS" else 1)
            width = 3 if key == "TENSORS" else 1
            rows = lines[start:start + n * width]
            out["arrays"][(section, s[1])] = [" ".join(rows[k * width:(k + 1) * width]) for k in range(n)]
            i = start + n * width
        else:
            i += 1
    return out


def canonical(v):
    ids = [int(x) for x in v["arrays"][("POINT_DATA", "NODE_ID")]]
    eids = [int(x) for x in v["arrays"][("CELL_DATA", "ELEMENT_ID")]]
    node_order = sorted(range(len(ids)), key=lambda k: (ids[k], v["points"][k]))
    cell_order = sorted(range(len(eids)), key=lambda k: (eids[k], v["types"][k]))
    out = [f"TIME {v['time']}"]
    out += [f"N {ids[k]} {v['points'][k]}" for k in node_order]
    out += [f"E {eids[k]} {v['types'][k]} " + " ".join(str(ids[int(p)]) for p in v["cells"][k])
            for k in cell_order]
    for (section, name), values in sorted(v["arrays"].items()):
        order = node_order if section == "POINT_DATA" else cell_order
        out.append(f"{section} {name}")
        out += [values[k] for k in order]
    return "\n".join(out).encode()


def time_history(path):
    rows = list(csv.reader(open(path)))
    head = [h.strip() for h in rows[0]]
    data = [[float(x) for x in r[:len(head)] if x.strip()] for r in rows[1:]]
    limit = ROUND_OFF * abs(data[0][head.index("Z-MOMENTUM")])
    cancels = [("MOM" in h or "ADDED" in h) for h in head]
    text = "\n".join(",".join("0" if c and abs(x) < limit else repr(x) for x, c in zip(r, cancels)) for r in data)
    col = lambda r, name: r[head.index(name)]
    first, last = data[0], data[-1]
    total = sum(col(last, c) for c in ("INTERNAL ENERGY", "KINETIC ENERGY", "ROTATION ENERGY",
                                       "CONTACT ENERGY", "HOURGLASS ENERGY"))
    supplied = col(first, "KINETIC ENERGY") + col(last, "EXTERNAL WORK")
    energy = {
        "initial_kinetic_J": col(first, "KINETIC ENERGY"),
        "final_kinetic_J": col(last, "KINETIC ENERGY"),
        "final_internal_J": col(last, "INTERNAL ENERGY"),
        "balance": round(total / supplied, 4),
        "hourglass_fraction": round(col(last, "HOURGLASS ENERGY") / supplied, 6),
        "added_mass_kg": col(last, "ADDED MASS"),
    }
    return hashlib.sha256(text.encode()).hexdigest(), energy


if __name__ == "__main__":
    run, case, target = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    frames = sorted(run.glob(f"{case}A*.vtk"))
    per_frame = [hashlib.sha256(canonical(read_vtk(f))).hexdigest() for f in frames]
    th_hash, energy = time_history(run / f"{case}T01.csv")
    log = (run / f"{case}_0001.out").read_text(errors="replace")
    result = {
        "frames": len(frames),
        "frames_sha256": hashlib.sha256("".join(per_frame).encode()).hexdigest(),
        "frame_sha256": per_frame,
        "time_history_sha256": th_hash,
        "energy": energy,
        "ruptured_shells": len(set(re.findall(r"RUPTURE OF SHELL ELEMENT NUMBER\s+(\d+)", log))),
    }
    target.write_text(json.dumps(result, indent=1) + "\n")
