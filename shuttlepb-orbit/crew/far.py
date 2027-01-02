# SPDX-License-Identifier: Apache-2.0
"""A goal away from the pad's body (goals.json). The same pilot flies it with the same controls; this gives her its
instruments and the forecast of where a setting leads, computed by OSG Compute (`osg_mission`). Nothing here chooses
or flies anything."""
import bisect, json, math, os
from pathlib import Path

import moon

RULES = json.loads((Path(__file__).parent / "rules.json").read_text(encoding="utf-8"))
AIM = json.loads((Path(__file__).parent / "goals.json").read_text(encoding="utf-8"))[os.environ.get("ORBIT_GOAL") or "earth-orbit"]
TARGET, LOW, PEAK = AIM["target"], AIM["low_side_km"], AIM["peak_km"]
HORIZON = RULES["timing"]["forecast_days"] * 86400.0
NEAR_KM = RULES["timing"]["near_moon_km"]
INSTRUMENTS = ("target_dist_km", "target_speed_m_s", "pass_km", "pass_in_h", "braking_m_s", "target_ahead_deg",
               "low_km", "peak_km", "fuel_kg")
KEYS = ("r", "v", "tgt_r", "tgt_v", "sun_r", "sun_v", "nose", "tgt_dist_km", "tgt_alt_km", "tgt_speed", "tgt_ecc",
        "tgt_pe_km", "tgt_ap_km", "pass_km", "pass_in_s", "capture_m_s", "angle_deg")
EDGES = {"d": (3000, 10000, 30000, 60000, 150000, 300000, 370000), "p": (0, LOW, PEAK, 3000, 10000, 50000, 200000),
         "e": (0.1, 0.9, 1, 1.5, 3), "s": (500, 1000, 1800, 2500, 4000, 8000), "a": tuple(range(30, 360, 30))}


def _unit(a):
    n = math.sqrt(sum(x * x for x in a)) or 1.0
    return [x / n for x in a]


def in_orbit(o):
    return o["tgt_ecc"] < 1 and o["tgt_pe_km"] >= LOW and o["tgt_ap_km"] < PEAK


def _ahead_of(f):
    """What a forecast says, as instrument values."""
    return {"pass_km": f["pass_km"], "pass_in_s": f["pass_in_s"], "capture_m_s": f["capture_m_s"],
            "angle_deg": f["angle_deg"]}


def facts(call, o):
    """The instruments with what coasting from here leads to."""
    try:
        return {**o, **_ahead_of(moon.forecast(call, moon.state_of(o), HORIZON))}
    except (moon.NotComputed, RuntimeError):
        return {**o, "pass_km": o["tgt_alt_km"], "pass_in_s": 0.0, "capture_m_s": 0.0, "angle_deg": 0.0}


def direction(o, mode):
    """Which way along the orbit the engine would push: the autopilot's, else the one the nose is on (25 degrees)."""
    if mode in ("prograde", "retrograde", "normal", "antinormal"):
        return mode
    near = o["tgt_dist_km"] < NEAR_KM
    r = [a - b for a, b in zip(o["r"], o["tgt_r"])] if near else o["r"]
    v = [a - b for a, b in zip(o["v"], o["tgt_v"])] if near else o["v"]
    pro = _unit(v)
    nml = _unit([r[1] * v[2] - r[2] * v[1], r[2] * v[0] - r[0] * v[2], r[0] * v[1] - r[1] * v[0]])
    ways = {"prograde": pro, "retrograde": [-x for x in pro], "normal": nml, "antinormal": [-x for x in nml]}
    best = max(ways, key=lambda k: sum(a * b for a, b in zip(ways[k], o["nose"])))
    return best if sum(a * b for a, b in zip(ways[best], o["nose"])) > math.cos(math.radians(25)) else None


def ahead(call, o, spec, seconds):
    """The state after holding one setting for a while."""
    main, hover, mode = spec[0], spec[1], spec[3]
    if hover > 0:
        raise ValueError("no forecast with the hover engine on")
    state, fuel = moon.state_of(o), o["fuel_kg"]
    if main > 0 and fuel > 0:
        way = direction(o, mode)
        if not way:
            raise ValueError("no forecast: the nose is not along the orbit (press prograde or retrograde)")
        mass = moon.EMPTY_KG + fuel
        burned = min(fuel, main * moon.MAIN_N / moon.EXHAUST_M_S * seconds)
        burn = moon.push(moon.EXHAUST_M_S * math.log(mass / (mass - burned)), fuel, way)
        burn["thrust_n"] *= main
        f = moon.forecast(call, state, HORIZON, burn=burn, about_target=o["tgt_dist_km"] < NEAR_KM)
        fuel = f["mass_kg"] - moon.EMPTY_KG
    else:
        f = moon.forecast(call, state, HORIZON, wait_s=seconds)
    after = moon.state_from(f["after"])
    r, v, tr, tv = after[0:3], after[3:6], after[6:9], after[9:12]
    orbit, dist = f["orbit"], f["tgt_dist_km"]
    n = {**o, **_ahead_of(f), "r": r, "v": v, "tgt_r": tr, "tgt_v": tv, "sun_r": after[12:15], "sun_v": after[15:18],
         "fuel_kg": fuel, "t": o["t"] + seconds, "tgt_dist_km": dist, "tgt_alt_km": dist - moon.MOON_RADIUS / 1000,
         "tgt_speed": math.dist(v, tv), "tgt_ecc": orbit["ecc"], "tgt_pe_km": orbit["low_m"] / 1000,
         "tgt_ap_km": (orbit["peak_m"] or 0) / 1000, "alt_m": math.hypot(*r) - moon.EARTH_RADIUS,
         "vspeed": sum(a * b for a, b in zip(r, v)) / math.hypot(*r), "pe_km": -1.0, "ap_km": 0.0, "landed": False,
         "main": main, "hover": hover}
    n["event"] = "hits_ground" if n["tgt_alt_km"] <= 0 else "fuel_empty" if f.get("dry") else "heartbeat"
    return n


