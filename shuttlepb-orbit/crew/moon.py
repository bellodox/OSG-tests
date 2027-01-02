#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew's forecast for the crossing. All of it is computed by OSG Compute (`osg_mission`, on `osg_flight`): the ship, the Moon and
the Sun under each other's gravity, engine burns, the closest pass, the orbit round the Moon and the scores. This
file only asks.
Vectors are metres and m/s from the Earth, in the simulator's non-turning ecliptic axes."""
import json
from pathlib import Path



def use(rules):
    """Take the vehicle and body facts from the rules (as stored in OSG)."""
    f = rules["facts"]
    globals().update(GM_EARTH=f["gm_earth"], GM_MOON=f["gm_moon"], GM_SUN=f["gm_sun"],
                     MOON_RADIUS=f["moon_radius_m"], EARTH_RADIUS=f["earth_radius_m"], EMPTY_KG=f["empty_kg"],
                     EXHAUST_M_S=f["exhaust_m_s"], MAIN_N=f["thrust_n"], NOSE_OUT=f["nose_out_rad"],
                     CAPTURE_PEAK_M=f["capture_peak_m"], MODES=f["modes"])


use(json.loads((Path(__file__).parent / "rules.json").read_text(encoding="utf-8")))


def state_of(obs):
    return [*obs["r"], *obs["v"], *obs["tgt_r"], *obs["tgt_v"], *obs["sun_r"], *obs["sun_v"]]


def system(state):
    """The state as OSG Compute takes it: Earth at the origin, the Moon watched, the Sun pulling."""
    return {"bodies": [{"gm": GM_EARTH}, {"gm": GM_MOON, "r": list(state[6:9]), "v": list(state[9:12])},
                       {"gm": GM_SUN, "r": list(state[12:15]), "v": list(state[15:18])}],
            "vessel": {"r": list(state[0:3]), "v": list(state[3:6])},
            "watch": {"body": 1, "radius_m": MOON_RADIUS, "capture_peak_m": CAPTURE_PEAK_M}}


def state_from(s):
    return [x for body in (s["vessel"], *s["bodies"][1:]) for x in (*body["r"], *body["v"])]


def push(dv, fuel, direction):
    return {"dv_m_s": dv, "mass_kg": EMPTY_KG + fuel, "dry_kg": EMPTY_KG, "thrust_n": MAIN_N, "exhaust_m_s": EXHAUST_M_S,
            "direction": "against_target" if direction == "against_moon" else direction, "nose_out_rad": NOSE_OUT}


class NotComputed(RuntimeError):
    """OSG Compute could not finish within its time limit, even alone."""


def _over_limit(out):
    return not out.get("ok") and (out.get("error") or {}).get("code") == "BUDGET_EXHAUSTED"


def mission(call, op, **args):
    asked = {"op": op, "budget": {"max_ms": 10000, "max_work": 30000000}, **args}
    out = call("osg_mission", asked)
    if _over_limit(out):                                # beside the others it was too slow: again with nothing beside it
        out = getattr(call, "alone", call)("osg_mission", asked)
    if _over_limit(out):
        raise NotComputed(f"osg_mission {op}: {out.get('error')}")
    if not out.get("ok"):
        raise RuntimeError(f"osg_mission {op}: {out.get('error')}")
    return out


def forecast(call, state, horizon=0.0, **args):
    return mission(call, "forecast", system=system(state), horizon_s=horizon, **args)


def score(call, values, bands=None, rules=None):
    out = mission(call, "score", values=values, **({"rules": rules} if bands is None else {"bands": bands}))
    return out["score"] if bands is None else out["error"]
