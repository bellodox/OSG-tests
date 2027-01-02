// SPDX-License-Identifier: Apache-2.0
// OrbitCrew, System 0: puts the crew's controls on a ShuttlePB and shows its cockpit. It does not fly.
// The simulator runs at clock speed (times the acceleration asked for) while System 1 flies. It is paused only
// while System 2 thinks: as long as the file "hold" lies beside cmd.txt (at most ORBIT_CMD_TIMEOUT seconds).
// obs.json is rewritten every 0.2 s with everything the cockpit shows, as numbers: the flight instruments, the
// control positions, the HUD markers and the screens ("screens": Surface, Orbit, Map, HSI, Landing, Docking,
// Align Planes, Sync Orbit, Transfer, Comms).
// cmd.txt holds command lines, "<attempt> name=value ...". A line moves only the controls it names; every other
// control stays where it was. A line written for an earlier attempt (before a reset) is not applied.
//   pitch yaw roll         stick, -1..1: nose up, nose left, right wing down (the signs of the rate readings)
//   main hover             throttle, 0..1               surf  control-surface switch, 0 or 1
//   rcs_forward rcs_up rcs_right   linear thrusters, -1..1
//   killrot level prograde retrograde normal antinormal holdalt   autopilot button, 1 press in, 0 release
//   ref tgt                reference and target on the screens (a name, "-" = the usual one)
//   nav1 nav2              radio receiver, MHz          undock=1
//   warp                   time acceleration, 1..1000; refused with an engine or the stick on, in the air or on
//                          the ground, and above 10 while the ship is rotating
// ORBIT_TARGET names the body of the goal (its instruments are added when it is not the Earth) and
// ORBIT_CEILING_KM the height above which the ship is put back on the pad.
// Save points: every observation carries the ship's state in the planet's rotating frame and its fuel.
// restore.txt, "<attempt> <kind> numbers...", puts that state back (kind 1), returns the ship to the pad (kind 0)
// or puts it at a position and speed in the non-turning axes with a fuel load (kind 2: flight time, 3, 3, kg);
// kind 3 moves the ceiling.
#define STRICT
#include <windows.h>
#include <algorithm>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <string>
#include "SpaceXpansesdk.h"

namespace {
constexpr double D2R = 3.14159265358979323846 / 180.0;
double clampd(double x, double lo, double hi) { return x < lo ? lo : (x > hi ? hi : x); }
constexpr double PI2 = 360.0 * D2R, GRAVITY = 6.67259e-11;

std::string fmt(const char* f, ...) {
  char b[700];
  va_list a;
  va_start(a, f);
  vsnprintf(b, sizeof b, f, a);
  va_end(a);
  return b;
}
std::string plain(std::string s) {       // a name as a JSON string
  for (char& c : s)
    if (c == '"' || c == '\\' || static_cast<unsigned char>(c) < 32) c = ' ';
  return s;
}
std::string objectName(OBJHANDLE h) {
  char n[64] = "";
  oapiGetObjectName(h, n, 63);
  return plain(n);
}

// A two-body orbit from position and speed about a body, in the simulator's axes.
struct Orbit {
  VECTOR3 n{}, r1{};              // orbit normal (V x R, as the simulator takes it), direction to the object
  double a = 0, e = 0, nu = 0, r = 0, v = 0, mu = 0;
  Orbit(const VECTOR3& R, const VECTOR3& V, double mu_) : mu(mu_) {
    r = length(R);
    v = length(V);
    const VECTOR3 h = crossp(V, R);
    n = h * (1.0 / (length(h) + 1e-12));
    r1 = R * (1.0 / r);
    a = r * mu / (2.0 * mu - r * v * v);
    const VECTOR3 ev = R * (1.0 / r - 1.0 / a) - V * (dotp(R, V) / mu);
    e = length(ev);
    if (e > 1e-7) {
      nu = acos(clampd(dotp(ev, R) / (e * r), -1, 1));
      if (dotp(R, V) < 0) nu = PI2 - nu;
    }
  }
  // Angle from the object to a direction in its plane, in the direction of motion.
  double ahead(const VECTOR3& d) const {
    const double x = acos(clampd(dotp(d, r1), -1, 1));
    return dotp(n, crossp(d, r1)) < 0 ? PI2 - x : x;
  }
  // Seconds until the object has moved that angle further; -1 if it never gets there.
  double after(double angle) const {
    const double to = fmod(nu + angle, PI2);
    if (e < 1.0) {
      auto mean = [&](double t) {
        const double E = 2.0 * atan2(sqrt(1 - e) * sin(t / 2), sqrt(1 + e) * cos(t / 2));
        return E - e * sin(E);
      };
      double d = fmod(mean(to) - mean(nu), PI2);
      return (d < 0 ? d + PI2 : d) / sqrt(mu / (a * a * a));
    }
    auto mean = [&](double t) {
      const double x = sqrt((e - 1) / (e + 1)) * tan(t / 2);
      if (std::fabs(x) >= 1) return std::nan("");
      const double H = 2.0 * atanh(x);
      return e * sinh(H) - H;
    };
    const double d = mean(to) - mean(nu);
    return d >= 0 ? d / sqrt(mu / (-a * a * a)) : -1.0;
  }
  double speedAt(double angle) const {
    const double p = a * (1 - e * e);
    return sqrt(mu / p * (1 + 2 * e * cos(nu + angle) + e * e));
  }
  double period() const { return e < 1.0 ? PI2 * sqrt(a * a * a / mu) : 0.0; }
};

// Where every control stands. A command changes only the ones it names.
struct Controls {
  double pitch = 0, yaw = 0, roll = 0, main = 0, hover = 0, surf = 1, rcsF = 0, rcsU = 0, rcsR = 0, warp = 1;
  char ref[64] = "-", tgt[64] = "-";     // the screens' reference and target; "-" = the usual one
};
const char* const BUTTONS[7] = {"killrot", "level", "prograde", "retrograde", "normal", "antinormal", "holdalt"};

class OrbitCrew : public oapi::Module {
public:
  explicit OrbitCrew(HINSTANCE h) : oapi::Module(h) {}

