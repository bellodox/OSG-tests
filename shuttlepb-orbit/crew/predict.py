# SPDX-License-Identifier: Apache-2.0
"""Prediction tool of the crew: where would this plan go? Point mass over a rotating round Earth,
with the mass, engines and wing curves from ShuttlePB.cpp. It is a forecast, never evidence: only
the simulator decides what happened. `factors` scale drag and lift by what flights measured."""
import math

RE, GM = 6371010.0, 3.986004418e14
SPIN = 7.2921e-5 * RE * math.cos(math.radians(28.584))      # eastward ground speed at the pad
EMPTY, VEX, MAIN, HOVER = 500.0, 5e4, 3e4, 1.5e4
LOW_SIDE, CEILING = 200.0, 1e6                              # km, m: set from the goal
VLIFT = [-0.1, -0.5, -0.4, -0.1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, -0.2, -0.6, -0.6, -0.4, 0.2, 0.5, 0.9, 0.8,
         0.2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.1, 0.4, 0.5, 0.3, -0.1, -0.5]
LAYERS = [(0, 288.15, -0.0065, 101325.0), (11000, 216.65, 0.0, 22632.0), (20000, 216.65, 0.001, 5474.9),
          (32000, 228.65, 0.0028, 868.02), (47000, 270.65, 0.0, 110.91), (51000, 270.65, -0.0028, 66.939),
          (71000, 214.65, -0.002, 3.9564)]


def air(h):
    """US Standard Atmosphere 1976: density, speed of sound."""
    if h > 85000:
        return 7e-6 * math.exp(-(h - 85000) / 7000), 275.0
    for base in reversed(LAYERS):
        if h >= base[0] or base[0] == 0:
            break
    b, t0, lapse, p0 = base
    t = t0 + lapse * (h - b)
    p = p0 * (t / t0) ** (-9.80665 / (287.053 * lapse)) if lapse else p0 * math.exp(-9.80665 * (h - b) / (287.053 * t0))
    return p / (287.053 * t), math.sqrt(1.4 * 287.053 * t)


def wave(m):
    if m < 0.75:
        return 0.0
    if m < 1.0:
        return 0.04 * (m - 0.75) / 0.25
    return 0.04 if m < 1.1 else 0.04 * math.sqrt(0.21 / (m * m - 1))


def level(o):
    """Speed over the ground along the ship's own track, and what the planet's spin adds along it (scaled to
    the surface). The track is east only at the pad: an orbit from the Cape soon runs south-east and turns
    back, so the eastward speed alone misses up to 940 m/s of the orbital speed."""
    ve = o.get("veast", o.get("hspeed", 0.0))
    if "spin" in o:                                           # a state this module made
        return ve, o["spin"]
    if not o.get("orb_speed") or o.get("landed"):
        return ve, SPIN
    ground = o.get("hspeed", abs(ve))
    if ve < 0 and ground < 1000:
        ground = -ground
    vt = math.sqrt(max(0.0, o["orb_speed"] ** 2 - o["vspeed"] ** 2))
    return ground, (vt - ground) * RE / (RE + o["alt_m"])


def level_speed(o):
    """Horizontal speed in orbit terms (not turning with the planet)."""
    ground, spin = level(o)
    return ground + spin * (RE + o["alt_m"]) / RE


def track(o):
    """Compass heading of the path in orbit terms; 90 (east) at the pad."""
    if o.get("hspeed", 0) < 500 or "vnorth" not in o:
        return 90.0
    east = o["veast"] + 7.2921e-5 * (RE + o["alt_m"]) * math.cos(math.radians(o.get("lat", 28.584)))
    return math.degrees(math.atan2(east, o["vnorth"])) % 360


def orbit(h, vu, ve, spin=SPIN):
    """Periapsis and apoapsis altitude in km from altitude, climb and ground speed along the track."""
    r, vt = RE + h, ve + spin * (RE + h) / RE
    energy, ang = (vu * vu + vt * vt) / 2 - GM / r, r * vt
    if energy >= 0:
        return (r - RE) / 1000, 1e6
    a = -GM / (2 * energy)
    e = math.sqrt(max(0.0, 1 - ang * ang / (GM * a)))
    return (a * (1 - e) - RE) / 1000, (a * (1 + e) - RE) / 1000


def time_to_apoapsis(h, vu, ve, spin=SPIN):
    """Seconds to the next apoapsis, -1 if the path is open."""
    r, vt = RE + h, ve + spin * (RE + h) / RE
    energy = (vu * vu + vt * vt) / 2 - GM / r
    if energy >= 0:
        return -1.0
    a = -GM / (2 * energy)
    e = math.sqrt(max(0.0, 1 - (r * vt) ** 2 / (GM * a)))
    if e < 1e-6:
        return -1.0
    E = math.acos(max(-1.0, min(1.0, (1 - r / a) / e)))
    E = E if vu >= 0 else 2 * math.pi - E
    return ((math.pi - (E - e * math.sin(E))) % (2 * math.pi)) * math.sqrt(a ** 3 / GM)


