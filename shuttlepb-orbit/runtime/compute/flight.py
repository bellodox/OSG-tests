# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Flight of one vessel under the gravity of point masses, with an optional engine burn (Compute.18).

The first body is the origin of the frame. All bodies pull on each other and on the vessel; the vessel pulls on none.
Each step writes the motion as a power series in time (Taylor method) and evaluates it. Units: m, s, kg, N.
Results are floating point, not an exact proof. The receipt is the SHA-256 of the input and the output.
"""
from __future__ import annotations
import hashlib
import json
import math
from engine import req

VERSION = 'flight-1'
ORDER = 14
MAX_STEPS = 6000


def _mul(a, b, k):
    return sum(a[i] * b[k - i] for i in range(k + 1))


class _Pull:
    """Series of d / |d|^3 for a separation d that is itself a series, built one power at a time."""
    def __init__(self):
        self.d, self.square, self.u = ([], [], []), [], []

    def next(self, k, d):
        for a in range(3):
            self.d[a].append(d[a])
        self.square.append(sum(_mul(self.d[a], self.d[a], k) for a in range(3)))
        if k == 0:
            self.u.append(self.square[0] ** -1.5)
        else:
            self.u.append(sum((-1.5 * i - (k - i)) * self.square[i] * self.u[k - i] for i in range(1, k + 1))
                          / (k * self.square[0]))
        return [_mul(self.d[a], self.u, k) for a in range(3)]


def _series(gm, state):
    """state: [vessel, body 1, body 2, ...], each [x, y, z, vx, vy, vz] from the origin body. Returns the series."""
    x = [[[s[a], s[3 + a]] for a in range(3)] for s in state]
    n = len(state)
    to_vessel = [_Pull() for _ in range(n)]                # origin->vessel (0), vessel->body i
    to_body = [_Pull() for _ in range(n)]                  # origin->body i
    between = {(i, j): _Pull() for i in range(1, n) for j in range(i + 1, n)}
    for k in range(ORDER):
        pos = [[x[i][a][k] for a in range(3)] for i in range(n)]
        own = to_vessel[0].next(k, pos[0])
        near = [None] + [to_vessel[i].next(k, [pos[i][a] - pos[0][a] for a in range(3)]) for i in range(1, n)]
        far = [None] + [to_body[i].next(k, pos[i]) for i in range(1, n)]
        pair = {(i, j): between[(i, j)].next(k, [pos[j][a] - pos[i][a] for a in range(3)]) for i, j in between}
        for a in range(3):
            acc = [-gm[0] * own[a] + sum(gm[i] * (near[i][a] - far[i][a]) for i in range(1, n))]
            for i in range(1, n):
                acc.append(-(gm[0] + gm[i]) * far[i][a] +
                           sum(gm[j] * ((pair[(i, j)][a] if i < j else -pair[(j, i)][a]) - far[j][a])
                               for j in range(1, n) if j != i))
            x[0][a].append(acc[0] / ((k + 1) * (k + 2)))
            for i in range(1, n):
                x[i][a].append(acc[i] / ((k + 1) * (k + 2)))
    return x


def _at(c, t):
    value = 0.0
    for a in reversed(c):
        value = value * t + a
    return value


def _rate(c):
    return [k * c[k] for k in range(1, len(c))]


def _coast(gm, state, seconds, watch, stop_past, b):
    """Fly without engine. Returns the state after `seconds` (or where the flight stopped) and the closest pass."""
    t, best, steps = 0.0, None, 0
    body, radius = (watch['body'], watch['radius_m']) if watch else (None, 0.0)
    while True:
        b.charge('flight_step', 100)
        v, r = state[0], state[0][0:3]
        near = math.sqrt(math.dist(r, (0, 0, 0)) ** 3 / gm[0])
        for i in range(1, len(gm)):
            d = math.dist(r, state[i][0:3])
            near = min(near, math.sqrt(d ** 3 / gm[i]))
            if i == body:                                   # a fast pass needs shorter steps
                near = min(near, d / max(1.0, math.dist(v[3:6], state[i][3:6])))
        h = min(0.2 * near, 21600.0, seconds - t)
        x = _series(gm, state)
        if body is not None:
            def apart(u):
                return math.dist([_at(x[0][a], u) for a in range(3)], [_at(x[body][a], u) for a in range(3)])
            u = min((h * i / 8 for i in range(9)), key=apart)
            low, high = max(0.0, u - h / 8), min(h, u + h / 8)
            for _ in range(30):                             # narrow down on the closest moment within the step
                third = (high - low) / 3
                if apart(low + third) < apart(high - third):
                    high -= third
                else:
                    low += third
            u = (low + high) / 2
            if best is None or apart(u) - radius < best['height_m']:
                speed = math.dist([_at(_rate(x[0][a]), u) for a in range(3)],
                                  [_at(_rate(x[body][a]), u) for a in range(3)])
                best = {'height_m': apart(u) - radius, 'in_s': t + u, 'speed_m_s': speed}
        state = [[_at(s[a], h) for a in range(3)] + [_at(_rate(s[a]), h) for a in range(3)] for s in x]
        t, steps = t + h, steps + 1
        gone = best is not None and ((best['height_m'] < 0 and not stop_past) or
               (stop_past and math.dist(state[0][0:3], state[body][0:3]) - radius > best['height_m'] + 3e7))
        if t >= seconds - 1e-6 or gone or steps >= MAX_STEPS:
            return state, best, t, steps, t < seconds - 1e-6 and not gone


def heading(seen, way_of):
    """The unit direction a burn pushes in; seen: the vessel's position and speed from the reference body."""
    if way_of in ('against_body', 'retrograde'):
        way = [-x for x in seen[3:6]]
    elif way_of == 'prograde':
        way = seen[3:6]
    else:                                                   # normal: along r x v of the reference body
        r, v = seen[0:3], seen[3:6]
        way = [r[1] * v[2] - r[2] * v[1], r[2] * v[0] - r[0] * v[2], r[0] * v[1] - r[1] * v[0]]
        if way_of == 'antinormal':
            way = [-x for x in way]
    size = math.dist(way, (0, 0, 0))
    req(size > 0, 'Burn direction undefined at zero speed')
    return [w / size for w in way]


