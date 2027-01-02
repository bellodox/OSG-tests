// SPDX-License-Identifier: Apache-2.0
// OrbitCrew, System 0: executes one bounded policy at a time on a ShuttlePB, every physics step,
// with what a player has: main and hover throttle, the stick (RCS and control surfaces), linear RCS
// and the autopilot modes. No artificial forces, no trajectory solver. A policy runs until
// an end condition, a limit or its heartbeat; that event is published and the crew is asked again.
// While training, the simulation is held while the crew decides. A command with live = 1 flies for real:
// the simulator runs at clock speed, never waits, and the reply is applied when it arrives.
// warp > 1 asks for time acceleration on a coast; it is refused with an engine on, in the air or on the ground.
// ORBIT_TARGET names the body of the goal (its instruments are added when it is not the Earth) and
// ORBIT_CEILING_KM the height above which the ship is put back on the pad.
// Save points: every observation carries the ship's state in the planet's rotating frame and its fuel.
// restore.txt beside cmd.txt puts that state back (kind 1), returns the ship to the pad (kind 0) or puts it at a
// position and speed in the non-turning axes with a fuel load (kind 2: flight time, 3, 3, kg).
#define STRICT
#include <windows.h>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <string>
#include "SpaceXpansesdk.h"

namespace {
constexpr double D2R = 3.14159265358979323846 / 180.0;
double clampd(double x, double lo, double hi) { return x < lo ? lo : (x > hi ? hi : x); }

// Pitch ramps from pitch0 to pitch1 over ramp_s. until_* and max_dynp are off when 0.
struct Command {
  double pitch0 = 0, pitch1 = 0, ramp = 1, heading = 90, main = 0, hover = 0, maxS = 10,
         untilAlt = 0, untilAp = 0, untilPe = 0, maxDynp = 0, minVs = -1e9,
         mode = 0, bank = 0, rcsF = 0, rcsU = 0, rcsR = 0, untilApT = 0, live = 0, warp = 1;
};

class OrbitCrew : public oapi::Module {
public:
  explicit OrbitCrew(HINSTANCE h) : oapi::Module(h) {}