def insertion_peak(o):
    """The same as foresee.insertion, worked out on the spot: the peak in km if the ship keeps burning along its
    path from here until it has orbital speed."""
    h, vr, fuel = o["alt_m"], o["vspeed"], o.get("fuel_kg", 600.0)
    if h < 20000 or vr <= 0 or fuel <= 0 or o.get("landed"):
        return None
    vt = level_speed(o)
    for _ in range(120):
        r = RE + h
        if vt * vt >= GM / r or fuel <= 0:
            break
        a, v = MAIN / (EMPTY + fuel), math.hypot(vr, vt)
        up = a * vr / v + vt * vt / r - GM / (r * r)
        along = a * vt / v - vr * vt / r
        h, vr, vt, fuel = h + vr * 5 + up * 12.5, vr + up * 5, vt + along * 5, fuel - MAIN / VEX * 5
    return orbit(h, vr, vt, 0.0)[1]


def forces(h, vu, ve, pitch):
    """Model drag and lift in newtons, and dynamic pressure."""
    v = math.hypot(vu, ve)
    rho, sound = air(h)
    q = 0.5 * rho * v * v
    if v <= 1 or q <= 0.01:
        return 0.0, 0.0, q
    aoa = (pitch - math.degrees(math.atan2(vu, ve)) + 180) % 360 - 180
    x = (aoa + 180) / 10
    i = min(35, int(x))
    cl = VLIFT[i] * (1 - (x - i)) + VLIFT[i + 1] * (x - i)
    w = wave(v / sound)
    cd = 0.03 + 0.4 * math.sin(math.radians(aoa)) ** 2 + cl * cl / (math.pi * 0.5) + w
    return q * (2.0 * cd + 1.5 * (0.03 + w)), q * 2.0 * cl, q


