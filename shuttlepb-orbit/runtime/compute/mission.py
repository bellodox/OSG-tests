# Copyright 2026 Vlad Bellomorski
# SPDX-License-Identifier: Apache-2.0
"""Mission calculations on top of flight.py (Compute.19): score against goal bands, forecast, rehearsal of one burn; Compute.20: the crew's
other sums (similarity features, orbit period, placing the ship, averages).

A `system` is what osg_flight takes: the bodies (the first is the origin, the second the target), the vessel and the
watch. Floating point, as flight.py is; not an exact proof."""
from __future__ import annotations
import hashlib
import json
import math
from collections import OrderedDict

import flight
from engine import req

VERSION = 'mission-1'
ROUTES = 8
_routes = OrderedDict()      # system -> {seconds: the system that much later}: a coast goes on from the nearest one


def error(values, bands):
    """How far outside the bands: 0 inside all of them."""
    return sum(max(0.0, t.get('min', -math.inf) - values[t['field']], values[t['field']] - t.get('max', math.inf))
               for t in bands)


def state_score(values, rules):
    """How far from the goal, in powers of ten: in orbit round the target is always nearer than on the way."""
    if values['moon_orbit']:
        return math.log10(1 + min(9e5, error(values, rules['reached'])))
    return rules['way_offset'] + math.log10(1 + error(values, rules['on_the_way']))


def _fly(system, seconds, b, burn=None, stop_past=False):
    args = {**system, 'seconds': seconds, 'stop_past': stop_past}
    if burn:
        args['burn'] = burn
    out = flight.run(args, b)
    after = {**system, 'vessel': out['vessel'],
             'bodies': [system['bodies'][0], *({**was, **now} for was, now in zip(system['bodies'][1:], out['bodies']))]}
    if out.get('cut_short'):                                 # every flight that starts from here inherits it
        after['cut_short'] = True
    return after, out


def _later(system, seconds, b):
    """The system `seconds` later without engine."""
    key = hashlib.sha256(json.dumps(system, sort_keys=True).encode()).hexdigest()
    known = _routes.setdefault(key, {0.0: system})
    _routes.move_to_end(key)
    while len(_routes) > ROUTES:
        _routes.popitem(last=False)
    start = max(t for t in list(known) if t <= seconds)
    if seconds > start:
        known[seconds] = _fly(known[start], seconds - start, b)[0]
    return known[seconds]


def _burn(system, burn, about_target):
    """The burn as osg_flight takes it: about the target when asked or when braking against it."""
    way, about = burn['direction'], about_target or burn['direction'] == 'against_target'
    out = {k: burn[k] for k in ('dv_m_s', 'mass_kg', 'thrust_n', 'exhaust_m_s', 'dry_kg') if k in burn}
    out.update(direction='against_body' if way == 'against_target' else way, body=1 if about else 0)
    if way == 'prograde' and not about:
        out['nose_out_rad'] = burn.get('nose_out_rad', 0.0)
    return out


def _near(system, near_m):
    return math.dist(system['vessel']['r'], system['bodies'][1]['r']) < near_m


def rehearse(a, b):
    """One burn: wait for its start, burn, and say what comes of it and how far that is from the goal."""
    system, start, x = a['system'], a['start'], a['start']['x']
    if start['mode'] == 'angle':                             # x: degrees the target is ahead when the burn starts
        out = _fly(system, 0.0, b)[1]
        angle, period = out['angle_deg'], out['period_s']
        req(period is not None, 'No period: not in a closed orbit round the origin')
        wait = (angle - x) % 360 / 360 * period
        while wait < start['lead_s']:
            wait += period
    elif start['mode'] == 'before_pass':                     # x: seconds before the closest pass
        wait = start['pass_in_s'] - x
    else:                                                    # x: seconds after the crew is ready
        wait = start['lead_s'] + x
    if wait < start['min_s']:
        return {'score': a['too_early'] + x, 'text': 'too early to get ready', 'wait_s': 0.0}
    before = _later(system, wait, b)
    about = a.get('about_target', False) or _near(before, a['near_m'])
    after, out = _fly(before, 0.0, b, _burn(before, a['burn'], about))
    unknown = {'score': None, 'text': 'the forecast was cut off before its end', 'wait_s': wait}
    if after.get('cut_short'):
        return unknown
    if out.get('dry'):
        return {'score': a['too_early'] + x, 'text': 'not enough fuel for it', 'wait_s': wait}
    made = {'wait_s': wait, 'burn_s': out['burn_s'], 'mass_kg': out['mass_kg'], 'after': after}
    if a['judge'] == 'pass':
        ahead = _fly(after, a['horizon_s'], b, stop_past=True)[1]
        if ahead.get('cut_short'):
            return unknown
        miss = ahead['closest']['height_m'] / 1000
        return {**made, 'score': error({'pass_km': miss}, a['bands']), 'text': f'passes {miss:.0f} km from the Moon\'s surface'}
    o = out['orbit']
    low, peak = o['low_m'] / 1000, (o['peak_m'] or 0) / 1000
    if o['ecc'] >= 1:
        return {**made, 'score': a['not_held'] + o['excess_m_s'], 'text': f'flies past, {o["excess_m_s"]:.0f} m/s too fast to stay'}
    return {**made, 'score': min(9e5, error({'pe_km': low, 'ap_km': peak}, a['bands'])), 'text': f'orbit {low:.0f} by {peak:.0f} km'}