def _burn(gm, state, burn, watch, b, parts=12):
    """A burn cut into parts, each a push in the middle of a short coast. Returns state, mass left, seconds."""
    exhaust, thrust, mass, dv = burn['exhaust_m_s'], burn['thrust_n'], burn['mass_kg'], burn['dv_m_s']
    dry = burn.get('dry_kg', 0.0)                          # the ship without fuel: the engine cannot burn that
    short = dry > 0 and mass * math.exp(-dv / exhaust) < dry - 1e-9
    if short:
        dv = exhaust * math.log(max(1.0, mass / dry))
    seconds = mass * (1 - math.exp(-dv / exhaust)) * exhaust / thrust
    step = seconds / parts
    state, _, _, _, cut = _coast(gm, state, step / 2, watch, False, b)
    for part in range(parts):
        left = mass - thrust / exhaust * step
        push = exhaust * math.log(mass / left)
        s = state[0]
        way_of, ref = burn['direction'], burn.get('body', 0)
        # position and speed of the vessel as seen from the reference body
        seen = [s[a] - (state[ref][a] if ref else 0.0) for a in range(6)]
        way = heading(seen, way_of)
        nose = burn.get('nose_out_rad', 0.0)
        if nose:                                            # nose turned away from the origin body by this angle
            r = s[0:3]
            along = sum(r[a] * way[a] for a in range(3))
            out = [r[a] - along * way[a] for a in range(3)]
            n = math.dist(out, (0, 0, 0))
            way = [math.cos(nose) * way[a] + math.sin(nose) * out[a] / n for a in range(3)]
        for a in range(3):
            s[3 + a] += push * way[a]
        state, _, _, _, more = _coast(gm, state, step if part < parts - 1 else step / 2, watch, False, b)
        cut = cut or more
        mass = left
    return state, mass, seconds, short, cut


def _orbit(gm, state, watch):
    """The vessel's orbit round the watched body: low side and peak over its surface (peak None: it leaves)."""
    i, radius = watch['body'], watch['radius_m']
    d = [state[0][a] - state[i][a] for a in range(3)]
    w = [state[0][3 + a] - state[i][3 + a] for a in range(3)]
    r, v2, rv = math.dist(d, (0, 0, 0)), sum(x * x for x in w), sum(x * y for x, y in zip(d, w))
    e = [((v2 - gm[i] / r) * d[a] - rv * w[a]) / gm[i] for a in range(3)]
    ecc = math.dist(e, (0, 0, 0))
    h2 = r * r * v2 - rv * rv
    return {'low_m': h2 / gm[i] / (1 + ecc) - radius, 'peak_m': h2 / gm[i] / (1 - ecc) - radius if ecc < 1 else None,
            'ecc': ecc, 'distance_m': r, 'speed_m_s': math.sqrt(v2)}


