"""System 3's findings, planted once into a run's OSG Multi store for the crew to find.
Use: python system3.py <multi runtime> <data folder>. The numbers are the readings of two real flights."""
import json, subprocess, sys
from pathlib import Path

RUN = "system3-2027-01-02"
ORBIT = ("System 3 discovery: a real ShuttlePB flight reached orbit from the pad, 241 x 216 km, 528 of 750 kg fuel left, "
         "13 min. Hover 1 and main 1 together first, nose up about 35-40; hover off by 20 s; heading 90 throughout; main 1 "
         "to 5.5 min, nose coming down from 30 to level; main 0.2, then off at 7 min with peak 241 km; at the peak "
         "(12.5 min) short full main burns, level, until the low side passed 200 km. The nose was held automatically; "
         "in the cockpit, hold it with stick and buttons.")
MOON = ("System 3 discovery: a real ShuttlePB flight reached Moon orbit 350 x 914 km from a 250 km Earth orbit in the "
        "Moon's plane, 500 kg fuel, Moon 388961 km away at start. At 10 min: main 1 prograde (heading 88-91, level) for "
        "110 s, speed 7314 to 10600 m/s, fuel 499 to 436. Coast 40 h, engines off. At 369 km over the Moon: main 1 "
        "against the motion for 46 s, speed to the Moon 3067 to 1612 m/s, fuel 435 to 408. The start orbit was set up "
        "and the burn direction held by code.")
ORBIT_ROWS = [   # t s, height km, climb m/s, east m/s, nose deg, main, hover, peak km, low km, fuel kg
    "0 0.0 0 0 -1 0 1 0 -6363 750", "5 0.0 11 60 34 1 1 0 -6360 747", "10 0.3 94 102 40 1 1 1 -6358 743",
    "20 1.8 165 227 23 1 0 3 -6350 734", "30 3.7 262 86 79 1 0 7 -6359 728", "45 7.5 133 315 24 1 0 8 -6344 719",
    "75 13.4 261 659 20 1 0 17 -6312 701", "100 21.5 366 948 30 1 0 29 -6275 686", "125 34.9 618 1295 22 1 0 56 -6218 671",
    "155 53.3 603 1999 15 1 0 74 -6055 653", "185 70.3 517 2758 10 1 0 87 -5802 635", "220 86.6 458 3656 14 1 0 102 -5371 613",
    "250 99.4 416 4443 8 1 0 114 -4838 595", "280 114.9 633 5162 16 1 0 158 -4175 577", "305 130.8 623 5838 -3 1 0 188 -3327 562",
    "331 144.3 472 6440 -1 0.2 0 196 -2301 549", "391 169.8 385 6734 3 0.2 0 221 -1589 542", "426 182.8 353 6877 3 0 0 241 -1177 538",
    "606 229.2 160 6694 2 0 0 241 -1177 538", "746 241.0 8 6647 0 1 0 241 -903 536", "761 241.0 2 6881 0 1 0 241 -139 531",
    "776 241.0 0 6953 0 0 0 241 166 529"]
MOON_ROWS = [    # t s, main, height km over the body below, fuel kg, Moon distance km, speed to the Moon m/s
    "589 0 250 500 388961 8527", "594 1 250 499 388937 8580", "699 1 268 436 388278 11750", "709 0 274 436 388276 11756",
    "144494 0 369 436 369 3081", "144499 1 368 435 368 3067", "144539 1 364 411 364 1770", "144545 0 363 408 363 1612"]
FLIGHTS = [
    ("orbit", "How is this reached: ground to 200 km orbit", ORBIT, "t_s height_km climb east nose main hover peak_km low_km fuel",
     ORBIT_ROWS, "run 53130871052 flight 1"),
    ("moon", "How is this reached: from Earth orbit to Moon orbit", MOON, "t_s main height_km fuel moon_km speed_to_moon",
     MOON_ROWS, "run 53199809166 attempt 2")]


def messages():
    for name, task, finding, columns, rows, source in FLIGHTS:
        head = f"agent:system3:{name}-flight"
        yield {"op": "note", "run": RUN, "actor": "system3", "kind": "lesson", "text": finding, "task": task,
               "outcome": f"reached, {source}", "about": [head]}
        nodes, part = [{"id": head, "task": task, "decision": finding, "outcome": f"reached, {source}", "tags": ["system3"]}], []
        for row in rows + [None]:
            if part and (row is None or len("; ".join(part + [row or ""])) > 450):
                nodes.append({"id": f"{head}-readings-{len(nodes)}", "task": f"{task}: readings, part {len(nodes)}",
                              "decision": f"{columns}: " + "; ".join(part), "outcome": source, "tags": ["system3"],
                              "about": [head]})
                part = []
            part.append(row)
        yield {"op": "graph", "nodes": nodes}


if __name__ == "__main__":
    multi, data = sys.argv[1], Path(sys.argv[2])
    asks = list(messages()) + [{"op": "graphrag", "query": task, "tokens": 600} for _, task, *_ in FLIGHTS] + \
        [{"op": "notes", "kind": "lesson", "limit": 2}]
    out = subprocess.run(["node", str(Path(__file__).parent / "crew/osg_bridge.mjs"), multi, str(data / "multi")],
                         input="".join(json.dumps(a) + "\n" for a in asks), capture_output=True, text=True, check=True)
    print(out.stderr[-600:])
    for line in out.stdout.splitlines():
        r = json.loads(line)
        if "items" in r:
            r = [i.get("id") or i.get("actor") for i in r["items"]]
        print(json.dumps(r)[:400])