def band(h):
    return str(int(max(h, 0) // 5000 * 5))              # 5 km altitude bands


def measure(table, samples):
    """Add flown samples to the measured air table: the simulator's own drag and lift readings
    against the model's, per altitude band [drag read, drag model, lift read, lift model, samples]."""
    used = 0
    for s in samples:
        if s.get("landed") or "drag_n" not in s or s.get("rate", 0) > 0.05:      # steady flight only
            continue
        d, l, _ = forces(s["alt_m"], s["vspeed"], s.get("veast", s["hspeed"]), s["pitch"])
        if d < 20:
            continue
        row = table.setdefault(band(s["alt_m"]), [0.0, 0.0, 0.0, 0.0, 0])
        for k, x in enumerate((abs(s["drag_n"]), d, abs(s.get("lift_n", 0.0)), abs(l))):
            row[k] = round(row[k] + x)
        row[4] += 1
        used += 1
    return used


def air_factors(table):
    """Measured/model ratios for the forecast, where a band has enough samples."""
    ratio = lambda read, model: min(2.0, max(0.5, read / model)) if model > 200 else 1.0
    return {b: (ratio(r[0], r[1]), ratio(r[2], r[3])) for b, r in table.items() if r[4] >= 5}


def fly(stages, start, factors=None):
    """Fly policies from an observation. Returns the state at each stage end and the path."""
    h, vu = start["alt_m"], start["vspeed"]
    ve, spin = level(start)
    fuel, pitch, landed = start["fuel_kg"], start["pitch"], bool(start["landed"])
    t, ends, path, q = 0.0, [], [], 0.0
    factors = factors or {}
    pad = h
    for p in stages:
        ts, event, h0 = 0.0, None, h
        mode = int(p.get("mode", 0))
        east = math.sin(math.radians(p.get("heading", 90)))   # share of nose-forward thrust going east
        while event is None:
            dt = 0.25 if h < 90000 else 1.0
            k = min(1.0, ts / p["ramp_s"])
            want = p["pitch0"] + (p["pitch1"] - p["pitch0"]) * k
            if landed:          # on the wheels the nose rises only when RCS and elevator can lift the weight off them
                q0 = 0.5 * air(h)[0] * ve * ve
                load = (EMPTY + fuel) * 9.81 - HOVER * p["hover"] - q0 * 2.0 * VLIFT[18]
                if load * 1.5 <= 2400 + 1.05 * min(q0, 10000):
                    pitch += max(-15 * dt, min(15 * dt, want - pitch))
            else:
                pitch += max(-15 * dt, min(15 * dt, want - pitch))
            if mode in (3, 4):                                # prograde, retrograde: along the orbit velocity
                pitch = math.degrees(math.atan2(vu, ve + spin)) + (180 if mode == 4 else 0)
            elif mode == 2:
                pitch = 0.0
            th, side = math.radians(pitch), 1.0 if mode in (3, 4) else east
            on = fuel > 0
            fm, fh = MAIN * p["main"] * on, HOVER * p["hover"] * on
            mass = EMPTY + fuel
            if mode in (5, 6):                                # out of the orbit plane
                fm_in = 0.0
            else:
                fm_in = fm
            if mode in (3, 4):          # this autopilot rolls the ship 90 degrees: the hover engine pushes sideways
                fh_in = 0.0
            elif mode == 7:             # hold_altitude: the autopilot sets the hover engine to stay at h0
                climb = max(-20.0, min(20.0, -(h - h0) * 0.1))
                need = mass * (GM / (RE + h) ** 2 - (ve + spin) ** 2 / (RE + h) + climb - vu) - fm_in * math.sin(th)
                fh_in = fh = max(0.0, min(HOVER * on, need / max(0.3, math.cos(th))))
            else:
                fh_in = fh
            au = (fm_in * math.sin(th) + fh_in * math.cos(th)) / mass
            ae = (fm_in * math.cos(th) - fh_in * math.sin(th)) * side / mass
            v = math.hypot(vu, ve)
            d, l, q = forces(h, vu, ve, pitch)
            if d or l:
                kd, kl = factors.get(band(h), (1.0, 1.0))
                d, l = kd * d / mass, kl * l / mass
                au += (-d * vu + l * ve) / v
                ae += (-d * ve - l * vu) / v
            r, vt = RE + h, ve + spin * (RE + h) / RE
            au += vt * vt / r - GM / (r * r)
            ae -= vu * vt / r + vu * spin / RE               # keeps angular momentum, ground-relative
            if landed and au <= 0.01:   # rolling: wheel friction (coefficient 1) against the weight still on them
                au = min(au, 0.0)
                if abs(ve) <= 0.5 and abs(ae) <= -au:
                    ae, ve = 0.0, 0.0
                else:
                    ae -= math.copysign(-au, ve if abs(ve) > 0.5 else ae)
                au = 0.0
            elif landed:
                landed = False
            path.append((t, dt, h, vu, au))
            h += vu * dt + au * dt * dt / 2
            vu += au * dt
            ve += ae * dt
            fuel = max(0.0, fuel - (fm + fh) / VEX * dt)
            t += dt
            ts += dt
            pe, ap = orbit(h, vu, ve, spin)
            if h < 0:
                event = "hits_ground"
            elif fuel <= 0 and pe < LOW_SIDE:
                event = "fuel_empty"
            elif h > CEILING:
                event = "too_high"
            elif ts < 1:
                continue
            elif landed and ts >= 20 and abs(ve) < 1:
                event = "not_moving"
            elif p["max_dynp_pa"] and q > p["max_dynp_pa"]:
                event = "dynp_limit"
            elif not landed and vu < p["min_vspeed"]:
                event = "vspeed_limit"
            elif p["until_pe_km"] and pe >= p["until_pe_km"]:
                event = "periapsis_reached"
            elif p["until_ap_km"] and ap >= p["until_ap_km"]:
                event = "apoapsis_reached"
            elif p["until_alt_m"] and h >= p["until_alt_m"]:
                event = "altitude_reached"
            elif p.get("until_apt_s") and 0 <= time_to_apoapsis(h, vu, ve, spin) <= p["until_apt_s"]:
                event = "apoapsis_time_reached"
            elif ts >= p["max_s"]:
                event = "heartbeat"
        ends.append({"t": round(t, 1), "alt_m": round(h, 1), "vspeed": round(vu, 1), "hspeed": round(abs(ve), 1), "veast": round(ve, 1), "spin": spin,
                     "pitch": round(pitch, 1), "fuel_kg": round(fuel, 1), "pe_km": round(pe, 1),
                     "ap_km": round(ap, 1), "dynp_pa": round(q, 1), "landed": int(landed), "event": event})
        if event in ("hits_ground", "fuel_empty", "too_high") or pe >= LOW_SIDE:
            break
    return ends, path


def score(end):
    """Higher is closer to a 200 km orbit with apoapsis under 1000 km."""
    if end["event"] == "too_high" or end["ap_km"] >= 990:
        return -20000.0
    if end["pe_km"] >= 200:
        return 10000.0 - end["ap_km"]
    crash = 3000 if end["event"] == "hits_ground" else 0
    return end["pe_km"] - crash - (max(0.0, 200 - end["ap_km"]) * 10)
