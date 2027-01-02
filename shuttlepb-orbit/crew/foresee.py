# SPDX-License-Identifier: Apache-2.0
"""Where will the ship be? The forecast of the crew, solved with OSG Compute.

The motion over a round planet (gravity, turning frame, engine, falling mass, measured drag and lift) is
written as a power series in time; OSG Compute evaluates height, climb and level speed exactly
(osg_interval, about 1 ms per value). Above the air one series covers up to a minute; in the air a new one starts
every 5 s, with the drag and lift expected on the way as a cubic curve in time. A forecast, never evidence: the pilot compares each
one with what the ship then did and keeps the difference in OSG."""
import math
from fractions import Fraction

import numpy as np

import predict as P

ORDER = 14
SLEW = 15.0                                     # degrees per second the nose turns (hold mode)
TURN, NEAR = 5.0, 20.0                          # prograde/retrograde autopilot: deg/s, slowing within NEAR degrees
GATE = 30.0                                     # above 90 km the crew lights the engine only within GATE degrees


def pair(x):
    f = Fraction(x).limit_denominator(10 ** 12) if abs(x) > 1e-3 else Fraction(round(x * 10 ** 40), 10 ** 40)
    return [str(f.numerator), str(f.denominator)]


def series(r0, vr, vt, thrust, nose, sign, mass, burn, push):
    """Coefficients in time of radius and level speed. nose: fixed angle of the thrust above the horizon, or None
    for thrust along (sign 1) or against (-1) the orbital path. push: extra acceleration (up, along), as coefficients."""
    r, w = [r0, vr], [vt]
    per_mass = [thrust / mass * (burn / mass) ** k for k in range(ORDER + 1)]
    inv, slow = [1 / r0], []                     # 1/r, 1/speed

    def mul(a, b, k):
        return sum(a[i] * b[k - i] for i in range(k + 1))
    rd, speed2 = [], []
    for k in range(ORDER):
        if k:
            inv.append(-sum(r[i] * inv[k - i] for i in range(1, k + 1)) / r0)
        rd.append((k + 1) * r[k + 1])
        up = P.GM * -mul(inv, inv, k) + (push[0][k] if k < len(push[0]) else 0.0)
        along = push[1][k] if k < len(push[1]) else 0.0
        w2 = [mul(w, w, j) for j in range(k + 1)]
        up += mul(w2, inv, k)
        along -= mul([mul(rd, w, j) for j in range(k + 1)], inv, k)
        if thrust:
            if nose is None:
                speed2.append(mul(rd, rd, k) + w2[k])
                slow.append(speed2[0] ** -0.5 if k == 0 else
                            sum((i * -0.5 - (k - i)) * speed2[i] * slow[k - i] for i in range(1, k + 1)) / (k * speed2[0]))
                size = [mul(per_mass, slow, j) for j in range(k + 1)]
                up += sign * mul(size, rd, k)
                along += sign * mul(size, w, k)
            else:
                up += per_mass[k] * math.sin(nose)
                along += per_mass[k] * math.cos(nose)
        r.append(up / ((k + 1) * (k + 2)))
        w.append(along / (k + 1))
    return r[:ORDER + 1], w[:ORDER + 1]


def solve(call, coefficients, t):
    """Value of the series at time t, from OSG Compute."""
    at = pair(t)
    a = call("osg_interval", {"coefficients": [pair(c) for c in coefficients], "domain": [at, at]})
    low = a["receipt"]["body"]["bounds"][0]
    return int(low[0]) / int(low[1])


