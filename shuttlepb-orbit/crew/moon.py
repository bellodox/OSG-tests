#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew's forecast for the crossing. All of it is computed by OSG Compute (`osg_flight`): the ship, the Moon and
the Sun under each other's gravity, engine burns, the closest pass and the orbit round the Moon. This file only asks.
Vectors are metres and m/s from the Earth, in the simulator's non-turning ecliptic axes."""

GM_EARTH, GM_MOON, GM_SUN = 398600441800000.0, 4904000000000.0, 1.32712440018e20
MOON_RADIUS = 1738000.0
CAPTURE_PEAK_M = 950e3               # the peak a braking burn aims to stay under
# The directions a burn can point, and the autopilot button of the simulator that holds each.
MODES = {"prograde": 3, "retrograde": 4, "normal": 5, "antinormal": 6, "against_moon": 8}
EMPTY_KG, EXHAUST_M_S, MAIN_N = 500.0, 5e4, 3e4
# Under the prograde autopilot the nose sits this far (radians) outside the motion round the Earth: measured on the
# recorded departure burns of run 53164559537. Without it the speed after the burn is 14 m/s off.
NOSE_OUT = 0.0039


def state_of(obs):
    return [*obs["r"], *obs["v"], *obs["tgt_r"], *obs["tgt_v"], *obs["sun_r"], *obs["sun_v"]]


def _flight(call, state, seconds, burn=None, stop_past=False):
    args = {"bodies": [{"gm": GM_EARTH}, {"gm": GM_MOON, "r": list(state[6:9]), "v": list(state[9:12])},
                       {"gm": GM_SUN, "r": list(state[12:15]), "v": list(state[15:18])}],
            "vessel": {"r": list(state[0:3]), "v": list(state[3:6])}, "seconds": seconds,
            "watch": {"body": 1, "radius_m": MOON_RADIUS, "capture_peak_m": CAPTURE_PEAK_M}, "stop_past": stop_past,
            "budget": {"max_ms": 10000, "max_work": 30000000}}
    if burn:
        args["burn"] = burn
    out = call("osg_flight", args)
    if not out.get("ok"):
        raise RuntimeError(f"osg_flight: {out.get('error')}")
    end = [*out["vessel"]["r"], *out["vessel"]["v"]]
    for body in out["bodies"]:
        end += [*body["r"], *body["v"]]
    return end, out


def coast(call, state, seconds, stop_past_moon=False):
    """Fly the state forward without engine. Returns the state at the end and the closest pass of the Moon:
    height over its surface (negative: it hits), when, and the speed past it."""
    end, out = _flight(call, state, seconds, stop_past=stop_past_moon)
    return end, out["closest"]


def burn(call, state, dv, fuel, direction="prograde", about_moon=False):
    """Burn the main engine for dv in one of MODES, about the Earth or (near the Moon) about the Moon.
    Returns the state after it, with the burn's length in seconds and the fuel left in kg."""
    b = {"dv_m_s": dv, "mass_kg": EMPTY_KG + fuel, "thrust_n": MAIN_N, "exhaust_m_s": EXHAUST_M_S,
         "direction": "against_body" if direction == "against_moon" else direction,
         "body": 1 if about_moon or direction == "against_moon" else 0}
    if direction == "prograde" and not about_moon:
        b["nose_out_rad"] = NOSE_OUT
    end, out = _flight(call, state, 0.0, burn=b)
    return end, {"seconds": out["burn_s"], "fuel_kg": out["mass_kg"] - EMPTY_KG}


def angle(call, state):
    """Degrees the Moon is ahead of the ship along its motion, and the period of the ship's orbit round the Earth."""
    out = _flight(call, state, 0.0)[1]
    return out["angle_deg"], out["period_s"]


def orbit(call, state):
    """The orbit round the Moon: low_m and peak_m over the surface (peak None: it leaves, at excess_m_s), ecc."""
    o = _flight(call, state, 0.0)[1]["orbit"]
    return o


def ahead(call, state):
    """A function giving the state any number of seconds ahead, going on from the nearest earlier one it has."""
    known = {0.0: state}

    def at(seconds):
        start = max(t for t in known if t <= seconds)
        if seconds > start:
            known[seconds] = coast(call, known[start], seconds - start)[0]
        return known[seconds]
    return at