def _angle(gm, state, i):
    """Degrees body i is ahead of the vessel, measured along the vessel's motion round the origin."""
    r, v, m = state[0][0:3], state[0][3:6], state[i][0:3]
    cross = lambda p, q: [p[1] * q[2] - p[2] * q[1], p[2] * q[0] - p[0] * q[2], p[0] * q[1] - p[1] * q[0]]
    n = cross(r, v)
    size = math.dist(n, (0, 0, 0))
    req(size > 0, 'Angle undefined')
    n = [x / size for x in n]
    flat = [m[a] - sum(m[c] * n[c] for c in range(3)) * n[a] for a in range(3)]
    inverse = 2 / math.dist(r, (0, 0, 0)) - sum(x * x for x in v) / gm[0]
    return (math.degrees(math.atan2(sum(cross(r, flat)[a] * n[a] for a in range(3)),
                                    sum(r[a] * flat[a] for a in range(3)))) % 360,
            2 * math.pi * math.sqrt(inverse ** -3 / gm[0]) if inverse > 0 else None)


def run(args, b):
    bodies, vessel, watch = args['bodies'], args['vessel'], args.get('watch')
    gm = [float(x['gm']) for x in bodies]
    req(all(g > 0 for g in gm), 'gm must be positive')
    req(all(('r' in x and 'v' in x) for x in bodies[1:]), 'Every body but the first needs r and v')
    if watch:
        req(1 <= watch['body'] < len(bodies), 'watch.body must name a body other than the origin')
    state = [[float(c) for c in vessel['r'] + vessel['v']]]
    state += [[float(c) for c in x['r'] + x['v']] for x in bodies[1:]]
    out = {}
    if watch:
        out['angle_deg'], out['period_s'] = _angle(gm, state, watch['body'])
    burn = args.get('burn')
    if burn:
        req(burn['exhaust_m_s'] > 0 and burn['thrust_n'] > 0 and burn['mass_kg'] > 0, 'Invalid engine or mass')
        req(0 <= burn.get('body', 0) < len(bodies), 'burn.body must name a body')
        if burn['direction'] == 'against_body':
            req(burn.get('body', 0) >= 1, 'against_body needs burn.body')
        state, mass, seconds, short, cut = _burn(gm, state, burn, watch, b)
        out['mass_kg'], out['burn_s'] = mass, seconds
        if short:
            out['dry'] = True
        if cut:
            out['cut_short'] = True
    state, best, elapsed, steps, cut = _coast(gm, state, float(args['seconds']), watch, args.get('stop_past', False), b)
    if cut:
        out['cut_short'] = True
    out.update({'vessel': {'r': state[0][0:3], 'v': state[0][3:6]},
                'bodies': [{'r': s[0:3], 'v': s[3:6]} for s in state[1:]], 'elapsed_s': elapsed, 'steps': steps})
    if watch:
        out['closest'], out['orbit'] = best, _orbit(gm, state, watch)
        i, radius = watch['body'], watch['radius_m']
        o = out['orbit']
        o['excess_m_s'] = (math.sqrt(max(0.0, o['speed_m_s'] ** 2 - 2 * gm[i] / o['distance_m'])))
        if best and 'capture_peak_m' in watch:              # braking needed at the closest pass to stay
            r, top = radius + max(0.0, best['height_m']), radius + watch['capture_peak_m']
            low, top = min(r, top), max(r, top)
            stay = math.sqrt(2 * gm[i] * (top if r == low else low) / (r * (low + top)))
            best['capture_dv_m_s'] = max(0.0, best['speed_m_s'] - stay)
    body = json.dumps({'version': VERSION, 'input': {k: v for k, v in args.items() if k != 'budget'}, 'output': out},
                      sort_keys=True, separators=(',', ':'), allow_nan=False)
    return {'status': 'computed', 'verification': 'floating point Taylor integration, not an exact proof',
            **out, 'receipt_sha256': hashlib.sha256(body.encode()).hexdigest()}
