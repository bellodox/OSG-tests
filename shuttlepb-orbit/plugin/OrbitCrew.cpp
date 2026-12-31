// SPDX-License-Identifier: Apache-2.0
// OrbitCrew: lets an external crew fly one ShuttlePB. No artificial forces, no trajectory
// solver: the plugin only holds the commander's attitude, throttle and cut-off with the
// ship's own thrusters, publishes telemetry, and restarts the flight on unrecoverable states.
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

struct Command { double pitch = 90, heading = 90, main = 0, hover = 0, hold = 10, cutAp = 250, cutPe = 205; };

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
    if (simt >= nextDecision) decide(simt);
    control();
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
  double timeout = 900, nextDecision = 0, nextSample = 0, flightStart = 0, tiltedFor = 0, lastSpeed = 0;
  int attempt = 1;
  long seq = 0;
  const char* pending = nullptr;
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
      "\"hspeed\":%.2f,\"airspeed\":%.2f,\"pitch\":%.2f,\"bank\":%.2f,\"heading\":%.2f,\"tilt\":%.2f,"
      "\"rate\":%.3f,\"fuel_kg\":%.2f,\"mass_kg\":%.2f,\"pe_km\":%.2f,\"ap_km\":%.2f,"
      "\"dynp_pa\":%.1f,\"landed\":%d,\"main\":%.2f,\"hover\":%.2f,\"restart\":\"%s\"}",
      seq, attempt, simt, simt - flightStart, v->GetAltitude(), vel.y, std::hypot(vel.x, vel.z),
      v->GetAirspeed(), v->GetPitch() / D2R, v->GetBank() / D2R, hdg / D2R, tiltDeg(), length(w),
      v->GetFuelMass(), v->GetMass(), pe, ap, v->GetDynPressure(), v->GroundContact() ? 1 : 0,
      v->GetThrusterGroupLevel(THGROUP_MAIN), v->GetThrusterGroupLevel(THGROUP_HOVER), lastReason.c_str());
    return b;
  }

  // Publish the observation and wait for the matching command file.
  void decide(double simt) {
    ++seq;
    const std::string obs = io + "/obs.json", tmp = io + "/obs.tmp", in = io + "/cmd.txt";
    const std::string s = state(simt);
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
        const int k = fscanf(f, "%ld %lf %lf %lf %lf %lf %lf %lf", &n, &c.pitch, &c.heading, &c.main,
                             &c.hover, &c.hold, &c.cutAp, &c.cutPe);
        fclose(f);
        if (k == 8 && n == seq) {
          c.pitch = clampd(c.pitch, -90, 90);
          c.main = clampd(c.main, 0, 1);
          c.hover = clampd(c.hover, 0, 1);
          c.hold = clampd(c.hold, 1, 120);
          cmd = c;
          got = true;
          break;
        }
      }
      Sleep(100);
    }
    if (!got) log("command timeout, keeping previous command");
    nextDecision = simt + cmd.hold;
  }

  void control() {
    double pe, ap;
    orbit(pe, ap);
    double main = cmd.main, hover = cmd.hover;
    if (pe >= cmd.cutPe || (ap >= cmd.cutAp && pe < 0)) { main = 0; hover = 0; }
    v->SetThrusterGroupLevel(THGROUP_MAIN, main);
    v->SetThrusterGroupLevel(THGROUP_HOVER, hover);

    const THGROUP_TYPE rot[] = {THGROUP_ATT_PITCHUP, THGROUP_ATT_PITCHDOWN, THGROUP_ATT_YAWLEFT,
                                THGROUP_ATT_YAWRIGHT, THGROUP_ATT_BANKLEFT, THGROUP_ATT_BANKRIGHT};
    for (auto g : rot) v->SetThrusterGroupLevel(g, 0);
    if (v->GroundContact()) return;

    const double th = cmd.pitch * D2R, ps = cmd.heading * D2R;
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
    nextDecision = simt + 1.0;   // decide after the reset has been applied
  }
};
OrbitCrew* instance;
}  // namespace

DLLCLBK void InitModule(HINSTANCE dll) { instance = new OrbitCrew(dll); oapiRegisterModule(instance); }
DLLCLBK void ExitModule(HINSTANCE) { delete instance; instance = nullptr; }
