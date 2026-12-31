# SPDX-License-Identifier: Apache-2.0
"""Physics check of flown steps with OSG Compute (osg_cert_check, plausibility_step).

Two consecutive telemetry samples make one segment in a non-rotating Earth frame. OSG Compute says
whether gravity and the engines alone can explain it. Where they cannot, another force acted on the
ship (in the air: lift and drag), and its size is measured. This checks flown data; it cannot
simulate a flight."""
import math
from fractions import Fraction

RE, MU, SPIN_RATE = 6371010.0, 3.986004418e14, 7.2921159e-5
VE, TOL_V = 5e4, 0.5
# Tolerances cover the rounding of the telemetry: time 0.01 s, position angles 0.0001 degree.
CONSTANTS = {"mu": "398600441800000", "ve": "50000", "f_max": "47800", "m_empty": "500", "dt_cap": "10",
             "tol_v": "1/2", "tol_p": "100", "delta": "1/1000000"}


def rat(x):
    f = Fraction(round(x * 1000000), 1000000)
    return f"{f.numerator}/{f.denominator}"


def state(s):
    """Position and velocity of a sample in a frame that does not turn with the Earth."""
    lat, lon = math.radians(s["lat"]), math.radians(s["lon"]) + SPIN_RATE * s["t"]
    r = RE + s["alt_m"]
    up = (math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat))
    east = (-math.sin(lon), math.cos(lon), 0.0)
    north = (-math.sin(lat) * math.cos(lon), -math.sin(lat) * math.sin(lon), math.cos(lat))
    ve = s["veast"] + SPIN_RATE * r * math.cos(lat)
    return ([r * u for u in up],
            [s["vspeed"] * up[i] + ve * east[i] + s["vnorth"] * north[i] for i in range(3)], r)


def certificate(a, b):
    """The osg_cert_check input for the step from sample a to sample b, or None if it cannot be one."""
    if a.get("landed") or b.get("landed") or "lat" not in a or "lat" not in b or not 0 < b["t"] - a["t"] <= 10:
        return None
    (p0, v0, r0), (p1, v1, r1) = state(a), state(b)
    vec = lambda v: [rat(x) for x in v]
    return {"kind": "plausibility_step", "constants": CONSTANTS, "radius": {"r0": rat(r0), "r1": rat(r1)},
            "segment": {"entity": "PB-01", "t0": rat(a["t"]), "t1": rat(b["t"]), "p0": vec(p0), "v0": vec(v0),
                        "p1": vec(p1), "v1": vec(v1), "m0": rat(a["mass_kg"]), "m1": rat(b["mass_kg"])}}


def unexplained(a, b, outcome):
    """m/s2 that neither gravity nor the engines explain, from the margin OSG Compute returns."""
    y = a["mass_kg"] / b["mass_kg"] - 1
    allowed = VE * (y - y * y / 2) + TOL_V
    margin = float(Fraction(outcome["margin"]["thrust_dv_sq"]))
    return max(0.0, math.sqrt(max(0.0, allowed * allowed - margin)) - allowed) / (b["t"] - a["t"])