  void clbkSimulationStart(RenderMode) override {
    const char* d = getenv("ORBIT_IO");
    io = d && *d ? d : "io";
    const char* t = getenv("ORBIT_CMD_TIMEOUT");
    if (t && atof(t) > 0) holdMax = atof(t);
    const char* every = getenv("ORBIT_SAMPLE_S");
    if (every && atof(every) > 0) sampleS = atof(every);
    const char* top = getenv("ORBIT_CEILING_KM");
    if (top && atof(top) > 0) ceiling = atof(top) * 1000.0;
    const char* body = getenv("ORBIT_TARGET");
    if (body) target_ = body;
    log("start");
  }

  void clbkPreStep(double simt, double simdt, double) override {
    if (!v) {
      char name[] = "PB-01";
      OBJHANDLE h = oapiGetVesselByName(name);
      if (!h) return;
      v = oapiGetVesselInterface(h);
      pad = VESSELSTATUS2{};
      pad.version = 2;
      v->GetStatusEx(&pad);          // exact pad state, restored on every restart
      flightStart = simt;
    }
    hold(simt);
    if (restoring) { restore(simt); return; }   // DefSetStateEx is only safe before the state update
    accelerate();
    pace(simt);
    if (pending) restart(simt, pending);
    accelerations(simt);
    take(simt);                       // whatever the crew has sent since the last step
    readRestore();
    control(simt);
    publish(simt);
  }

  void clbkPostStep(double simt, double simdt, double) override {
    if (!v) return;
    if (!recording) record();      // every attempt is recorded for replay in the simulator
    if (simt >= nextSample) { append(io + "/samples.jsonl", state(simt)); nextSample = simt + sampleS; }
    check(simt, simdt);
  }

private:
  VESSEL* v = nullptr;
  VESSELSTATUS2 pad{};
  bool recording = false;
  Controls cmd;
  std::string io;
  ULONGLONG shown = 0;
  double holdMax = 1800, showFrom = 0, nextSample = 0, flightStart = 0, tiltedFor = 0, lastSpeed = 0;
  int attempt = 1;
  long seq = 0;
  double lastT = 0, lastGs = 0, lastVs = 0, acc = 0, vacc = 0;
  const char* pending = nullptr;
  std::string why_;
  bool airborne = false, wasAirborne = false, restoring = false, inertial = false;
  ULONGLONG liveWall = 0;
  double liveSim = 0, liveWarp = 1, ceiling = 1.0e6;
  std::string target_;
  static constexpr int SAVED = 20;      // flight time, position, velocity, attitude matrix, spin, fuel
  double target[SAVED] = {}, sampleS = 1.0;

  void log(const std::string& s) { oapiWriteLog(const_cast<char*>(("OrbitCrew " + s).c_str())); }
  static void append(const std::string& path, const std::string& line) {
    if (FILE* f = fopen(path.c_str(), "a")) { fputs(line.c_str(), f); fputc('\n', f); fclose(f); }
  }

  void accelerations(double simt) {
    VECTOR3 g = _V(0, 0, 0);
    v->GetGroundspeedVector(FRAME_HORIZON, g);
    const double gs = std::hypot(g.x, g.z);
    if (lastT > 0 && simt > lastT) { acc = (gs - lastGs) / (simt - lastT); vacc = (g.y - lastVs) / (simt - lastT); }
    lastT = simt;
    lastGs = gs;
    lastVs = g.y;
  }

  // HUD marker: how far above and left of the nose a direction lies, in degrees.
  std::string mark(const char* name, const VECTOR3& local) {
    return fmt("\"%s\":[%.2f,%.2f],", name, atan2(local.y, std::hypot(local.x, local.z)) / D2R,
               atan2(-local.x, local.z) / D2R);
  }