def forecast(a, b):
    """Wait, burn if asked, and coast: where the target is now, the orbit round it, and the closest pass ahead."""
    system = a['system']
    if a.get('wait_s', 0) > 0:
        system = _later(system, a['wait_s'], b)
    burn = None
    if 'burn' in a:
        burn = _burn(system, a['burn'], a.get('about_target', False) or _near(system, a.get('near_m', 0.0)))
    after, now = _fly(system, 0.0, b, burn)
    ahead = _fly(after, a.get('horizon_s', 0.0), b, stop_past=True)[1]
    best = ahead['closest']
    flags = {k: True for k, on in (('dry', burn and now.get('dry')), ('cut_short', after.get('cut_short') or ahead.get('cut_short'))) if on}
    return {'tgt_dist_km': math.dist(after['vessel']['r'], after['bodies'][1]['r']) / 1000, 'pass_km': best['height_m'] / 1000, 'pass_in_s': best['in_s'], 'speed_m_s': best['speed_m_s'],
            'capture_m_s': best.get('capture_dv_m_s', 0.0), 'angle_deg': now['angle_deg'], 'period_s': now['period_s'],
            'orbit': now['orbit'], 'after': after, **flags, **({'burn_s': now['burn_s'], 'mass_kg': now['mass_kg']} if burn else {})}


def _spot(v):
    return (v[0], round(v[1], 4), round(v[2], 4))


def moves(a):
    """The untried changes to the best burn [direction, x, dv]: finer, then wider, until two kinds of change are open."""
    best, scale, tried = a['best'], a['scale'], {_spot(v) for v in a['tried']}
    for _ in range(12):                                      # once through every fineness, never for ever
        open_ = {}
        for name, move in a['moves'].items():
            sizes = {}
            for size, factor in a['sizes'].items():
                x, dv = (best[i + 1] + move[i] * a['unit'][i] * factor * scale for i in (0, 1))
                v = (best[0], x % 360 if a['wrap'] else x, dv)
                if all(a['low'][i] <= v[i + 1] <= a['high'][i] for i in (0, 1)) and _spot(v) not in tried:
                    sizes[size] = v
            if sizes:
                open_[name] = sizes
        for way in a['modes']:
            if way != best[0] and _spot((way, best[1], best[2])) not in tried:
                open_['point ' + way] = {'same': (way, best[1], best[2])}
        if len(open_) >= 2:
            break
        scale = scale / 3 if scale > 1e-3 else 3.0
    return {'open': open_}


def spread(a):
    """Up to eight untried burns spread evenly over every direction and the whole range of x and dv."""
    tried, n = {_spot(v) for v in a['tried']}, a['points']
    grid = [(way, *(a['low'][m] + (a['high'][m] - a['low'][m]) * i / (n + 1) for m, i in enumerate((i, j))))
            for way in a['modes'] for i in range(1, n + 1) for j in range(1, n + 1)]
    fresh = [v for v in grid if _spot(v) not in tried]
    return {'burns': fresh[len(a['tried']) % 7::7][:8] or fresh[:8]}


def _unit(a):
    n = math.sqrt(sum(x * x for x in a))
    return [x / n for x in a]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def place(v):
    """A circular orbit round the origin in the target's orbital plane, the target `ahead_deg` degrees ahead."""
    n, x = _unit(_cross(v['tgt_r'], v['tgt_v'])), _unit(v['tgt_r'])
    y, a = _cross(n, x), math.radians(-v['ahead_deg'])
    out = [math.cos(a) * x[i] + math.sin(a) * y[i] for i in range(3)]
    speed, forward = math.sqrt(v['gm'] / v['radius_m']), _cross(n, out)
    return {'r': [v['radius_m'] * c for c in out], 'v': [speed * c for c in forward]}