def air_push(h, vr, vt, spin, thrust, angle, sign, nose, mass, burn, step, factors):
    """Drag and lift met during the next seconds, as two cubic curves in time (acceleration up and along)."""
    def rates(x, t):
        h, vr, vt = x
        r, m = P.RE + h, mass - burn * t
        ground, a = vt - spin * r / P.RE, angle
        if a is None:
            a = math.atan2(vr, vt) + (math.pi if sign < 0 else 0)
        d, l, _ = P.forces(max(0.0, h), vr, ground, math.degrees(a) if angle is None else nose)
        kd, kl = factors.get(P.band(h), (1.0, 1.0))
        v = math.hypot(vr, ground) or 1.0
        up, along = (-kd * d * vr + kl * l * ground) / v / m, (-kd * d * ground - kl * l * vr) / v / m
        return (up, along), np.array([vr, thrust / m * math.sin(a) + up + vt * vt / r - P.GM / (r * r),
                                      thrust / m * math.cos(a) + along - vr * vt / r])
    n = max(4, math.ceil(step / 0.25))
    dt, x, times, met = step / n, np.array([h, vr, vt]), [], []
    for i in range(n + 1):
        push, k1 = rates(x, i * dt)
        times.append(i * dt)
        met.append(push)
        _, k2 = rates(x + k1 * dt, (i + 1) * dt)
        x = x + (k1 + k2) * dt / 2
    fit = np.polynomial.polynomial.polyfit(times, np.array(met), 3)
    return [float(c) for c in fit[:, 0]], [float(c) for c in fit[:, 1]]


def axes(pitch, off_track):
    """Unit vector along the track, up and across it."""
    p, a = math.radians(pitch), math.radians(off_track)
    return np.array([math.cos(p) * math.cos(a), math.sin(p), math.cos(p) * math.sin(a)])


def aim(vr, vt, sign):
    """Where the prograde (1) or retrograde (-1) autopilot points the nose."""
    path = math.atan2(vr, vt)
    return sign * np.array([math.cos(path), math.sin(path), 0.0])


def off_path(state, sign):
    """Degrees between the nose and where the autopilot would point it; 0 if the nose direction is not known."""
    if "heading" not in state:
        return 0.0
    ground, spin = P.level(state)
    want = aim(state["vspeed"], ground + spin * (P.RE + state["alt_m"]) / P.RE, sign)
    have = axes(state["pitch"], state["heading"] - P.track(state))
    return math.degrees(math.acos(max(-1.0, min(1.0, float(have @ want)))))


def insertion(call, state):
    """The peak in km if the ship keeps burning along its path from here until it has orbital speed: how steep
    the climb really is. Solved with OSG Compute, without air. None where that says nothing."""
    h, vr, fuel = state["alt_m"], state["vspeed"], state["fuel_kg"]
    if h < 20000 or vr <= 0 or fuel <= 0 or state.get("landed"):
        return None
    need = math.sqrt(P.GM / (P.RE + h)) - P.level_speed(state)
    if need <= 0:
        return state["ap_km"]
    f = {k: v for k, v in state.items() if k != "heading"}            # the nose is taken to be along the path
    for _ in range(3):                  # part of the thrust goes into the climb: burn again for what is missing
        need = math.sqrt(P.GM / (P.RE + f["alt_m"])) - P.level_speed(f)
        if need <= 20 or f["fuel_kg"] <= 0:
            break
        mass = P.EMPTY + f["fuel_kg"]
        seconds = mass * (1 - math.exp(-need / P.VEX)) * P.VEX / P.MAIN
        f = fly(call, f, (1, 0, 0, "prograde", 90), min(600.0, seconds), air=False)
        if f is None:
            return None
    return f["ap_km"]


