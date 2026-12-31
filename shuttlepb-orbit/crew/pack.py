# SPDX-License-Identifier: Apache-2.0
"""Compress the full call log into parts small enough for git: pack.py calls.jsonl folder"""
import gzip
import sys
from pathlib import Path

source, folder, part, size, out = Path(sys.argv[1]), Path(sys.argv[2]), 0, 0, None
with open(source, "rb") as lines:
    for line in lines:
        if out is None or size > 300_000_000:
            if out:
                out.close()
            out, size, part = gzip.open(folder / f"calls-{part:03d}.jsonl.gz", "wb"), 0, part + 1
        out.write(line)
        size += len(line)
if out:
    out.close()
