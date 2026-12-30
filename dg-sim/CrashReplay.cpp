// SPDX-License-Identifier: MIT
// Metaverse plugin: the simulator flies DeltaGlider GL-01 to the asteroid face marked by AST-01,
// replays the OpenCourant crash (1 ms frames: centre-of-mass motion and bent mesh), disables the
// thrusters and docking port the crash crushed, and test-fires them against a healthy one.
// Env: CR_DATA replay file, CR_LOG output prefix, CR_APPROACH seconds, CR_FRAME sim seconds per frame.
#define SPACEXPANSE_MODULE
#include <algorithm>
#include <cmath>
#include <cstdarg>
#include <utility>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>
#include "SpaceXpansesdk.h"

namespace {
constexpr double AST_OFFSET = 4.0;   // AST-01 origin sits this far behind the face it marks
constexpr double DAMAGED_M = 0.5;    // permanent skin displacement that counts as crushed

struct Frame { double t; double com[3], vcm[3]; std::vector<float> disp; };
struct Replay {
  double nose = 0, gap = 0, speed = 0, dt = 0;
  std::vector<uint32_t> nv;
  std::vector<float> orig, residual, plastic;
  std::vector<Frame> frames;
  bool load(const char* path) {
    FILE* f = fopen(path, "rb");
    if (!f) return false;
    char magic[4]; uint32_t ver = 0, nf = 0, ng = 0;
    bool ok = fread(magic, 1, 4, f) == 4 && fread(&ver, 4, 1, f) == 1 && fread(&nf, 4, 1, f) == 1 &&
              fread(&ng, 4, 1, f) == 1 && ver == 1 && std::string(magic, 4) == "CRSH";
    ok = ok && fread(&nose, 8, 1, f) == 1 && fread(&gap, 8, 1, f) == 1 && fread(&speed, 8, 1, f) == 1 &&
         fread(&dt, 8, 1, f) == 1;
    if (ok) {
      nv.resize(ng); ok = fread(nv.data(), 4, ng, f) == ng;
      size_t n = 0; for (auto c : nv) n += c;
      orig.resize(3 * n); residual.resize(n); plastic.resize(n); frames.resize(nf);
      ok = ok && fread(orig.data(), 4, 3 * n, f) == 3 * n && fread(residual.data(), 4, n, f) == n &&
           fread(plastic.data(), 4, n, f) == n;
      for (auto& fr : frames) {
        fr.disp.resize(3 * n);
        ok = ok && fread(&fr.t, 8, 1, f) == 1 && fread(fr.com, 8, 3, f) == 3 && fread(fr.vcm, 8, 3, f) == 3 &&
             fread(fr.disp.data(), 4, 3 * n, f) == 3 * n;
      }
    }
    fclose(f);
    return ok;
  }
};

std::string env(const char* name, const char* fallback) {
  const char* v = getenv(name);
  return v && *v ? v : fallback;
}

class CrashReplay : public oapi::Module {
public:
  explicit CrashReplay(HINSTANCE h) : oapi::Module(h) {}
  void clbkSimulationStart(RenderMode) override {
    const std::string prefix = env("CR_LOG", "crash");
    log = fopen((prefix + ".events.txt").c_str(), "w");
    csv = fopen((prefix + ".csv").c_str(), "w");
    approach = atof(env("CR_APPROACH", "1").c_str());
    frameSim = atof(env("CR_FRAME", "0.001").c_str());
    ready = data.load(env("CR_DATA", "crash.bin").c_str());
    note("replay loaded %d frames %d", ready ? 1 : 0, (int)data.frames.size());
    if (csv) fprintf(csv, "simt,phase,frame,rx,ry,rz,vx,vy,vz,mesh_maxz,tx,ty,tz\n");
  }
  void clbkSimulationEnd() override {
    if (mesh && ready && lastFrame >= 0) readback();
    note("end simt %.6f", oapiGetSimTime());
    if (log) fclose(log);
    if (csv) fclose(csv);
    log = csv = nullptr;
  }
  void clbkPreStep(double simt, double, double) override {
    if (!ready) return;
    if (!started) { start(); return; }
    if (!dg || !ast) return;
    if (!recording) { DWORD ctrl = OAPI_KEY_LCONTROL; recording = oapiSimulateBufferedKey(OAPI_KEY_C, &ctrl, 1); note("recorder toggled %d", recording ? 1 : 0); }
    const double t = simt - approach;
    const int n = (int)data.frames.size();
    if (t < -0.5e-3) { phase = 0; frame = -1; return; }
    if (hand < 0) { hand = simt; handover(); }
    const int k = (int)std::floor((simt - hand) / frameSim + 0.5 * 0.001 / frameSim);
    if (k < n) { phase = 1; frame = k; apply(k); return; }
    frame = n - 1;
    if (!assessed) { assess(); assessed = true; testStart = simt; }
    const double dt = simt - testStart;
    phase = 2;
    if (dt > 0.01 && dt <= 0.03) { phase = 3; fire(damaged, 1.0); }
    else if (dt > 0.03 && dt <= 0.04) fire(damaged, 0.0);
    else if (dt > 0.04 && dt <= 0.06) { phase = 4; fire(healthy, 1.0); }
    else if (dt > 0.06 && dt <= 0.07) fire(healthy, 0.0);
  }
  void clbkPostStep(double simt, double, double) override {
    if (!ready || !dg || !ast || !csv) return;
    VECTOR3 p, a, v, w, thrust = _V(0, 0, 0);
    MATRIX3 R;
    dg->GetGlobalPos(p); ast->GetGlobalPos(a); dg->GetGlobalVel(v); ast->GetGlobalVel(w);
    ast->GetRotationMatrix(R);
    const VECTOR3 r = tmul(R, p - a) + _V(0, 0, data.nose + data.gap + AST_OFFSET);
    const VECTOR3 rv = tmul(R, v - w);
    dg->GetThrustVector(thrust);
    fprintf(csv, "%.6f,%d,%d,%.6f,%.6f,%.6f,%.6f,%.6f,%.6f,%.5f,%.3f,%.3f,%.3f\n", simt, phase, frame,
            r.x, r.y, r.z, rv.x, rv.y, rv.z, meshMaxZ, thrust.x, thrust.y, thrust.z);
    if (oapiGetPause()) oapiSetPause(false);
  }

private:
  Replay data;
  FILE *log = nullptr, *csv = nullptr;
  VESSEL *dg = nullptr, *ast = nullptr;
  OBJHANDLE hdg = nullptr, hast = nullptr;
  MESHHANDLE mesh = nullptr;
  std::vector<std::vector<float>> base;
  std::vector<THRUSTER_HANDLE> damaged, healthy;
  double approach = 1, frameSim = 0.001, hand = -1, testStart = 0, meshMaxZ = 0;
  bool ready = false, started = false, recording = false, assessed = false;
  int phase = 0, frame = -1, lastFrame = -1;