def readings(o):
    """The instruments a plan step's end is read from."""
    bound = o["tgt_ecc"] < 1
    return {"target_dist_km": o["tgt_dist_km"], "target_speed_m_s": o["tgt_speed"], "pass_km": o["pass_km"],
            "pass_in_h": o["pass_in_s"] / 3600, "braking_m_s": o["capture_m_s"], "target_ahead_deg": o["angle_deg"],
            "low_km": o["tgt_pe_km"] if bound else -1.0, "peak_km": o["tgt_ap_km"] if bound else 1e9,
            "fuel_kg": o["fuel_kg"]}


def state_text(o):
    orbit = f"orbit {o['tgt_pe_km']:.0f} by {o['tgt_ap_km']:.0f} km round it" if o["tgt_ecc"] < 1 else "not captured"
    return (f"{TARGET} {o['tgt_dist_km']:.0f} km away at {o['tgt_speed']:.0f} m/s, coasting passes {o['pass_km']:.0f} km "
            f"from it in {o['pass_in_s'] / 3600:.1f} h, braking there {o['capture_m_s']:.0f} m/s, {orbit}, "
            f"fuel {o['fuel_kg']:.0f} kg")


def instruments(o, controls):
    """The main instruments, always in front of her."""
    return (f"{state_text(o)}; {TARGET} {o['angle_deg']:.0f} deg ahead; height over Earth {o['alt_m'] / 1000:.0f} km; "
            f"turning {o.get('rate', 0):.3f} rad/s; controls {controls}; time x{o.get('warp', 1):.0f}")


def progress(o):
    """How far toward the goal a state is, 0 to 1."""
    if o["tgt_ecc"] < 1 and o["tgt_dist_km"] < NEAR_KM:
        if in_orbit(o):
            return 1.0
        off = max(0.0, LOW - o["tgt_pe_km"]) + max(0.0, o["tgt_ap_km"] - PEAK)
        return round(0.7 + 0.29 / (1 + off / 1000), 4)
    miss = max(0.0, LOW - o["pass_km"], o["pass_km"] - PEAK)
    return round(0.6 / (1 + math.log10(1 + miss / 100)), 4)


def cell(o):
    values = {"d": o["tgt_dist_km"], "p": o["pass_km"], "e": o["tgt_ecc"], "s": o["tgt_speed"], "a": o["angle_deg"]}
    return "".join(f"{k}{bisect.bisect_right(EDGES[k], v)}" for k, v in values.items())


def situation(o):
    """Six numbers in the ranges OSG Multi compares: distance, angle, speed, pass, eccentricity, braking."""
    return [round(x, 1) for x in (min(400.0, o["tgt_dist_km"] / 1000), 6000 * (o["angle_deg"] % 360) / 360 - 1500,
                                  min(8000.0, o["tgt_speed"]), min(1e5, max(0.0, o["pass_km"]) / 4),
                                  min(600.0, o["tgt_ecc"] * 1000 - 6400), min(900.0, o["capture_m_s"] / 4))]


def ended(o, days):
    if in_orbit(o) and o["main"] == 0 and o["hover"] == 0:
        return "orbit"
    if o["tgt_alt_km"] <= 0:
        return "hit_target"
    if o["alt_m"] < 100000 and o["vspeed"] < -300:
        return "falling"
    if o["fuel_kg"] <= 0:
        return "fuel_empty"
    if days >= 8 and o["tgt_ecc"] >= 1:
        return "never_came_near"
    return "too_long" if days >= 15 else None


def start_numbers(call, obs):
    """Without an orbit reached before: where part 2 starts (the task, not the crew's flying), as restore numbers."""
    start = RULES["start"]
    at = moon.mission(call, "place", values={"tgt_r": obs["tgt_r"], "tgt_v": obs["tgt_v"],
                      "ahead_deg": start["moon_ahead_deg"], "gm": moon.GM_EARTH,
                      "radius_m": moon.EARTH_RADIUS + start["height_m"]})
    return [0.0, *at["r"], *at["v"], start["fuel_kg"]]