  // What the HUD and the cockpit screens show, for the reference and target the crew has selected.
  std::string screens() {
    OBJHANDLE ref = oapiGetGbodyByName(cmd.ref);
    if (!ref) ref = v->GetSurfaceRef();
    OBJHANDLE tgt = oapiGetObjectByName(cmd.tgt);
    if (!tgt && !target_.empty()) tgt = oapiGetGbodyByName(const_cast<char*>(target_.c_str()));
    if (tgt == ref) tgt = nullptr;
    const OBJHANDLE me = v->GetHandle();
    VECTOR3 r, w;
    oapiGetRelativePos(me, ref, &r);
    oapiGetRelativeVel(me, ref, &w);
    const double mu = GRAVITY * (oapiGetMass(ref) + v->GetMass()), R = oapiGetSize(ref);
    const Orbit ship(r, w, mu);
    MATRIX3 Rm;
    v->GetRotationMatrix(Rm);
    std::string s = fmt(",\"screens\":{\"surface\":{\"acc\":%.3f,\"vacc\":%.3f},", fin(acc), fin(vacc));

    // HUD
    VECTOR3 sv = _V(0, 0, 0);
    v->GetGroundspeedVector(FRAME_LOCAL, sv);
    const VECTOR3 pro = tmul(Rm, w), nml = tmul(Rm, ship.n);
    std::string hud = mark("prograde", pro) + mark("retrograde", pro * -1.0) + mark("normal", nml) +
                      mark("antinormal", nml * -1.0) + mark("surface_velocity", sv);
    if (tgt) {
      VECTOR3 to;
      oapiGetRelativePos(tgt, me, &to);
      hud += mark("target", tmul(Rm, to));
    }
    hud.pop_back();
    s += "\"hud_up_left_deg\":{" + hud + "},";

    // Orbit
    ELEMENTS el{};
    ORBITPARAM p{};
    v->GetElements(ref, el, &p, 0, FRAME_EQU);
    const bool closed = el.e < 1.0;
    s += fmt("\"orbit\":{\"ref\":\"%s\",\"sma_km\":%.2f,\"ecc\":%.5f,\"inc_deg\":%.3f,\"lan_deg\":%.3f,"
             "\"true_anomaly_deg\":%.3f,\"radius_km\":%.3f,\"speed\":%.2f,\"pe_km\":%.2f,\"ap_km\":%.2f,"
             "\"pet_s\":%.1f,\"apt_s\":%.1f,\"period_s\":%.1f},",
             objectName(ref).c_str(), fin(el.a / 1000), fin(el.e), fin(el.i / D2R), fin(el.theta / D2R),
             fin(p.TrA / D2R), ship.r / 1000, ship.v, fin((p.PeD - R) / 1000),
             closed ? fin((p.ApD - R) / 1000) : 0.0, fin(p.PeT), closed ? fin(p.ApT) : 0.0, closed ? fin(p.T) : 0.0);

    // Target: Orbit, Align Planes, Sync Orbit and Transfer
    if (tgt) {
      VECTOR3 tr, tw;
      oapiGetRelativePos(tgt, ref, &tr);
      oapiGetRelativeVel(tgt, ref, &tw);
      const Orbit o(tr, tw, mu);
      const VECTOR3 d = tr - r, dv = tw - w;
      const double dist = length(d);
      const VECTOR3 flat = tr - ship.n * dotp(tr, ship.n);
      s += fmt("\"target\":{\"name\":\"%s\",\"dist_km\":%.3f,\"rel_speed\":%.2f,\"range_rate\":%.2f,"
               "\"sma_km\":%.2f,\"ecc\":%.5f,\"pe_radius_km\":%.2f,\"period_s\":%.1f,\"phase_deg\":%.3f,",
               objectName(tgt).c_str(), dist / 1000, length(dv), fin(dotp(d, dv) / dist), fin(o.a / 1000),
               fin(o.e), fin(o.a * (1 - o.e) / 1000), fin(o.period()),
               fin(ship.ahead(flat * (1.0 / (length(flat) + 1e-12))) / D2R));
      const double rel = acos(clampd(dotp(ship.n, o.n), -1, 1));
      s += fmt("\"rel_inc_deg\":%.3f", rel / D2R);
      const VECTOR3 line = crossp(ship.n, o.n);
      if (length(line) > 1e-6) {
        const VECTOR3 an = line * (1.0 / length(line));
        double thrust = 0;
        for (DWORD i = 0; i < v->GetGroupThrusterCount(THGROUP_MAIN); ++i)
          thrust += v->GetThrusterMax0(v->GetGroupThruster(THGROUP_MAIN, i));
        const VECTOR3 node[2] = {an, an * -1.0};
        const char* name[2] = {"ascending_node", "descending_node"};
        for (int i = 0; i < 2; ++i) {
          const double mine = ship.ahead(node[i]), its = o.ahead(node[i]);
          const double need = ship.speedAt(mine) * rel;
          s += fmt(",\"%s\":{\"ahead_deg\":%.3f,\"ship_s\":%.1f,\"target_s\":%.1f,\"plane_dv\":%.2f,"
                   "\"burn_s\":%.1f,\"burn\":\"%s\"}",
                   name[i], mine / D2R, fin(ship.after(mine)), fin(o.after(its)), fin(need),
                   fin(need * v->GetMass() / thrust), i == 0 ? "antinormal" : "normal");
        }
      }
      s += "},";
    }

    // Map: bases of the reference body
    double lon = 0, lat = 0, rad = 0;
    v->GetEquPos(lon, lat, rad);
    std::string bases;
    const DWORD nb = oapiGetBaseCount(ref);
    for (DWORD i = 0; i < nb; ++i) {
      OBJHANDLE h = oapiGetBaseByIndex(ref, static_cast<int>(i));
      double blon = 0, blat = 0;
      oapiGetBaseEquPos(h, &blon, &blat);
      const double dl = blon - lon;
      const double dist = acos(clampd(sin(lat) * sin(blat) + cos(lat) * cos(blat) * cos(dl), -1, 1)) * R;
      const double brg = atan2(sin(dl) * cos(blat), cos(lat) * sin(blat) - sin(lat) * cos(blat) * cos(dl)) / D2R;
      bases += fmt("%s[\"%s\",%.3f,%.3f,%.1f,%.1f]", i ? "," : "", objectName(h).c_str(), blon / D2R, blat / D2R,
                   dist / 1000, brg < 0 ? brg + 360 : brg);
    }
    s += "\"map_bases_lon_lat_km_bearing\":[" + bases + "],";

    // Comms, HSI, Landing, Docking: what the two receivers are tuned to and picking up
    std::string radios;
    for (DWORD n = 0; n < v->GetNavCount(); ++n) {
      radios += fmt("%s{\"mhz\":%.2f", n ? "," : "", 108.0 + 0.05 * v->GetNavChannel(n));
      if (NAVHANDLE h = v->GetNavSource(n)) {
        NAVDATA nd{};
        oapiGetNavData(h, &nd);
        char descr[128] = "";
        oapiGetNavDescr(h, descr, 127);
        VECTOR3 g, loc, hor, my;
        oapiGetNavPos(h, &g);
        v->GetGlobalPos(my);
        v->Global2Local(g, loc);
        v->HorizonRot(loc, hor);
        const double dist = length(g - my), brg = atan2(hor.x, hor.z) / D2R;
        static const char* kind[] = {"none", "VOR", "VTOL", "ILS", "IDS", "XPDR"};
        radios += fmt(",\"type\":\"%s\",\"station\":\"%s\",\"dist_km\":%.3f,\"bearing\":%.1f,\"elevation\":%.2f",
                      nd.type <= TRANSMITTER_XPDR ? kind[nd.type] : "?", plain(descr).c_str(), dist / 1000,
                      brg < 0 ? brg + 360 : brg, asin(clampd(hor.y / (length(hor) + 1e-9), -1, 1)) / D2R);
        if (nd.type == TRANSMITTER_ILS) radios += fmt(",\"runway_dir\":%.1f", nd.ils.appdir / D2R);
      }
      radios += "}";
    }
    const bool docked = v->DockCount() > 0 && v->GetDockStatus(v->GetDockHandle(0));
    s += "\"radios\":[" + radios + "]," + fmt("\"docked\":%d}", docked ? 1 : 0);
    return s;
  }

