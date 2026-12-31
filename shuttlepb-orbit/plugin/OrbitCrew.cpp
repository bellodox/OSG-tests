// SPDX-License-Identifier: Apache-2.0
// OrbitCrew, System 0: executes one bounded policy at a time on a ShuttlePB, every physics step,
// with the ship's own thrusters. No artificial forces, no trajectory solver. A policy runs until
// an end condition, a limit or its heartbeat; that event is published and the crew is asked again.
// The simulation is held while the crew decides, so their thinking time costs no flight time.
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
         untilAlt = 0, untilAp = 0, untilPe = 0, maxDynp = 0, minVs = -1e9;
};

class OrbitCrew : public oapi::Module {
public:
  explicit OrbitCrew(HINSTANCE h) : oapi::Module(h) {}

  void clbkSimulationStart(RenderMode) override {
    const char* d = getenv("ORBIT_IO");
    io = d && *d ? d : "io";
    const char* t = getenv("ORBIT_CMD_TIMEOUT");
    timeout = t ? atof(t) : 900.0;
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
    if (pending) restart(simt, pending);   // DefSetStateEx is only safe before the state update
    if (!event) event = ended(simt);
    if (event) decide(simt);
    control(simt);
  }

  void clbkPostStep(double simt, double simdt, double) override {
    if (!v) return;
    if (simt >= nextSample) { append(io + "/samples.jsonl", state(simt)); nextSample = simt + 1.0; }
    check(simt, simdt);
  }

private:
  VESSEL* v = nullptr;
  VESSELSTATUS2 pad{};
  Command cmd;
  std::string io, lastReason;
  double timeout = 900, policyStart = 0, nextSample = 0, flightStart = 0, tiltedFor = 0, lastSpeed = 0;
  int attempt = 1;
  long seq = 0;
  const char* pending = nullptr;
  const char* event = "start";
  std::string why_;
  bool airborne = false, wasAirborne = false;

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
    return std::string(b) + "}";
  }

  // Publish the observation and wait for the matching command file.
  void decide(double simt) {
    ++seq;
    why_ = lastReason;
    const std::string obs = io + "/obs.json", tmp = io + "/obs.tmp", in = io + "/cmd.txt";
    const std::string base = state(simt);
    std::string s = base;
    s.insert(s.size() - 1, std::string(",\"event\":\"") + event + "\"");
    append(io + "/samples.jsonl", s);
    if (FILE* f = fopen(tmp.c_str(), "w")) { fputs(s.c_str(), f); fclose(f); }
    for (int i = 0; i < 50 && !MoveFileExA(tmp.c_str(), obs.c_str(), MOVEFILE_REPLACE_EXISTING); ++i)
      Sleep(20);   // the reader may hold the old file for a moment
    lastReason.clear();
    const ULONGLONG t0 = GetTickCount64();
    bool got = false;
    while (!got && (GetTickCount64() - t0) < timeout * 1000.0) {
      if (FILE* f = fopen(in.c_str(), "r")) {
        long n = 0;
        Command c;
        const int k = fscanf(f, "%ld %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf %lf", &n, &c.pitch0,
                             &c.pitch1, &c.ramp, &c.heading, &c.main, &c.hover, &c.maxS, &c.untilAlt,
                             &c.untilAp, &c.untilPe, &c.maxDynp, &c.minVs);
        fclose(f);
        if (k == 13 && n == seq) {      // a reply to an older observation is stale
          c.pitch0 = clampd(c.pitch0, -90, 90);
          c.pitch1 = clampd(c.pitch1, -90, 90);
          c.ramp = clampd(c.ramp, 1, 600);
          c.main = clampd(c.main, 0, 1);
          c.hover = clampd(c.hover, 0, 1);
          c.maxS = clampd(c.maxS, 1, 600);
          cmd = c;
          got = true;
          break;
        }
      }
      Sleep(100);
    }
    if (!got) log("command timeout, keeping previous command");
    policyStart = simt;
    char a[400];
    snprintf(a, sizeof a, ",\"applied\":{\"pitch0\":%.2f,\"pitch1\":%.2f,\"ramp_s\":%.1f,\"heading\":%.1f,"
             "\"main\":%.2f,\"hover\":%.2f,\"max_s\":%.1f,\"fresh\":%d}",
             cmd.pitch0, cmd.pitch1, cmd.ramp, cmd.heading, cmd.main, cmd.hover, cmd.maxS, got ? 1 : 0);
    s = base;                      // second record: the exact action applied, unmarked
    s.insert(s.size() - 1, a);
    append(io + "/samples.jsonl", s);
    event = nullptr;
    lastReason.clear();
  }

  // Which end condition or limit of the running policy has fired, if any.
  const char* ended(double simt) {
    const double t = simt - policyStart;
    if (t < 1.0) return nullptr;
    double pe, ap;
    orbit(pe, ap);
    VECTOR3 vel = _V(0, 0, 0);
    v->GetGroundspeedVector(FRAME_HORIZON, vel);
    if (cmd.maxDynp > 0 && v->GetDynPressure() > cmd.maxDynp) return "dynp_limit";
    if (!v->GroundContact() && vel.y < cmd.minVs) return "vspeed_limit";
    if (cmd.untilPe > 0 && pe >= cmd.untilPe) return "periapsis_reached";
    if (cmd.untilAp > 0 && ap >= cmd.untilAp) return "apoapsis_reached";
    if (cmd.untilAlt > 0 && v->GetAltitude() >= cmd.untilAlt) return "altitude_reached";
    return t >= cmd.maxS ? "heartbeat" : nullptr;
  }

  void control(double simt) {
    double pe, ap;
    orbit(pe, ap);
    double main = cmd.main, hover = cmd.hover;
    if (pe >= 205.0 || ap >= 990.0) { main = 0; hover = 0; }   // mission limits
    v->SetThrusterGroupLevel(THGROUP_MAIN, main);
    v->SetThrusterGroupLevel(THGROUP_HOVER, hover);

    const THGROUP_TYPE rot[] = {THGROUP_ATT_PITCHUP, THGROUP_ATT_PITCHDOWN, THGROUP_ATT_YAWLEFT,
                                THGROUP_ATT_YAWRIGHT, THGROUP_ATT_BANKLEFT, THGROUP_ATT_BANKRIGHT};
    for (auto g : rot) v->SetThrusterGroupLevel(g, 0);
    if (v->GroundContact()) return;

    const double k = clampd((simt - policyStart) / cmd.ramp, 0, 1);
    const double th = (cmd.pitch0 + (cmd.pitch1 - cmd.pitch0) * k) * D2R, ps = cmd.heading * D2R;
    VECTOR3 f, u, w;
    v->HorizonInvRot(_V(cos(th) * sin(ps), sin(th), cos(th) * cos(ps)), f);
    v->HorizonInvRot(_V(-sin(th) * sin(ps), cos(th), -sin(th) * cos(ps)), u);
    v->GetAngularVel(w);
    const double want[3] = {clampd(atan2(f.y, f.z), -0.3, 0.3),
                            clampd(-atan2(f.x, f.z), -0.3, 0.3),
                            clampd(atan2(u.x, u.y), -0.3, 0.3)};
    const double have[3] = {w.x, w.y, w.z};
    for (int i = 0; i < 3; ++i) {
      const double l = clampd((want[i] - have[i]) * 4.0, -1, 1);
      // rot[] pairs: (up,down) (left,right) (bankleft,bankright); +w = up, left, bank right
      const THGROUP_TYPE plus = i == 0 ? rot[0] : (i == 1 ? rot[2] : rot[5]);
      const THGROUP_TYPE minus = i == 0 ? rot[1] : (i == 1 ? rot[3] : rot[4]);
      v->IncThrusterGroupLevel(l >= 0 ? plus : minus, std::fabs(l));
    }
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
    else if (v->GetFuelMass() <= 0.0 && pe < 200.0) why = "fuel_empty";
    else if (alt > 1.0e6) why = "too_high";
    if (ground) airborne = false;
    lastSpeed = speed;
    if (why && !pending) pending = why;
  }

  void restart(double simt, const char* why) {
    append(io + "/restarts.jsonl", state(simt));
    log(std::string("restart: ") + why);
    VESSELSTATUS2 s = pad;
    s.flag = VS_THRUSTRESET;
    v->DefSetStateEx(&s);
    PROPELLANT_HANDLE tank = v->GetPropellantHandleByIndex(0);
    v->SetPropellantMass(tank, v->GetPropellantMaxMass(tank));
    pending = nullptr;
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
