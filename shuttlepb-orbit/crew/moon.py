#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The crew's forecast for the crossing: where the ship, the Moon and the Sun go under each other's gravity, and how
close the ship then passes the Moon. Each step writes the motion as a power series in time, which OSG Compute
evaluates. Vectors are metres and m/s from the Earth, in the simulator's non-turning ecliptic axes."""
import math

from foresee import solve

GM_EARTH, GM_MOON, GM_SUN = 398600441800000.0, 4904000000000.0, 1.32712440018e20
MOON_RADIUS = 1738000.0
ORDER = 14


def _mul(a, b, k):
    return sum(a[i] * b[k - i] for i in range(k + 1))


class _Pull:
    """Series of d / |d|^3 for a separation d that is itself a series, built one power at a time."""
    def __init__(self):
        self.d, self.square, self.u = ([], [], []), [], []

    def next(self, k, d):
        for axis in range(3):
            self.d[axis].append(d[axis])
        self.square.append(sum(_mul(self.d[a], self.d[a], k) for a in range(3)))
        if k == 0:
            self.u.append(self.square[0] ** -1.5)
        else:
            self.u.append(sum((-1.5 * i - (k - i)) * self.square[i] * self.u[k - i] for i in range(1, k + 1))
                          / (k * self.square[0]))
        return [_mul(self.d[a], self.u, k) for a in range(3)]


def series(state):
    """state: 18 numbers, position and velocity of ship, Moon and Sun. Returns the series of the three positions."""
    x = [[[state[b * 6 + a], state[b * 6 + 3 + a]] for a in range(3)] for b in range(3)]
    ship, moon, sun = x
    pulls = [_Pull() for _ in range(6)]
    for k in range(ORDER):
        r, m, s = ([body[a][k] for a in range(3)] for body in (ship, moon, sun))
        earth_ship = pulls[0].next(k, r)
        moon_ship = pulls[1].next(k, [m[a] - r[a] for a in range(3)])
        earth_moon = pulls[2].next(k, m)
        sun_ship = pulls[3].next(k, [s[a] - r[a] for a in range(3)])
        sun_moon = pulls[4].next(k, [s[a] - m[a] for a in range(3)])
        earth_sun = pulls[5].next(k, s)
        for a in range(3):
            # the Earth is itself pulled by the Moon and the Sun: those pulls are taken off
            fall = GM_MOON * earth_moon[a] + GM_SUN * earth_sun[a]
            acc = (-GM_EARTH * earth_ship[a] + GM_MOON * moon_ship[a] + GM_SUN * sun_ship[a] - fall,
                   -(GM_EARTH + GM_MOON) * earth_moon[a] + GM_SUN * (sun_moon[a] - earth_sun[a]),
                   -(GM_SUN + GM_EARTH) * earth_sun[a] - GM_MOON * earth_moon[a])
            for body in range(3):
                x[body][a].append(acc[body] / ((k + 1) * (k + 2)))
    return x


def _at(c, t):
    value = 0.0
    for a in reversed(c):
        value = value * t + a
    return value


def _rate(c):
    return [k * c[k] for k in range(1, len(c))]


def state_of(obs):
    return [*obs["r"], *obs["v"], *obs["tgt_r"], *obs["tgt_v"], *obs["sun_r"], *obs["sun_v"]]