  void orbit(double& peKm, double& apKm) {
    OBJHANDLE ref = v->GetSurfaceRef();
    double pe = 0, ap = 0, R = oapiGetSize(ref);
    v->GetPeDist(pe);
    v->GetApDist(ap);
    peKm = (pe - R) / 1000.0;
    apKm = (ap - R) / 1000.0;
  }

  double tiltDeg() {
    VECTOR3 up;
    v->HorizonRot(_V(0, 1, 0), up);
    return acos(clampd(up.y, -1, 1)) / D2R;
  }

  // Start or stop the simulator's flight recorder, as a player does with Ctrl-C.
  static void recorderKey() {
    DWORD ctrl[1] = {OAPI_KEY_LCONTROL};
    oapiSimulateBufferedKey(OAPI_KEY_C, ctrl, 1);
  }
  void record() {
    recorderKey();
    recording = true;
  }
  // Stop and give the recording of the finished attempt its own name (the recorder reuses one name).
  void keepRecording() {
    if (!recording) return;
    recorderKey();
    recording = false;
    const char* run = getenv("ORBIT_RUN");
    char name[200];
    snprintf(name, sizeof name, "%s-a%03d", run && *run ? run : "attempt", attempt);
    if (!MoveFileA("Flights\\orbit", (std::string("Flights\\") + name).c_str()))
      log(std::string("recording not renamed: ") + name);
    MoveFileA("Scenarios\\Playback\\orbit.scn", (std::string("Scenarios\\Playback\\") + name + ".scn").c_str());
  }

  static double fin(double x) { return std::isfinite(x) ? x : 0.0; }

  // What the Orbit and Transfer MFDs show when a player selects the goal's body as reference.
  std::string towards() {
    if (target_.empty()) return "";
    OBJHANDLE body = oapiGetGbodyByName(const_cast<char*>(target_.c_str()));
    if (!body || body == pad.rbody) return "";
    ELEMENTS el{};
    ORBITPARAM p{};
    v->GetElements(body, el, &p, 0, FRAME_EQU);
    VECTOR3 r = _V(0, 0, 0), w = _V(0, 0, 0);
    v->GetRelativePos(body, r);
    v->GetRelativeVel(body, w);
    const double d = length(r), R = oapiGetSize(body);
    char b[400];
    snprintf(b, sizeof b,
      ",\"tgt\":\"%s\",\"tgt_dist_km\":%.2f,\"tgt_alt_km\":%.2f,\"tgt_speed\":%.2f,\"tgt_climb\":%.2f,"
      "\"tgt_ecc\":%.5f,\"tgt_pe_km\":%.2f,\"tgt_ap_km\":%.2f,\"tgt_pet_s\":%.1f",
      target_.c_str(), d / 1000.0, (d - R) / 1000.0, fin(length(w)), fin(dotp(r, w) / d), fin(el.e),
      fin((p.PeD - R) / 1000.0), el.e < 1.0 ? fin((p.ApD - R) / 1000.0) : 0.0, fin(p.PeT));
    return std::string(b) + vectors(body);
  }

