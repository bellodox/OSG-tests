"""Reader for Orbiter/SpaceXpanse .msh files (vertex positions and triangles only)."""
import numpy as np


def read_groups(path):
    lines = open(path, encoding="latin-1").read().split("\n")
    n_groups = int(lines[1].split()[1])
    groups, i = [], 2
    while len(groups) < n_groups:
        s = lines[i].split()
        if s and s[0] == "GEOM":
            nv, nt = int(s[1]), int(s[2].rstrip(";"))
            v = np.array([[float(x) for x in lines[i + 1 + k].split()[:3]] for k in range(nv)])
            t = np.array([[int(x) for x in lines[i + 1 + nv + k].split()[:3]] for k in range(nt)])
            groups.append((v, t))
            i += 1 + nv + nt
        else:
            i += 1
    return groups