def coast(call, state, seconds, stop_past_moon=False):
    """Fly the state forward without engine. Returns the state at the end and the closest pass of the Moon:
    height over its surface (negative: it hits), when, and the speed past it. call: OSG Compute."""
    t, best, steps = 0.0, None, 0
    while True:
        r, m = state[0:3], state[6:9]
        near = min(math.sqrt(math.dist(r, (0, 0, 0)) ** 3 / GM_EARTH), math.sqrt(math.dist(r, m) ** 3 / GM_MOON))
        # a fast pass needs shorter steps: a fifth of the time the ship takes to cover its distance to the Moon
        near = min(near, math.dist(r, m) / max(1.0, math.dist(state[3:6], state[9:12])))
        h = min(0.2 * near, 21600.0, seconds - t)
        x = series(state)
        ship, moon = x[0], x[1]

        def apart(u):
            return math.dist([_at(ship[a], u) for a in range(3)], [_at(moon[a], u) for a in range(3)])
        u = min((h * i / 8 for i in range(9)), key=apart)
        low, high = max(0.0, u - h / 8), min(h, u + h / 8)
        for _ in range(30):                     # narrow down on the closest moment within the step
            third = (high - low) / 3
            if apart(low + third) < apart(high - third):
                high -= third
            else:
                low += third
        u = (low + high) / 2
        if best is None or apart(u) - MOON_RADIUS < best["height_m"]:
            speed = math.dist([_at(_rate(ship[a]), u) for a in range(3)], [_at(_rate(moon[a]), u) for a in range(3)])
            best = {"height_m": apart(u) - MOON_RADIUS, "in_s": t + u, "speed_m_s": speed}
        state = [v for body in x for v in ([solve(call, body[a], h) for a in range(3)]
                                           + [solve(call, _rate(body[a]), h) for a in range(3)])]
        t, steps = t + h, steps + 1
        gone = (best["height_m"] < 0 and not stop_past_moon) or (stop_past_moon and math.dist(state[0:3], state[6:9]) - MOON_RADIUS
                                        > best["height_m"] + 3e7)
        if t >= seconds - 1e-6 or gone or steps >= 6000:
            return state, best


EMPTY_KG, EXHAUST_M_S, MAIN_N = 500.0, 5e4, 3e4
# Under the prograde autopilot the nose sits this far (radians) outside the motion round the Earth: measured on the
# recorded departure burns of run 53164559537. Without it the speed after the burn is 14 m/s off.
NOSE_OUT = 0.0039


def burn_seconds(dv, fuel):
    return (EMPTY_KG + fuel) * (1 - math.exp(-dv / EXHAUST_M_S)) * EXHAUST_M_S / MAIN_N


def burn(call, state, dv, fuel, against_moon=False, parts=12):
    """Burn the main engine for dv: along the motion round the Earth, or against the motion relative to the Moon.
    The burn is cut into parts, each a push in the middle of a short coast. Returns the state after it."""
    seconds = burn_seconds(dv, fuel)
    mass, step = EMPTY_KG + fuel, seconds / parts
    state = list(coast(call, state, step / 2)[0])
    for part in range(parts):
        left = mass - MAIN_N / EXHAUST_M_S * step
        push = EXHAUST_M_S * math.log(mass / left)
        way = [state[9 + a] - state[3 + a] for a in range(3)] if against_moon else state[3:6]
        size = math.dist(way, (0, 0, 0))
        way = [x / size for x in way]
        if not against_moon:
            r = state[0:3]
            along = sum(r[a] * way[a] for a in range(3))
            out = [r[a] - along * way[a] for a in range(3)]
            size = math.dist(out, (0, 0, 0))
            way = [math.cos(NOSE_OUT) * way[a] + math.sin(NOSE_OUT) * out[a] / size for a in range(3)]
        for a in range(3):
            state[3 + a] += push * way[a]
        state, mass = list(coast(call, state, step if part < parts - 1 else step / 2)[0]), left
    return state


def orbit(state):
    """The orbit round the Moon: low side and peak over the surface in metres (peak None: it does not stay)."""
    d = [state[a] - state[6 + a] for a in range(3)]
    w = [state[3 + a] - state[9 + a] for a in range(3)]
    r, v2, rv = math.dist(d, (0, 0, 0)), sum(x * x for x in w), sum(x * y for x, y in zip(d, w))
    e = [((v2 - GM_MOON / r) * d[a] - rv * w[a]) / GM_MOON for a in range(3)]
    ecc = math.dist(e, (0, 0, 0))
    h2 = r * r * v2 - rv * rv
    low = h2 / GM_MOON / (1 + ecc) - MOON_RADIUS
    return low, (h2 / GM_MOON / (1 - ecc) - MOON_RADIUS if ecc < 1 else None), ecc


def ahead(call, state):
    """A function giving the state any number of seconds ahead, going on from the nearest earlier one it has."""
    known = {0.0: state}

    def at(seconds):
        start = max(t for t in known if t <= seconds)
        if seconds > start:
            known[seconds] = coast(call, known[start], seconds - start)[0]
        return known[seconds]
    return at