  // Where the ship, the goal's body and the Sun are, as the Map and Transfer MFDs draw them: metres and m/s
  // from the planet of the pad, in the simulator's non-turning ecliptic axes.
  std::string vectors(OBJHANDLE body) {
    VECTOR3 r = _V(0, 0, 0), w = r, m = r, mv = r, s = r, sv = r;
    v->GetRelativePos(pad.rbody, r);
    v->GetRelativeVel(pad.rbody, w);
    oapiGetRelativePos(body, pad.rbody, &m);
    oapiGetRelativeVel(body, pad.rbody, &mv);
    OBJHANDLE sun = oapiGetGbodyByName(const_cast<char*>("Sun"));
    if (sun) {
      oapiGetRelativePos(sun, pad.rbody, &s);
      oapiGetRelativeVel(sun, pad.rbody, &sv);
    }
    VECTOR3 nose = _V(0, 0, 0);
    v->GlobalRot(_V(0, 0, 1), nose);     // where the main engine pushes, in the same axes
    char b[800];
    snprintf(b, sizeof b,
      ",\"nose\":[%.6f,%.6f,%.6f],\"r\":[%.1f,%.1f,%.1f],\"v\":[%.4f,%.4f,%.4f],\"tgt_r\":[%.0f,%.0f,%.0f],\"tgt_v\":[%.5f,%.5f,%.5f],"
      "\"sun_r\":[%.0f,%.0f,%.0f],\"sun_v\":[%.4f,%.4f,%.4f]",
      nose.x, nose.y, nose.z, r.x, r.y, r.z, w.x, w.y, w.z, m.x, m.y, m.z, mv.x, mv.y, mv.z, s.x, s.y, s.z, sv.x, sv.y, sv.z);
    return b;
  }

  // The instruments of the Surface and Orbit MFDs that are not already in state().
  std::string instruments() {
    OBJHANDLE ref = v->GetSurfaceRef();
    ELEMENTS el{};
    ORBITPARAM p{};
    v->GetElements(ref, el, &p, 0, FRAME_EQU);
    VECTOR3 orb, w, T = _V(0, 0, 0), L = _V(0, 0, 0), D = _V(0, 0, 0);
    v->GetRelativeVel(ref, orb);
    v->GetAngularVel(w);
    v->GetThrustVector(T);
    v->GetLiftVector(L);
    v->GetDragVector(D);
    double lon = 0, lat = 0, rad = 0;
    v->GetEquPos(lon, lat, rad);
    int nav = 0;
    for (int m = NAVMODE_KILLROT; m <= NAVMODE_HOLDALT; ++m)
      if (v->GetNavmodeState(m)) nav |= 1 << (m - 1);
    const bool closed = el.e < 1.0;
    char b[900];
    snprintf(b, sizeof b,
      ",\"mach\":%.3f,\"static_pa\":%.2f,\"air_density\":%.6g,\"temp_k\":%.1f,\"slip\":%.2f,"
      "\"lon\":%.4f,\"lat\":%.4f,\"orb_speed\":%.2f,\"sma_km\":%.2f,\"ecc\":%.5f,\"inc_deg\":%.3f,"
      "\"lan_deg\":%.3f,\"argpe_deg\":%.3f,\"true_anomaly_deg\":%.3f,\"period_s\":%.1f,"
      "\"apt_s\":%.1f,\"pet_s\":%.1f,\"thrust_n\":%.0f,\"lift_n\":%.0f,\"drag_n\":%.0f,"
      "\"pitch_rate\":%.3f,\"yaw_rate\":%.3f,\"roll_rate\":%.3f,\"autopilot\":%d",
      fin(v->GetMachNumber()), fin(v->GetAtmPressure()), fin(v->GetAtmDensity()), fin(v->GetAtmTemperature()),
      fin(v->GetSlipAngle() / D2R), fin(lon / D2R), fin(lat / D2R), fin(length(orb)), fin(el.a / 1000.0),
      fin(el.e), fin(el.i / D2R), fin(el.theta / D2R), fin((el.omegab - el.theta) / D2R), fin(p.TrA / D2R),
      closed ? fin(p.T) : 0.0, closed ? fin(p.ApT) : 0.0, fin(p.PeT), fin(length(T)), fin(length(L)),
      fin(length(D)), fin(w.x / D2R), fin(w.y / D2R), fin(w.z / D2R), nav);
    return b;
  }

  std::string state(double simt) {
    VECTOR3 vel = _V(0, 0, 0), w;
    v->GetGroundspeedVector(FRAME_HORIZON, vel);   // x east, y up, z north
    v->GetAngularVel(w);
    double pe, ap, hdg = 0;
    orbit(pe, ap);
    oapiGetHeading(v->GetHandle(), &hdg);
    char b[900];
    snprintf(b, sizeof b,
      "{\"seq\":%ld,\"attempt\":%d,\"t\":%.2f,\"flight_t\":%.2f,\"alt_m\":%.1f,\"vspeed\":%.2f,"
      "\"hspeed\":%.2f,\"veast\":%.2f,\"vnorth\":%.2f,\"aoa\":%.2f,\"airspeed\":%.2f,\"pitch\":%.2f,\"bank\":%.2f,\"heading\":%.2f,\"tilt\":%.2f,"
      "\"rate\":%.3f,\"fuel_kg\":%.2f,\"mass_kg\":%.2f,\"pe_km\":%.2f,\"ap_km\":%.2f,"
      "\"dynp_pa\":%.1f,\"landed\":%d,\"main\":%.2f,\"hover\":%.2f,\"restart\":\"%s\"",
      seq, attempt, simt, simt - flightStart, v->GetAltitude(), vel.y, std::hypot(vel.x, vel.z),
      vel.x, vel.z, v->GetAOA() / D2R,
      v->GetAirspeed(), v->GetPitch() / D2R, v->GetBank() / D2R, hdg / D2R, tiltDeg(), length(w),
      v->GetFuelMass(), v->GetMass(), pe, ap, v->GetDynPressure(), v->GroundContact() ? 1 : 0,
      v->GetThrusterGroupLevel(THGROUP_MAIN), v->GetThrusterGroupLevel(THGROUP_HOVER), why_.c_str());
    return std::string(b) + positions() + instruments() + towards() + "}";
  }