def period(v):
    """One revolution of an orbit with the given low and high side above a body."""
    axis = v['radius_m'] + 500.0 * (v['pe_km'] + v['ap_km'])
    return {'period_s': 2 * math.pi * math.sqrt(axis ** 3 / v['gm'])}


def features(v):
    """The numbers similar cases are found by, as parts of their scales."""
    f, s = v['state'], v['scales']
    if v['of'] == 'angle':                                   # a burn chosen by where the target is
        out = [f['distance_m'] / s['distance_m'], f['angle_deg'] / 360, f['fuel_kg'] / s['fuel_kg']]
    elif v['of'] == 'pass':                                  # a burn chosen by the pass ahead
        # pass height and distance by powers of ten (a far miss does not saturate), the time left, how far the target
        # is from the origin body, and on which side of the target the ship passes (the other side needs the other burn).
        # The ranges come from the rules, so that other bodies and distances need other rules, not other code.
        r = [a - b for a, b in zip(f['r'], f['tgt_r'])]
        w = [a - b for a, b in zip(f['v'], f['tgt_v'])]
        side = sum(a * b for a, b in zip(_cross(r, w), _cross(f['tgt_r'], f['tgt_v'])))
        out = [math.log10(1 + max(0.0, f['pass_km'])) / s['range_log10_km'], f['speed_m_s'] / s['pass_speed_m_s'],
               f['fuel_kg'] / s['fuel_kg'], math.log10(1 + math.hypot(*r) / 1000) / s['range_log10_km'],
               f['pass_in_s'] / s['time_s'], math.hypot(*f['tgt_r']) / s['target_m'],
               1.0 if side > 0 else 0.0]
    else:                                                    # a choice of action
        out = [round(min(1.0, max(0.0, x)), 4) for x in (
            f['tgt_dist_km'] * 1000 / s['distance_m'], f['ecc'], math.log10(1 + max(0.0, f['pass_km'])) / 6,
            f['capture_m_s'] / s['pass_speed_m_s'], f['fuel_kg'] / s['fuel_kg'], f['moon_orbit'])]
    return {'features': out, **({'turns': [1]} if v['of'] == 'angle' else {})}   # turns: parts of a full circle


def span(v):
    """How long to coast before looking again: a share of the time to the closest pass or, moving away after leaving,
    the time in which the distance grows by that share."""
    if v['receding'] and v['pass_in_s'] < 1:
        left = v['dist_km'] * 1000 / max(1.0, v['speed_m_s'])
    else:
        left = v['pass_in_s']
    return {'span_s': min(v['max_s'], max(60.0, v['share'] * left))}


def off(v):
    """Degrees between where the ship's nose points and where this burn has to push."""
    about = v['about_target'] or v['direction'] == 'against_target'
    seen = [a - (b if about else 0.0) for a, b in zip([*v['r'], *v['v']], [*v['tgt_r'], *v['tgt_v']])]
    way = flight.heading(seen, 'against_body' if v['direction'] == 'against_target' else v['direction'])
    along = sum(a * b for a, b in zip(_unit(v['nose']), way))
    return {'off_deg': math.degrees(math.acos(max(-1.0, min(1.0, along))))}


def mean(v):
    return {'mean': {name: sum(g) / len(g) for name, g in v['groups'].items() if g}}


SUMS = {'place': place, 'period': period, 'features': features, 'mean': mean, 'span': span, 'off': off}


def run(a, b):
    op = a['op']
    if op == 'score':
        req('values' in a and ('bands' in a or 'rules' in a), 'score needs values and bands or rules')
        out = {'error': error(a['values'], a['bands'])} if 'bands' in a else {'score': state_score(a['values'], a['rules'])}
    elif op in SUMS:
        req('values' in a, f'{op} needs values')
        out = SUMS[op](a['values'])
    elif op in ('moves', 'spread'):
        need = ('modes', 'low', 'high', 'tried') + (('best', 'scale', 'moves', 'sizes', 'unit', 'wrap') if op == 'moves' else ('points',))
        req(all(k in a for k in need), f'{op} needs {", ".join(need)}')
        out = moves(a) if op == 'moves' else spread(a)
    else:
        req('system' in a, f'{op} needs system')
        out = rehearse(a, b) if op == 'rehearse' else forecast(a, b)
    return {'status': 'computed', 'verification': 'floating point, not an exact proof', 'version': VERSION, **out}