  void clbkSimulationStart(RenderMode) override {
    const char* d = getenv("ORBIT_IO");
    io = d && *d ? d : "io";
    const char* t = getenv("ORBIT_CMD_TIMEOUT");
    timeout = t ? atof(t) : 900.0;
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
    if (restoring) { restore(simt); return; }   // DefSetStateEx is only safe before the state update
    accelerate();
    if (cmd.live > 0) pace(simt); else liveWall = 0;
    if (pending) restart(simt, pending);
    if (restored) { event = "restored"; restored = false; }   // one step later the state is in force
    if (awaiting) take(simt);          // live: the ship flies on until the crew's answer is there
    else {
      if (!event) event = ended(simt);
      if (event) decide(simt);
    }
    control(simt);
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
  Command cmd;
  std::string io, lastReason;
  double timeout = 900, policyStart = 0, nextSample = 0, flightStart = 0, tiltedFor = 0, lastSpeed = 0;
  int attempt = 1;
  long seq = 0;
  const char* pending = nullptr;
  const char* event = "start";
  std::string why_;
  bool airborne = false, wasAirborne = false, restoring = false, restored = false, inertial = false;
  bool awaiting = false, routine = false;
  std::string basis;
  ULONGLONG liveWall = 0;
  double liveSim = 0, liveWarp = 1, ceiling = 1.0e6;
  std::string target_;
  static constexpr int SAVED = 20;      // flight time, position, velocity, attitude matrix, spin, fuel
  double target[SAVED] = {}, sampleS = 1.0;

  void log(const std::string& s) { oapiWriteLog(const_cast<char*>(("OrbitCrew " + s).c_str())); }
  static void append(const std::string& path, const std::string& line) {
    if (FILE* f = fopen(path.c_str(), "a")) { fputs(line.c_str(), f); fputc('\n', f); fclose(f); }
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
      if (v->GetNavmodeState(m)) nav = m;
    const bool closed = el.e < 1.0;
    char b[900];
    snprintf(b, sizeof b,
      ",\"mach\":%.3f,\"static_pa\":%.2f,\"air_density\":%.6g,\"temp_k\":%.1f,\"slip\":%.2f,"
      "\"lon\":%.4f,\"lat\":%.4f,\"orb_speed\":%.2f,\"sma_km\":%.2f,\"ecc\":%.5f,\"inc_deg\":%.3f,"
      "\"lan_deg\":%.3f,\"argpe_deg\":%.3f,\"true_anomaly_deg\":%.3f,\"period_s\":%.1f,"
      "\"apt_s\":%.1f,\"pet_s\":%.1f,\"thrust_n\":%.0f,\"lift_n\":%.0f,\"drag_n\":%.0f,"
      "\"pitch_rate\":%.3f,\"yaw_rate\":%.3f,\"roll_rate\":%.3f,\"navmode\":%d",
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
    return std::string(b) + instruments() + towards() + "}";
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
    setMode(0);
    cmd = Command{};
    pending = nullptr;
    awaiting = false;
    restoring = false;
    restored = true;
    lastReason = "restored";
    ++attempt;
    flightStart = simt - x[0];
    tiltedFor = lastSpeed = 0;
    airborne = wasAirborne = false;
    policyStart = simt;
    event = nullptr;
  }

  // A restore request written with the command of this observation.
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
    if (n != seq) return;
    if (kind == 0) pending = "rewind";
    else if (kind == 3 && k == 1) ceiling = x[0] * 1000.0;     // the next goal lies higher; nothing else changes
    else if ((kind == 1 && k == SAVED) || (kind == 2 && k == 8)) {
      inertial = kind == 2;
      std::copy(x, x + k, target);
      restoring = true;
    }
  }

  // Time acceleration only where a player may use it safely: engines off, out of the air.
  void accelerate() {
    const bool calm = cmd.main <= 0 && cmd.hover <= 0 && (v->GroundContact() || v->GetAltitude() > 1.0e5);
    double want = calm ? cmd.warp : 1.0;
    // Rotation left over when the steps turn long grows until the ship's state is no longer a number. As a player
    // does, press Kill Rotation and wait for it before accelerating time.
    if (want > 10.0 && oapiGetTimeAcceleration() <= 10.0) {
      VECTOR3 w;
      v->GetAngularVel(w);
      if (length(w) > 0.002) { v->ActivateNavmode(NAVMODE_KILLROT); want = 1.0; }
      else if (cmd.mode == 0) v->DeactivateNavmode(NAVMODE_KILLROT);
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

  // Publish the observation. While training, wait for the matching command file.
  void decide(double simt) {
    ++seq;
    why_ = lastReason;
    const std::string obs = io + "/obs.json", tmp = io + "/obs.tmp";
    basis = state(simt);
    std::string s = basis;
    s.insert(s.size() - 1, std::string(",\"event\":\"") + event + "\"");
    routine = std::string(event) == "heartbeat";     // reflex checks are not logged one by one
    if (!routine) append(io + "/samples.jsonl", s);
    s.insert(s.size() - 1, savePoint(simt));     // only the observation carries the save point
    if (FILE* f = fopen(tmp.c_str(), "w")) { fputs(s.c_str(), f); fclose(f); }
    for (int i = 0; i < 50 && !MoveFileExA(tmp.c_str(), obs.c_str(), MOVEFILE_REPLACE_EXISTING); ++i)
      Sleep(20);   // the reader may hold the old file for a moment
    lastReason.clear();
    event = nullptr;
    if (cmd.live > 1) {      // live = 2: a timed command. Its time is up: engines off, real time, autopilot kept.
      cmd.main = cmd.hover = cmd.rcsF = cmd.rcsU = cmd.rcsR = 0;
      cmd.warp = 1;
    }
    if (cmd.live > 0) { awaiting = true; return; }
    const ULONGLONG t0 = GetTickCount64();
    int polls = 0;
    while (!take(simt)) {
      if ((GetTickCount64() - t0) >= timeout * 1000.0) {
        log("command timeout, keeping previous command");
        policyStart = simt;
        applied(false);
        break;
      }
      if (++polls < 4000) SwitchToThread(); else Sleep(2);   // reflex answers arrive within milliseconds
    }
  }

  // Apply the reply to the last observation, if it is there.
  bool take(double simt) {
    const std::string in = io + "/cmd.txt";
    FILE* f = fopen(in.c_str(), "r");
    if (!f) return false;
    long n = 0;
    Command c;
    const int k = fscanf(f, "%ld %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf", &n,
                         &c.pitch0, &c.pitch1, &c.ramp, &c.heading, &c.main, &c.hover, &c.maxS, &c.untilAlt,
                         &c.untilAp, &c.untilPe, &c.maxDynp, &c.minVs,
                         &c.mode, &c.bank, &c.rcsF, &c.rcsU, &c.rcsR, &c.untilApT, &c.live, &c.warp);
    fclose(f);
    if (k < 19 || n != seq) return false;      // a reply to an older observation is stale
    c.pitch0 = clampd(c.pitch0, -90, 90);
    c.pitch1 = clampd(c.pitch1, -90, 90);
    c.ramp = clampd(c.ramp, 1, 600);
    c.main = clampd(c.main, 0, 1);
    c.hover = clampd(c.hover, 0, 1);
    c.maxS = clampd(c.maxS, 0.2, 3600);
    c.mode = std::floor(clampd(c.mode, 0, 8));
    c.bank = clampd(c.bank, -180, 180);
    c.rcsF = clampd(c.rcsF, -1, 1);
    c.rcsU = clampd(c.rcsU, -1, 1);
    c.rcsR = clampd(c.rcsR, -1, 1);
    c.warp = clampd(c.warp, 1, 1000);
    cmd = c;
    setMode(static_cast<int>(c.mode));
    awaiting = false;
    readRestore();
    policyStart = simt;
    applied(true);
    return true;
  }

  // Second record of an observation: the exact action applied to it.
  void applied(bool got) {
    if (routine) return;
    char a[600];
    snprintf(a, sizeof a, ",\"applied\":{\"pitch0\":%.2f,\"pitch1\":%.2f,\"ramp_s\":%.1f,\"heading\":%.1f,"
             "\"main\":%.2f,\"hover\":%.2f,\"max_s\":%.1f,\"mode\":%.0f,\"bank\":%.1f,\"rcs_forward\":%.2f,"
             "\"rcs_up\":%.2f,\"rcs_right\":%.2f,\"live\":%.0f,\"warp\":%.0f,\"fresh\":%d}",
             cmd.pitch0, cmd.pitch1, cmd.ramp, cmd.heading, cmd.main, cmd.hover, cmd.maxS, cmd.mode, cmd.bank,
             cmd.rcsF, cmd.rcsU, cmd.rcsR, cmd.live, cmd.warp, got ? 1 : 0);
    std::string s = basis;
    s.insert(s.size() - 1, a);
    append(io + "/samples.jsonl", s);
  }

  // Which end condition or limit of the running policy has fired, if any.
  const char* ended(double simt) {
    const double t = simt - policyStart;
    if (t < (cmd.maxS < 1.0 ? cmd.maxS : 1.0) - 1e-6) return nullptr;
    double pe, ap;
    orbit(pe, ap);
    VECTOR3 vel = _V(0, 0, 0);
    v->GetGroundspeedVector(FRAME_HORIZON, vel);
    if (cmd.maxDynp > 0 && v->GetDynPressure() > cmd.maxDynp) return "dynp_limit";
    if (!v->GroundContact() && vel.y < cmd.minVs) return "vspeed_limit";
    if (cmd.untilPe > 0 && pe >= cmd.untilPe) return "periapsis_reached";
    if (cmd.untilAp > 0 && ap >= cmd.untilAp) return "apoapsis_reached";
    if (cmd.untilAlt > 0 && v->GetAltitude() >= cmd.untilAlt) return "altitude_reached";
    if (cmd.untilApT > 0) {
      ELEMENTS el{};
      ORBITPARAM p{};
      v->GetElements(v->GetSurfaceRef(), el, &p, 0, FRAME_EQU);
      if (el.e < 1.0 && p.ApT <= cmd.untilApT) return "apoapsis_time_reached";
    }
    if (t >= 20.0 && v->GroundContact() && std::hypot(vel.x, vel.z) < 1.0) return "not_moving";
    return t >= cmd.maxS ? "heartbeat" : nullptr;
  }

  void setMode(int mode) {
    for (int m = NAVMODE_KILLROT; m <= NAVMODE_HOLDALT; ++m)
      if (m != mode) v->DeactivateNavmode(m);
    if (mode && mode <= NAVMODE_HOLDALT) v->ActivateNavmode(mode);
  }

  void surfaces(double pitch, double yaw, double roll) {
    v->SetControlSurfaceLevel(AIRCTRL_ELEVATOR, pitch, true);
    v->SetControlSurfaceLevel(AIRCTRL_RUDDER, -yaw, true);      // yaw is positive to the left
    v->SetControlSurfaceLevel(AIRCTRL_AILERON, roll, true);
  }

  void control(double simt) {
    v->SetThrusterGroupLevel(THGROUP_MAIN, cmd.main);
    if (static_cast<int>(cmd.mode) != NAVMODE_HOLDALT) v->SetThrusterGroupLevel(THGROUP_HOVER, cmd.hover);
    const THGROUP_TYPE lin[3][2] = {{THGROUP_ATT_FORWARD, THGROUP_ATT_BACK}, {THGROUP_ATT_UP, THGROUP_ATT_DOWN},
                                    {THGROUP_ATT_RIGHT, THGROUP_ATT_LEFT}};
    const double push[3] = {cmd.rcsF, cmd.rcsU, cmd.rcsR};
    for (int i = 0; i < 3; ++i)
      for (int d = 0; d < 2; ++d)
        v->SetThrusterGroupLevel(lin[i][d], clampd(d ? -push[i] : push[i], 0, 1));

    // Under strong time acceleration one step lasts seconds: steering by the stick would overshoot further each step.
    // The step still in force decides, as it stays long for a frame after the acceleration is lowered.
    const bool hurried = cmd.warp > 10.0 && cmd.main <= 0 && cmd.hover <= 0 && v->GetAltitude() > 1.0e5;
    if ((cmd.mode == 0 && hurried) || ((cmd.mode == 0 || cmd.mode == 8) && oapiGetSimStep() > 0.15)) {
      surfaces(0, 0, 0);
      return;
    }

    if (cmd.mode > 0 && cmd.mode <= NAVMODE_HOLDALT) {      // the autopilot flies the attitude, as when a player presses its button
      surfaces(0, 0, 0);
      return;
    }
    // The linear groups above have just reset every RCS thruster; rotation is added on top of them.
    const THGROUP_TYPE rot[] = {THGROUP_ATT_PITCHUP, THGROUP_ATT_PITCHDOWN, THGROUP_ATT_YAWLEFT,
                                THGROUP_ATT_YAWRIGHT, THGROUP_ATT_BANKLEFT, THGROUP_ATT_BANKRIGHT};
    // On the ground the stick is used only for a take-off roll (main engine on or nose commanded up).
    if (cmd.mode == 0 && v->GroundContact() && cmd.main <= 0 && cmd.pitch1 <= 1) { surfaces(0, 0, 0); return; }

    const double k = clampd((simt - policyStart) / cmd.ramp, 0, 1);
    const double th = (cmd.pitch0 + (cmd.pitch1 - cmd.pitch0) * k) * D2R, ps = cmd.heading * D2R;
    const double cb = cos(cmd.bank * D2R), sb = sin(cmd.bank * D2R);      // bank > 0: right wing down
    VECTOR3 f, u, w;
    v->HorizonInvRot(_V(cos(th) * sin(ps), sin(th), cos(th) * cos(ps)), f);
    v->HorizonInvRot(_V(-sin(th) * sin(ps) * cb + cos(ps) * sb, cos(th) * cb,
                        -sin(th) * cos(ps) * cb - sin(ps) * sb), u);
    // Mode 8: nose against the motion relative to the goal's body, as a player steers by hand from its Orbit MFD.
    // The retrograde button cannot do this: it stays with the body the flight started from.
    if (cmd.mode == 8 && !target_.empty()) {
      OBJHANDLE body = oapiGetGbodyByName(const_cast<char*>(target_.c_str()));
      if (body) {
        VECTOR3 rel;
        MATRIX3 Rm;
        v->GetRelativeVel(body, rel);
        v->GetRotationMatrix(Rm);
        const VECTOR3 against = tmul(Rm, rel) * (-1.0 / length(rel));
        f = against.z < 0 ? _V(0, against.y >= 0 ? 1.0 : -1.0, 0) : against;   // behind: pitch round first
        u = _V(0, 1, 0);
      }
    }
    v->GetAngularVel(w);
    const double want[3] = {clampd(atan2(f.y, f.z), -0.3, 0.3),
                            clampd(-atan2(f.x, f.z), -0.3, 0.3),
                            clampd(atan2(u.x, u.y), -0.3, 0.3)};
    const double have[3] = {w.x, w.y, w.z};
    double l[3];
    for (int i = 0; i < 3; ++i) {
      l[i] = clampd((want[i] - have[i]) * 4.0, -1, 1);
      // rot[] pairs: (up,down) (left,right) (bankleft,bankright); +w = up, left, bank right
      const THGROUP_TYPE plus = i == 0 ? rot[0] : (i == 1 ? rot[2] : rot[5]);
      const THGROUP_TYPE minus = i == 0 ? rot[1] : (i == 1 ? rot[3] : rot[4]);
      v->IncThrusterGroupLevel(l[i] >= 0 ? plus : minus, std::fabs(l[i]));
    }
    // Control surfaces help only in forward flight. In a vertical climb they act as an air brake on the
    // tail that pitches the nose up whichever way they are set, harder than the RCS can hold.
    const bool forward = v->GetAirspeed() > 30.0 && std::fabs(v->GetAOA()) < 15.0 * D2R &&
                         std::fabs(v->GetSlipAngle()) < 15.0 * D2R;
    const double g = forward ? clampd(10000.0 / (v->GetDynPressure() + 1.0), 0, 1) : 0.0;
    surfaces(l[0] * g, l[1] * g, l[2] * g);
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
    awaiting = false;
    setMode(0);
    cmd = Command{};
    lastReason = why;
    ++attempt;
    flightStart = simt;
    tiltedFor = lastSpeed = 0;
    airborne = wasAirborne = false;
    policyStart = simt;      // the reset applies first; the event is raised one second later
    event = nullptr;
    cmd.maxS = 1;
  }
};
OrbitCrew* instance;
}  // namespace

DLLCLBK void InitModule(HINSTANCE dll) { instance = new OrbitCrew(dll); oapiRegisterModule(instance); }
DLLCLBK void ExitModule(HINSTANCE) { delete instance; instance = nullptr; }