  // Where the controls stand, as a crew member sees and feels them.
  std::string positions() {
    return fmt(",\"stick\":[%.2f,%.2f,%.2f],\"surfaces\":%.0f,\"rcs\":[%.2f,%.2f,%.2f],\"warp\":%.0f,"
               "\"warp_asked\":%.0f,\"ref\":\"%s\",\"tgt_selected\":\"%s\"",
               cmd.pitch, cmd.yaw, cmd.roll, cmd.surf, cmd.rcsF, cmd.rcsU, cmd.rcsR, oapiGetTimeAcceleration(),
               cmd.warp, plain(cmd.ref).c_str(), plain(cmd.tgt).c_str());
  }

  static MATRIX3 transposed(const MATRIX3& m) {
    MATRIX3 t = {m.m11, m.m21, m.m31, m.m12, m.m22, m.m32, m.m13, m.m23, m.m33};
    return t;
  }

  // The ship's state relative to the turning planet, so it can be put back at any later time.
  std::string savePoint(double simt) {
    MATRIX3 R, Rv;
    oapiGetRotationMatrix(pad.rbody, &R);
    v->GetRotationMatrix(Rv);
    VECTOR3 rp, rv, w;
    v->GetRelativePos(pad.rbody, rp);
    v->GetRelativeVel(pad.rbody, rv);
    v->GetAngularVel(w);
    const VECTOR3 p = tmul(R, rp), q = tmul(R, rv);
    const MATRIX3 A = mul(transposed(R), Rv);
    char b[900];
    snprintf(b, sizeof b,
      ",\"save\":[%.2f,%.3f,%.3f,%.3f,%.5f,%.5f,%.5f,%.10f,%.10f,%.10f,%.10f,%.10f,%.10f,%.10f,%.10f,%.10f,"
      "%.7f,%.7f,%.7f,%.4f]",
      simt - flightStart, p.x, p.y, p.z, q.x, q.y, q.z, A.m11, A.m12, A.m13, A.m21, A.m22, A.m23, A.m31,
      A.m32, A.m33, w.x, w.y, w.z, v->GetFuelMass());
    return b;
  }

  void restore(double simt) {
    append(io + "/restarts.jsonl", state(simt));
    log("restore");
    keepRecording();
    const double* x = target;
    MATRIX3 R;
    oapiGetRotationMatrix(pad.rbody, &R);
    const MATRIX3 A = {x[7], x[8], x[9], x[10], x[11], x[12], x[13], x[14], x[15]};
    const MATRIX3 Rv = mul(R, A);
    VESSELSTATUS2 s{};
    s.version = 2;
    v->GetStatusEx(&s);
    s.flag = VS_THRUSTRESET;
    s.status = 0;
    s.rbody = pad.rbody;
    if (inertial) {          // position and speed as given, in the non-turning axes: a parking orbit
      s.rpos = _V(x[1], x[2], x[3]);
      s.rvel = _V(x[4], x[5], x[6]);
      s.vrot = _V(0, 0, 0);
    } else {
      s.rpos = mul(R, _V(x[1], x[2], x[3]));
      s.rvel = mul(R, _V(x[4], x[5], x[6]));
      s.arot = _V(atan2(Rv.m23, Rv.m33), -asin(clampd(Rv.m13, -1, 1)), atan2(Rv.m12, Rv.m11));
      s.vrot = _V(x[16], x[17], x[18]);
    }
    v->DefSetStateEx(&s);
    v->SetPropellantMass(v->GetPropellantHandleByIndex(0), inertial ? x[7] : x[19]);
    surfaces(0, 0, 0);
    release();
    cmd = Controls{};
    pending = nullptr;
    restoring = false;
    why_ = "restored";
    showFrom = simt + 0.001;      // one step later the state is in force
    shown = 0;
    ++attempt;
    flightStart = simt - x[0];
    tiltedFor = lastSpeed = lastT = acc = vacc = 0;
    airborne = wasAirborne = false;
  }

  // A restore request for the current attempt.
  void readRestore() {
    const std::string path = io + "/restore.txt";
    FILE* f = fopen(path.c_str(), "r");
    if (!f) return;
    long n = 0;
    int kind = -1, k = 0;
    double x[SAVED];
    if (fscanf(f, "%ld %d", &n, &kind) == 2)
      while (k < SAVED && fscanf(f, "%lf", &x[k]) == 1) ++k;
    fclose(f);
    remove(path.c_str());
    if (n != attempt) return;
    if (kind == 0) pending = "rewind";
    else if (kind == 3 && k == 1) ceiling = x[0] * 1000.0;     // the next goal lies higher; nothing else changes
    else if ((kind == 1 && k == SAVED) || (kind == 2 && k == 8)) {
      inertial = kind == 2;
      std::copy(x, x + k, target);
      restoring = true;
    }
  }

  // Time acceleration only where it is safe for the simulation: engines and stick off, out of the air.
  void accelerate() {
    const bool calm = cmd.main <= 0 && cmd.hover <= 0 && cmd.pitch == 0 && cmd.yaw == 0 && cmd.roll == 0 &&
                      (v->GroundContact() || v->GetAltitude() > 1.0e5);
    double want = calm ? cmd.warp : 1.0;
    // Rotation left over when the steps turn long grows until the ship's state is no longer a number, so strong
    // acceleration is refused until the crew has stopped the rotation.
    if (want > 10.0) {
      VECTOR3 w;
      v->GetAngularVel(w);
      if (length(w) > 0.002) want = 10.0;
    }
    if (oapiGetTimeAcceleration() != want) oapiSetTimeAcceleration(want);
  }