  void note(const char* fmt, ...) {
    if (!log) return;
    va_list ap; va_start(ap, fmt); vfprintf(log, fmt, ap); va_end(ap);
    fputc('\n', log); fflush(log);
  }
  static VESSELSTATUS2 status(VESSEL* v) {
    VESSELSTATUS2 s{}; s.version = 2; v->GetStatusEx(&s); s.flag = 0; return s;
  }
  void start() {
    started = true;
    char gl[] = "GL-01", as[] = "AST-01", file[] = "DG\\deltaglider_ns";
    hdg = oapiGetVesselByName(gl); hast = oapiGetVesselByName(as);
    if (!hdg || !hast) { note("ERROR vessels missing"); return; }
    dg = oapiGetVesselInterface(hdg); ast = oapiGetVesselInterface(hast);
    dg->SetAttitudeMode(0); ast->SetAttitudeMode(0);
    mesh = oapiLoadMeshGlobal(file);
    if (!mesh || oapiMeshGroupCount(mesh) != data.nv.size()) { note("ERROR mesh group count"); mesh = nullptr; }
    size_t o = 0; double worst = 0;
    for (DWORD g = 0; mesh && g < data.nv.size(); ++g) {
      MESHGROUP* grp = oapiMeshGroup(mesh, g);
      if (!grp || grp->nVtx != data.nv[g]) { note("ERROR mesh group %d size", (int)g); mesh = nullptr; break; }
      std::vector<float> b;
      for (DWORD i = 0; i < grp->nVtx; ++i, ++o) {
        const float xyz[3] = {grp->Vtx[i].x, grp->Vtx[i].y, grp->Vtx[i].z};
        for (int c = 0; c < 3; ++c) { b.push_back(xyz[c]); worst = (std::max)(worst, (double)std::fabs(xyz[c] - data.orig[3 * o + c])); }
      }
      base.push_back(b);
    }
    note("mesh template matches replay: %d max_diff_m %.6f", mesh ? 1 : 0, worst);
    // Both ships start co-moving; the face is approach*speed ahead of its contact position.
    VESSELSTATUS2 s = status(dg), a = status(ast);
    MATRIX3 R; dg->GetRotationMatrix(R);
    s.vrot = _V(0, 0, 0);
    a = s;
    a.rpos = s.rpos + mul(R, _V(0, 0, data.nose + data.gap + AST_OFFSET + data.speed * approach));
    s.rvel = s.rvel + mul(R, _V(0, 0, data.speed));
    ast->DefSetStateEx(&a);
    dg->DefSetStateEx(&s);
    note("start nose %.4f gap %.3f speed %.4f approach_s %.3f", data.nose, data.gap, data.speed, approach);
  }
  void handover() {
    VECTOR3 p, a; MATRIX3 R;
    dg->GetGlobalPos(p); ast->GetGlobalPos(a); ast->GetRotationMatrix(R);
    const VECTOR3 r = tmul(R, p - a) + _V(0, 0, data.nose + data.gap + AST_OFFSET);
    note("handover simt %.6f position_error_m %.6f %.6f %.6f", hand, r.x, r.y, r.z);
  }
  void apply(int k) {
    const Frame& f = data.frames[k];
    const double slow = data.dt / frameSim;   // 1 in the test; below 1 when watching in slow motion
    MATRIX3 R; ast->GetRotationMatrix(R);
    const VESSELSTATUS2 a = status(ast);
    VESSELSTATUS2 s = status(dg);
    s.rpos = a.rpos + mul(R, _V(f.com[0], f.com[1], f.com[2] - data.nose - data.gap - AST_OFFSET));
    s.rvel = a.rvel + mul(R, _V(f.vcm[0], f.vcm[1], f.vcm[2])) * slow;
    s.vrot = _V(0, 0, 0);
    dg->DefSetStateEx(&s);
    if (k != lastFrame) deform(f);
    lastFrame = k;
    char text[96];
    snprintf(text, sizeof text, "crash frame %d / %d  (%.0f ms)", k + 1, (int)data.frames.size(), f.t * 1000);
    if (k % 20 == 0) note("%s", text);
  }
  void deform(const Frame& f) {
    if (!mesh) return;
    size_t o = 0; double maxz = -1e9;
    VISHANDLE* vis = oapiObjectVisualPtr(hdg);
    DEVMESHHANDLE dev = vis && *vis ? dg->GetDevMesh(*vis, 0) : nullptr;
    for (DWORD g = 0; g < data.nv.size(); ++g) {
      MESHGROUP* grp = oapiMeshGroup(mesh, g);
      for (DWORD i = 0; i < grp->nVtx; ++i, o += 3) {
        grp->Vtx[i].x = base[g][3 * i] + f.disp[o];
        grp->Vtx[i].y = base[g][3 * i + 1] + f.disp[o + 1];
        grp->Vtx[i].z = base[g][3 * i + 2] + f.disp[o + 2];
        maxz = (std::max)(maxz, (double)grp->Vtx[i].z);
      }
      if (dev) {
        GROUPEDITSPEC ges{}; ges.flags = GRPEDIT_VTXCRD; ges.Vtx = grp->Vtx; ges.nVtx = grp->nVtx;
        oapiEditMeshGroup(dev, g, &ges);
      }
    }
    meshMaxZ = maxz;
  }
  void readback() {
    size_t o = 0; double worst = 0, minz = 1e9, maxz = -1e9;
    const Frame& f = data.frames[lastFrame];
    for (DWORD g = 0; g < data.nv.size(); ++g) {
      MESHGROUP* grp = oapiMeshGroup(mesh, g);
      for (DWORD i = 0; i < grp->nVtx; ++i, o += 3) {
        worst = (std::max)(worst, (double)std::fabs(grp->Vtx[i].z - (base[g][3 * i + 2] + f.disp[o + 2])));
        minz = (std::min)(minz, (double)grp->Vtx[i].z); maxz = (std::max)(maxz, (double)grp->Vtx[i].z);
      }
    }
    note("readback frame %d max_diff_m %.6f mesh_length_m %.3f", lastFrame, worst, maxz - minz);
  }
  // Median permanent displacement of the 50 undeformed skin vertices closest to a point.
  void probe(const VECTOR3& p, double& res, double& eps) {
    const size_t n = data.residual.size();
    std::vector<std::pair<double, size_t>> d(n);
    for (size_t i = 0; i < n; ++i) {
      const double x = data.orig[3 * i] - p.x, y = data.orig[3 * i + 1] - p.y, z = data.orig[3 * i + 2] - p.z;
      d[i] = {x * x + y * y + z * z, i};
    }
    std::partial_sort(d.begin(), d.begin() + 50, d.end());
    std::vector<float> r; eps = 0;
    for (int i = 0; i < 50; ++i) { r.push_back(data.residual[d[i].second]); eps = (std::max)(eps, (double)data.plastic[d[i].second]); }
    std::sort(r.begin(), r.end());
    res = r[25];
  }
  void assess() {
    double best = 1e9; THRUSTER_HANDLE spare = nullptr;
    for (DWORD i = 0; i < dg->GetThrusterCount(); ++i) {
      THRUSTER_HANDLE th = dg->GetThrusterHandleByIndex(i);
      VECTOR3 p; dg->GetThrusterRef(th, p);
      double res, eps; probe(p, res, eps);
      const double max0 = dg->GetThrusterMax0(th);
      const bool bad = res > DAMAGED_M;
      note("thruster %d pos %.2f %.2f %.2f max_N %.0f residual_m %.3f plastic %.3f damaged %d", (int)i, p.x, p.y, p.z, max0, res, eps, bad ? 1 : 0);
      if (bad) { dg->SetThrusterMax0(th, 0.0); damaged.push_back(th); }
      else if (res < best && p.z < -6 && max0 < 1e4) { best = res; spare = th; }   // an aft RCS jet
    }
    if (spare) healthy.push_back(spare);
    std::vector<DOCKHANDLE> gone;
    for (UINT i = 0; i < dg->DockCount(); ++i) {
      DOCKHANDLE h = dg->GetDockHandle(i);
      VECTOR3 p, dir, rot; dg->GetDockParams(h, p, dir, rot);
      double res, eps; probe(p, res, eps);
      note("dock %d pos %.2f %.2f %.2f residual_m %.3f damaged %d", (int)i, p.x, p.y, p.z, res, res > DAMAGED_M ? 1 : 0);
      if (res > DAMAGED_M) gone.push_back(h);
    }
    for (auto h : gone) dg->DelDock(h);
    note("disabled thrusters %d docks_left %d", (int)damaged.size(), (int)dg->DockCount());
  }
  void fire(const std::vector<THRUSTER_HANDLE>& set, double level) {
    for (auto th : set) dg->SetThrusterLevel(th, level);
  }
};
CrashReplay* instance = nullptr;
}  // namespace
DLLCLBK void InitModule(HINSTANCE dll) { instance = new CrashReplay(dll); oapiRegisterModule(instance); }
DLLCLBK void ExitModule(HINSTANCE) { delete instance; instance = nullptr; }
