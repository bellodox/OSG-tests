# SPDX-License-Identifier: Apache-2.0
"""Orbit calculations of the crew, evaluated with OSG Compute (osg_interval, exact rationals).

For altitude h, climb vr and horizontal orbital speed vt, with r = RE + h, an orbit reaches the
distance x from the Earth's centre where   g(x) = (r (vr^2+vt^2) - 2 GM) x^2 + 2 GM r x - r^3 vt^2
is positive; its zeros are periapsis and apoapsis. `ev(coefficients, x)` returns the exact value of
a polynomial at x; the crew passes an OSG Compute server."""
from fractions import Fraction

RE, GM = 6371010, 398600441800000
MAIN, VEX = 30000.0, 5e4
PE_GOAL, AP_LIMIT = 200e3, 990e3
STEPS = 16                      # bisection steps: apoapsis to about 100 m, speed to about 0.2 m/s
SHORT_BURN = 1000.0             # m/s; above this the burn is too long to treat as one kick at apoapsis


def frac(x):
    return Fraction(round(x * 1000), 1000)


def root(ev, c, lo, hi):
    """Zero of polynomial c between lo and hi, where its sign differs at the two ends."""
    low_positive = ev(c, lo) > 0
    for _ in range(STEPS):
        mid = Fraction(round((lo + hi) * 500), 1000)
        if (ev(c, mid) > 0) == low_positive:
            lo = mid
        else:
            hi = mid
    return float((lo + hi) / 2)


def finish(ev, h, vr, vt, mass, fuel):
    """Where does this state lead, and what does the finishing burn at apoapsis need?"""
    r, vr, vt = RE + frac(h), frac(vr), frac(vt)
    top = r * (vr * vr + vt * vt) - 2 * GM
    if top >= 0:
        return {"escaping": True}
    g = [-r ** 3 * vt * vt, 2 * GM * r, top]
    a = frac(float(-GM * r / top))                     # semi-major axis: g is highest there
    out = {"periapsis_at_least_200km": a >= RE + PE_GOAL and ev(g, RE + frac(PE_GOAL)) <= 0}
    if ev(g, a) <= 0:                                  # circular to within rounding
        ra = float(a)
    else:
        ra = root(ev, g, a, 2 * a)
    out["apoapsis_km"] = round((ra - RE) / 1000, 1)
    if ra < RE + PE_GOAL:
        out["apoapsis_reaches_200km"] = False
        return out
    ra_, p = frac(ra), RE + frac(PE_GOAL + 1e3)        # aim 1 km above the goal
    va = r * vt / ra_                                  # speed at apoapsis
    k = ra_ * (ra_ + p)
    q = [k * va * va - 2 * GM * p, 2 * k * va, k]      # zero where the added speed gives periapsis p
    dv = 0.0 if ev(q, Fraction(0)) >= 0 else root(ev, q, Fraction(0), Fraction(9000))
    need = mass * dv / VEX                             # upper bound of the fuel
    out.update(apoapsis_reaches_200km=True, finishing_burn_m_s=round(dv, 1), burn_seconds=round(mass * dv / MAIN, 1),
               burn_fuel_kg=round(need, 1), fuel_left_after_kg=round(fuel - need, 1))
    return out


def score(end, f, speed_of_ground):
    """Higher is closer to a 200 km orbit. Positive only when the forecast ends in that orbit."""
    if end["event"] == "too_high" or f.get("escaping") or f.get("apoapsis_km", 0) >= AP_LIMIT / 1000:
        return -20000.0
    if f["periapsis_at_least_200km"]:
        return 10000.0 - f["apoapsis_km"]
    ahead = end["vspeed"] > -50 or end["alt_m"] > 150e3   # apoapsis is still to come, or out of the air
    if end["event"] != "hits_ground" and f.get("apoapsis_reaches_200km") and ahead:
        dv, margin = f["finishing_burn_m_s"], f["fuel_left_after_kg"]
        if dv <= SHORT_BURN and margin >= 0:
            return -1000.0 + margin
        return -2000.0 - dv / 10
    crash = 3000 if end["event"] == "hits_ground" else 0
    return -4000.0 - max(0.0, 200 - f.get("apoapsis_km", 0)) * 10 + speed_of_ground / 100 - crash