  // Keep the simulator at clock speed (times the acceleration in force), never faster.
  void pace(double simt) {
    const ULONGLONG now = GetTickCount64();
    const double warp = oapiGetTimeAcceleration();
    const double ahead = liveWall ? (simt - liveSim) / warp - (now - liveWall) / 1000.0 : 0.0;
    if (!liveWall || warp != liveWarp || ahead < -0.5 || ahead > 5.0) { liveWall = now; liveSim = simt; liveWarp = warp; return; }
    if (ahead > 0.02) Sleep(static_cast<DWORD>(ahead * 1000.0));
  }

  // The pause while System 2 thinks. The instruments stay on; the ship and the clock stand still.
  void hold(double simt) {
    const std::string path = io + "/hold";
    const auto asked = [&] { return GetFileAttributesA(path.c_str()) != INVALID_FILE_ATTRIBUTES; };
    if (!asked()) return;
    log("paused for System 2");
    const ULONGLONG t0 = GetTickCount64();
    while (asked()) {
      if (GetTickCount64() - t0 >= holdMax * 1000.0) {
        log("pause limit reached, flying on");
        remove(path.c_str());
        break;
      }
      publish(simt);
      Sleep(10);
    }
    log("pause over");
  }

  // The instruments never stop: the crew finds them as they are now, whenever it looks.
  void publish(double simt) {
    const ULONGLONG now = GetTickCount64();
    if (simt < showFrom || now - shown < 200) return;
    shown = now;
    ++seq;
    std::string s = state(simt);
    s.insert(s.size() - 1, screens());
    s.insert(s.size() - 1, bodies());
    s.insert(s.size() - 1, savePoint(simt));
    const std::string obs = io + "/obs.json", tmp = io + "/obs.tmp";
    if (FILE* f = fopen(tmp.c_str(), "w")) { fputs(s.c_str(), f); fclose(f); }
    MoveFileExA(tmp.c_str(), obs.c_str(), MOVEFILE_REPLACE_EXISTING);   // if a reader holds it, the next one lands
  }

  // The bodies that can be chosen as reference or target.
  std::string bodies() {
    std::string s = ",\"bodies\":[";
    for (DWORD i = 0; i < oapiGetGbodyCount(); ++i)
      s += fmt("%s\"%s\"", i ? "," : "", objectName(oapiGetGbodyByIndex(static_cast<int>(i))).c_str());
    return s + "]";
  }

  // Take the command lines the crew has written, if any.
  void take(double simt) {
    const std::string in = io + "/cmd.txt", got = io + "/cmd.taken";
    if (!MoveFileExA(in.c_str(), got.c_str(), MOVEFILE_REPLACE_EXISTING)) return;
    if (FILE* f = fopen(got.c_str(), "r")) {
      char line[1024];
      while (fgets(line, sizeof line, f)) apply(simt, line);
      fclose(f);
    }
    remove(got.c_str());
  }

  void apply(double simt, const std::string& line) {
    std::istringstream words(line);
    long n = 0;
    if (!(words >> n)) return;
    std::string ignored, word;
    const bool stale = n != attempt;
    const struct { const char* name; double* at; double lo, hi; } lever[] = {
        {"pitch", &cmd.pitch, -1, 1},     {"yaw", &cmd.yaw, -1, 1},       {"roll", &cmd.roll, -1, 1},
        {"main", &cmd.main, 0, 1},        {"hover", &cmd.hover, 0, 1},    {"surf", &cmd.surf, 0, 1},
        {"rcs_forward", &cmd.rcsF, -1, 1},{"rcs_up", &cmd.rcsU, -1, 1},   {"rcs_right", &cmd.rcsR, -1, 1},
        {"warp", &cmd.warp, 1, 1000}};
    while (!stale && words >> word) {
      const size_t eq = word.find('=');
      const std::string name = word.substr(0, eq), value = eq == std::string::npos ? "" : word.substr(eq + 1);
      char* end = nullptr;
      const double x = strtod(value.c_str(), &end);
      const bool number = !value.empty() && !*end && std::isfinite(x);
      bool done = false;
      if (name == "ref" || name == "tgt") {
        char* at = name == "ref" ? cmd.ref : cmd.tgt;
        strncpy(at, value.empty() ? "-" : value.c_str(), 63);
        at[63] = 0;
        done = true;
      }
      for (const auto& l : lever)
        if (number && name == l.name) { *l.at = clampd(x, l.lo, l.hi); done = true; }
      for (int m = 0; m < 7; ++m)
        if (number && name == BUTTONS[m]) { button(m + 1, x > 0); done = true; }
      if (number && (name == "nav1" || name == "nav2")) {
        const DWORD i = name == "nav1" ? 0 : 1;
        if (i < v->GetNavCount()) {
          v->SetNavChannel(i, static_cast<DWORD>(clampd((x - 108.0) / 0.05 + 0.5, 0, 639)));
          done = true;
        }
      }
      if (number && name == "undock") {
        if (x > 0 && v->DockCount() > 0) v->Undock(0);
        done = true;
      }
      if (!done) ignored += (ignored.empty() ? "" : " ") + word;
    }
    std::string record = state(simt);     // the full record of what was sent, and what came of it
    record.insert(record.size() - 1,
                  ",\"command\":\"" + plain(line) + "\",\"stale\":" + (stale ? "1" : "0") + ",\"ignored\":\"" +
                  plain(ignored) + "\"");
    append(io + "/samples.jsonl", record);
  }