def fly(call, start, spec, seconds, factors=None, ceiling=1e6, air=True):
    """State after flying one action for a while. spec: (main, hover, nose, mode, heading from the track's side).
    Returns None for what this method does not cover (on the wheels, hold_altitude and out-of-plane modes)."""
    main, hover, want, mode, heading = spec
    if start.get("landed") or mode not in ("hold", "level", "prograde", "retrograde"):
        return None
    h, vr = start["alt_m"], start["vspeed"]
    ground, spin = P.level(start)
    vt, fuel, pitch, t, event = ground + spin * (P.RE + h) / P.RE, start["fuel_kg"], start["pitch"], 0.0, "heartbeat"
    along = mode in ("prograde", "retrograde")
    sign = -1 if mode == "retrograde" else 1
    side = 1.0 if along else math.sin(math.radians(heading))
    off = first = off_path(start, sign) if along else 0.0       # the autopilot's turn onto the path
    if first > 3:
        have = axes(pitch, start["heading"] - P.track(start)) + (0.0, 0.0, 1e-3)    # never exactly opposite
    elif mode == "level":
        want = 0.0
    while t < seconds - 1e-9:
        turning = not along and abs(want - pitch) > 1
        step = min(seconds - t, 5.0 if h < 90000 and air else (20.0 if main or hover else 60.0))
        if turning:
            step = min(step, max(0.5, min(2.0, abs(want - pitch) / SLEW)))
        swing = None
        if along and off > 3:
            step = min(step, 2.0)
            left = max(0.0, off - min(TURN, off * TURN / NEAR) * step)
            mid, off = (off + left) / 2, left
            target = aim(vr, vt, sign)
            angle0 = math.radians(min(first, 175.0))
            done = 1 - mid / first
            swing = (math.sin((1 - done) * angle0) * have + math.sin(done * angle0) * target) / math.sin(angle0)
            swing /= np.linalg.norm(swing)
        nose = pitch
        if swing is not None:
            nose = pitch = math.degrees(math.asin(max(-1.0, min(1.0, float(swing[1])))))
        elif along:
            nose = pitch = math.degrees(math.atan2(vr, vt)) * sign
        elif turning:
            turn = max(-SLEW * step, min(SLEW * step, want - pitch))
            nose, pitch = pitch + turn / 2, pitch + turn
        else:
            nose = pitch = want
        lit = 0.0 if along and h > 90000 and swing is not None and mid > GATE else main
        main_n, hover_n = P.MAIN * lit, 0.0 if along else P.HOVER * hover
        burn = (P.MAIN * lit + (0.0 if along else P.HOVER * hover)) / P.VEX
        if burn and fuel < burn * step:
            step = max(0.05, fuel / burn)
            event = "fuel_empty"
        mass, push = P.EMPTY + fuel, ((), ())
        th = math.radians(nose)
        ax, ay = main_n * math.cos(th) * side - hover_n * math.sin(th), main_n * math.sin(th) + hover_n * math.cos(th)
        thrust, angle = (main_n, None) if along else (math.hypot(ax, ay), math.atan2(ay, ax))
        if along and math.hypot(vr, vt) < 3 * main_n / mass * step + 1:
            # the engine can take away all the speed within this step: "along the path" has no meaning then,
            # and the series would diverge. The nose stays where the path points at the start of the step.
            angle = math.atan2(vr, vt) + (math.pi if sign < 0 else 0)
        if swing is not None:
            ax, ay = main_n * float(swing[0]), main_n * float(swing[1])
            thrust, angle = math.hypot(ax, ay), math.atan2(ay, ax)
        if h < 90000 and air:
            push = air_push(h, vr, vt, spin, thrust, angle, sign, nose, mass, burn, step, factors or {})
        r, w = series(P.RE + h, vr, vt, thrust, angle, sign, mass, burn, push)
        try:
            h = solve(call, [r[0] - P.RE, *r[1:]], step)
            vr = solve(call, [(k + 1) * c for k, c in enumerate(r[1:])], step)
            vt = solve(call, w, step)
        except (KeyError, ValueError, OverflowError):   # OSG Compute takes no such numbers
            return None
        if not (abs(h) < 1e9 and abs(vr) < 1e5 and abs(vt) < 1e5):
            return None                                 # a series that diverged: not a forecast
        fuel = max(0.0, fuel - burn * step)
        t += step
        if h < 0:
            event = "hits_ground"
        elif h > ceiling:
            event = "too_high"
        if event != "heartbeat":
            break
    ground = vt - spin * (P.RE + h) / P.RE
    pe, ap = P.orbit(h, vr, ground, spin)
    return {"t": t, "alt_m": h, "vspeed": vr, "hspeed": abs(ground), "veast": ground, "spin": spin, "pitch": pitch,
            "fuel_kg": fuel, "pe_km": pe, "ap_km": ap, "landed": 0, "event": event}