  // One autopilot button. Pressing Hold Altitude again while it is on would move its height, so it is not pressed.
  // The simulator itself releases the buttons that exclude each other.
  void button(int mode, bool in) {
    if (in && !v->GetNavmodeState(mode)) v->ActivateNavmode(mode);
    if (!in && v->GetNavmodeState(mode)) v->DeactivateNavmode(mode);
  }
  void release() {
    for (int m = NAVMODE_KILLROT; m <= NAVMODE_HOLDALT; ++m) button(m, false);
  }

  void surfaces(double pitch, double yaw, double roll) {
    v->SetControlSurfaceLevel(AIRCTRL_ELEVATOR, pitch, true);
    v->SetControlSurfaceLevel(AIRCTRL_RUDDER, -yaw, true);      // yaw is positive to the left
    v->SetControlSurfaceLevel(AIRCTRL_AILERON, roll, true);
  }

  void control(double simt) {
    v->SetThrusterGroupLevel(THGROUP_MAIN, cmd.main);
    if (!v->GetNavmodeState(NAVMODE_HOLDALT)) v->SetThrusterGroupLevel(THGROUP_HOVER, cmd.hover);
    const THGROUP_TYPE lin[3][2] = {{THGROUP_ATT_FORWARD, THGROUP_ATT_BACK}, {THGROUP_ATT_UP, THGROUP_ATT_DOWN},
                                    {THGROUP_ATT_RIGHT, THGROUP_ATT_LEFT}};
    const double push[3] = {cmd.rcsF, cmd.rcsU, cmd.rcsR};
    for (int i = 0; i < 3; ++i)
      for (int d = 0; d < 2; ++d)
        v->SetThrusterGroupLevel(lin[i][d], clampd(d ? -push[i] : push[i], 0, 1));

    // The autopilot buttons 1 to 6 fly the attitude themselves. Manual and Hold Altitude leave it to the stick.
    for (int m = NAVMODE_KILLROT; m < NAVMODE_HOLDALT; ++m)
      if (v->GetNavmodeState(m)) { surfaces(0, 0, 0); return; }
    // The linear groups above have just reset every RCS thruster; rotation is added on top of them.
    // +pitch = nose up, +yaw = nose left, +roll = right wing down.
    const double stick[3] = {cmd.pitch, cmd.yaw, cmd.roll};
    const THGROUP_TYPE plus[3] = {THGROUP_ATT_PITCHUP, THGROUP_ATT_YAWLEFT, THGROUP_ATT_BANKRIGHT};
    const THGROUP_TYPE minus[3] = {THGROUP_ATT_PITCHDOWN, THGROUP_ATT_YAWRIGHT, THGROUP_ATT_BANKLEFT};
    for (int i = 0; i < 3; ++i)
      v->IncThrusterGroupLevel(stick[i] >= 0 ? plus[i] : minus[i], std::fabs(stick[i]));
    const double g = cmd.surf;
    surfaces(cmd.pitch * g, cmd.yaw * g, cmd.roll * g);
  }

  void check(double simt, double simdt) {
    const bool ground = v->GroundContact();
    const double alt = v->GetAltitude(), speed = v->GetAirspeed(), flight = simt - flightStart;
    if (!ground && alt > 3.0) { airborne = true; wasAirborne = true; }
    double pe, ap;
    orbit(pe, ap);
    tiltedFor = ground && tiltDeg() > 60.0 ? tiltedFor + simdt : 0.0;
    const char* why = nullptr;
    if (tiltedFor >= 10.0) why = "tipped_over";
    else if (ground && airborne && lastSpeed > 10.0) why = "hard_impact";
    else if (ground && wasAirborne && flight > 60.0) why = "landed_again";
    // without fuel a flight is lost: short of 200 km over the planet of the pad, and on an impact course elsewhere
    else if (v->GetFuelMass() <= 0.0 && pe < (v->GetSurfaceRef() == pad.rbody ? 200.0 : 0.0)) why = "fuel_empty";
    else if (alt > ceiling) why = "too_high";
    if (ground) airborne = false;
    lastSpeed = speed;
    if (why && !pending) pending = why;
  }

  void restart(double simt, const char* why) {
    append(io + "/restarts.jsonl", state(simt));
    log(std::string("restart: ") + why);
    keepRecording();
    VESSELSTATUS2 s = pad;
    s.flag = VS_THRUSTRESET;
    v->DefSetStateEx(&s);
    PROPELLANT_HANDLE tank = v->GetPropellantHandleByIndex(0);
    v->SetPropellantMass(tank, v->GetPropellantMaxMass(tank));
    pending = nullptr;
    release();
    cmd = Controls{};
    why_ = why;
    showFrom = simt + 1.0;        // the reset applies first; the instruments show the pad a second later
    ++attempt;
    flightStart = simt;
    tiltedFor = lastSpeed = lastT = acc = vacc = 0;
    airborne = wasAirborne = false;
  }
};
OrbitCrew* instance;
}  // namespace

DLLCLBK void InitModule(HINSTANCE dll) { instance = new OrbitCrew(dll); oapiRegisterModule(instance); }
DLLCLBK void ExitModule(HINSTANCE) { delete instance; instance = nullptr; }
