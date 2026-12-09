#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
端到端核验（仅用 Python 标准库）：

  1. 运行 C++ 内置 --selftest（解析解阈值、网格收敛、镜像、峰值次序、进程内确定性）；
  2. 通过 CLI JSON 契约独立核对同心 64/128/256 压降 vs 解析解（128<1% 且 128<64）；
  3. 256 格交替试算三组样例（同心 / 左极限 / 右极限）各 3 次，共 9 次，
     同一工况三次原始 stdout 必须逐字节一致；
  4. 核对 Q 积分偏差 ≤ 0.5%、窄/宽峰速次序、反号压降差 ≤ 1%、剖面镜像；
  5. 用 rss_probe.py 测量非 ASan 256 求解进程峰值 RSS ≤ 32 MiB；
  6. 两段调温 CLI：参考工况 128/256 格的均温与超温占比对照参考值，
     两次重复逐位一致、RSS 探针；
  7. 可选 --url http://127.0.0.1:5000 ：对 Flask/Docker 网页做 HTTP 契约与越界恢复测试。

用法:
  python3 tests/verify.py --solver build/solver
  python3 tests/verify.py --solver build/solver --url http://127.0.0.1:5000
"""
import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RO, RI, MU = 1.0, 0.4, 1.0
RSS_LIMIT_KB = 32 * 1024  # 32 MiB

SAMPLES = [
    ("concentric", 0.0, 1.0),
    ("left-limit", -0.45, 1.0),
    ("right-limit", 0.45, 1.0),
]


def analytic_g_for_q(q):
    L = math.log(RO / RI)
    D = RO ** 4 - RI ** 4 - (RO * RO - RI * RI) ** 2 / L
    return 8.0 * MU * q / (math.pi * D)


class Report:
    def __init__(self):
        self.failures = []
        self.checks = 0

    def check(self, cond, msg):
        self.checks += 1
        print(f"  [{'PASS' if cond else 'FAIL'}] {msg}")
        if not cond:
            self.failures.append(msg)

    def section(self, title):
        print(f"\n=== {title} ===")


def run_solver_json(solver, e, q, n, timeout=180):
    t0 = time.time()
    proc = subprocess.run(
        [solver, "--offset", repr(e), "--flow", repr(q), "--grid", str(n), "--json"],
        capture_output=True, text=True, timeout=timeout,
    )
    dt = time.time() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"solver rc={proc.returncode} stderr={proc.stderr[-400:]}")
    data = json.loads(proc.stdout)
    if not data.get("ok"):
        raise RuntimeError(f"solver ok=false: {data.get('error')}")
    return data, proc.stdout, dt


THERMAL_REF = {"flow": 1.0, "length1": 2.0, "length2": 0.01,
               "wall1": 1.0, "wall2": 0.0, "limit": 0.7}
THERMAL_REF_MEAN = 0.43665
THERMAL_REF_OVER = 0.13363
THERMAL_TOL = 0.002


def run_thermal_json(solver, params, grid, timeout=180):
    cmd = [solver, "--thermal",
           "--flow", repr(params["flow"]),
           "--length1", repr(params["length1"]),
           "--length2", repr(params["length2"]),
           "--wall1", repr(params["wall1"]),
           "--wall2", repr(params["wall2"]),
           "--limit", repr(params["limit"]),
           "--grid", str(grid), "--json"]
    t0 = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    dt = time.time() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"solver rc={proc.returncode} stderr={proc.stderr[-400:]}")
    data = json.loads(proc.stdout)
    if not data.get("ok"):
        raise RuntimeError(f"thermal solver ok=false: {data.get('error')}")
    return data, proc.stdout, dt


def mirror_velocity_diff(a_pts_sorted_x_asc, b_pts_sorted_x_asc):
    """a 与 b 为两支按 x 升序的剖面；镜像关系 b[k] ≈ -a[n-1-k]。"""
    n = min(len(a_pts_sorted_x_asc), len(b_pts_sorted_x_asc))
    max_dx = 0.0
    max_dv = 0.0
    scale = max(1.0, max(p["v"] for p in a_pts_sorted_x_asc))
    for k in range(n):
        pa = a_pts_sorted_x_asc[k]
        pb = b_pts_sorted_x_asc[n - 1 - k]
        max_dx = max(max_dx, abs(pb["x"] + pa["x"]))
        max_dv = max(max_dv, abs(pb["v"] - pa["v"]) / scale)
    return max_dx, max_dv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--solver", default=os.path.join(ROOT, "build", "solver"))
    ap.add_argument("--url", default=None, help="可选：Flask 服务地址，如 http://127.0.0.1:5000")
    ap.add_argument("--skip-selftest", action="store_true")
    args = ap.parse_args()

    rep = Report()
    print(f"repo root: {ROOT}")
    print(f"solver   : {args.solver}")

    # ---------- 1. C++ 内置自测 ----------
    if not args.skip_selftest:
        rep.section("1. C++ 内置 --selftest（含 ASan 无关的数值阈值）")
        rc = subprocess.run([args.solver, "--selftest"], timeout=600).returncode
        rep.check(rc == 0, "solver --selftest 退出码为 0")

    # ---------- 2. 同心解析解（经 CLI JSON 独立核对） ----------
    rep.section("2. 同心样例压降 vs 解析解（CLI JSON）")
    g_ana = analytic_g_for_q(1.0)
    print(f"  analytic G(Q=1) = {g_ana:.12f}")
    errs = {}
    conc = {}
    for n in (64, 128, 256):
        d, raw, dt = run_solver_json(args.solver, 0.0, 1.0, n)
        conc[n] = d
        errs[n] = abs(d["pressure_drop_per_length"] - g_ana) / g_ana
        print(f"  N={n:3d}  G={d['pressure_drop_per_length']:.12f}  relerr={errs[n]:.3e}  "
              f"cg={d['grid_info']['cg_iterations']:4d}  {dt:.2f}s")
    rep.check(errs[128] < 0.01, f"N=128 相对误差 {errs[128]:.3e} < 1%")
    rep.check(errs[128] < errs[64], f"N=128 误差 {errs[128]:.3e} < N=64 误差 {errs[64]:.3e}")
    rep.check(errs[256] < errs[128], f"N=256 误差 {errs[256]:.3e} < N=128")

    # ---------- 3. 256 格交替三组 × 三次，9 次重复 ----------
    rep.section("3. 256 格交替试算三组样例各三次（共 9 次）与逐位一致性")
    sequence = []
    for rep_i in range(3):
        order = (0, 1, 2) if rep_i % 2 == 0 else (2, 1, 0)  # 每轮交替顺序
        for ci in order:
            sequence.append((rep_i + 1, SAMPLES[ci]))

    runs = {name: [] for name, _, _ in SAMPLES}
    for idx, (round_i, (name, e, q)) in enumerate(sequence, 1):
        d, raw, dt = run_solver_json(args.solver, e, q, 256)
        digest = hashlib.sha256(raw.encode()).hexdigest()[:16]
        runs[name].append({"data": d, "raw": raw, "sha": digest, "dt": dt})
        print(f"  run {idx}/9 round{round_i} {name:13s} e={e:+.2f}  G={d['pressure_drop_per_length']:.10f}  "
              f"sha={digest}  {dt:.2f}s  cg={d['grid_info']['cg_iterations']}")

    for name, _, _ in SAMPLES:
        shas = {r["sha"] for r in runs[name]}
        raw_equal = len({r["raw"] for r in runs[name]}) == 1
        rep.check(len(shas) == 1 and raw_equal, f"工况 {name} 三次重复原始 JSON 逐字节一致")

    d0 = runs["concentric"][0]["data"]
    dl = runs["left-limit"][0]["data"]
    dr = runs["right-limit"][0]["data"]

    # ---------- 4. 物理与容差核验 ----------
    rep.section("4. 流量偏差 / 峰速次序 / 反号对称 / 镜像")
    for name, d in (("concentric", d0), ("left-limit", dl), ("right-limit", dr)):
        qe = abs(d["q_integrated"] - d["q_target"]) / d["q_target"]
        rep.check(qe <= 0.005, f"{name}: 截面积分流量偏差 {qe:.3e} ≤ 0.5%")

    rep.check(dr["peaks"]["right"]["v"] < dr["peaks"]["left"]["v"],
              "e=+0.45 最大偏心：窄侧(右)峰速 < 宽侧(左)峰速")
    rep.check(dl["peaks"]["left"]["v"] < dl["peaks"]["right"]["v"],
              "e=-0.45 最大偏心：窄侧(左)峰速 < 宽侧(右)峰速")

    dg = abs(dr["pressure_drop_per_length"] - dl["pressure_drop_per_length"]) / dr["pressure_drop_per_length"]
    rep.check(dg <= 0.01, f"偏移反号压降相对差 {dg:.3e} ≤ 1%")

    dx1, dv1 = mirror_velocity_diff(dr["profile"]["left"], dl["profile"]["right"])
    dx2, dv2 = mirror_velocity_diff(dr["profile"]["right"], dl["profile"]["left"])
    print(f"  mirror wide  max|dx|={dx1:.2e} relV={dv1:.2e} | narrow max|dx|={dx2:.2e} relV={dv2:.2e}")
    rep.check(dv1 < 1e-8 and dv2 < 1e-8, "反号剖面左右镜像（速度相对差 < 1e-8）")
    rep.check(dx1 < 1e-10 and dx2 < 1e-10, "镜像剖面 x 坐标对称（< 1e-10）")

    # 三个样例在页面默认网格 128 下也快速核对一次 Q 与基本合理性
    for name, e, q in SAMPLES:
        d, _, _ = run_solver_json(args.solver, e, q, 128)
        qe = abs(d["q_integrated"] - q) / q
        rep.check(qe <= 0.005, f"{name}@128: Q 偏差 {qe:.3e} ≤ 0.5%")

    # ---------- 5. RSS（非 ASan 256 进程） ----------
    rep.section("5. 非 ASan 求解进程峰值 RSS（N=256）")
    probe = os.path.join(ROOT, "tests", "rss_probe.py")
    p = subprocess.run([sys.executable, probe, "--solver", args.solver],
                       capture_output=True, text=True, timeout=180)
    rss_line = [ln for ln in p.stdout.splitlines() if ln.startswith("RSS_KB=")]
    if p.returncode != 0 or not rss_line:
        rep.check(False, f"RSS 探针失败 rc={p.returncode} stderr={p.stderr[-300:]}")
    else:
        rss_kb = int(rss_line[-1].split("=", 1)[1])
        print(f"  peak RSS = {rss_kb} KiB = {rss_kb / 1024:.2f} MiB (limit 32 MiB = {RSS_LIMIT_KB} KiB)")
        rep.check(0 < rss_kb <= RSS_LIMIT_KB, f"峰值 RSS {rss_kb/1024:.2f} MiB ≤ 32 MiB")

    # ---------- 6. 两段调温 ----------
    rep.section("6. 两段调温：参考工况 128/256 格、重复一致性与 RSS")
    thermal_runs = {}
    for n in (128, 256):
        d, raw, dt = run_thermal_json(args.solver, THERMAL_REF, n)
        rep.check(d["ok"] is True, f"调温 N={n} 求解成功")
        rep.check(abs(d["outlet_mean_flow"] - THERMAL_REF_MEAN) <= THERMAL_TOL,
                  f"调温 N={n} 流量加权均温 {d['outlet_mean_flow']:.6f} "
                  f"与参考 {THERMAL_REF_MEAN} 绝对误差 ≤ {THERMAL_TOL}")
        rep.check(abs(d["exceed_fraction"] - THERMAL_REF_OVER) <= THERMAL_TOL,
                  f"调温 N={n} 超温流量占比 {d['exceed_fraction']:.6f} "
                  f"与参考 {THERMAL_REF_OVER} 绝对误差 ≤ {THERMAL_TOL}")
        rep.check(0.0 <= d["exceed_fraction"] <= 1.0,
                  f"调温 N={n} 超温占比在 [0, 1] 内")
        rep.check(0.0 <= d["outlet_mean_flow"] <= 1.0,
                  f"调温 N={n} 均温在 [0, 1] 内")
        # 剖面与统计一致性
        prof = d["outlet_profile"]
        rep.check(len(prof) == n, f"调温 N={n} 出口径向剖面点数等于径向格数")
        mx = max(p["T"] for p in prof)
        rep.check(abs(mx - d["max_temperature"]) < 1e-9,
                  f"调温 N={n} 剖面峰值与 max_temperature 一致")
        rep.check(d["grid_info"]["n_radial"] == n, f"调温 N={n} 网格信息回读一致")
        thermal_runs[n] = (d, raw, dt)
        print(f"  N={n:3d}  mean_flow={d['outlet_mean_flow']:.8f}  "
              f"mean_area={d['outlet_mean_area']:.8f}  exceed={d['exceed_fraction']:.8f}  "
              f"steps={d['grid_info']['steps_total']}  {dt:.2f}s")

    # 256 格重复一致性（原始 JSON 逐字节一致）
    d2, raw2, _ = run_thermal_json(args.solver, THERMAL_REF, 256)
    rep.check(raw2 == thermal_runs[256][1], "调温 256 格重复求解原始 JSON 逐字节一致")

    # 两段衔接：第一段末端剖面作为第二段入口（接口剖面应存在于输出中）
    rep.check(len(thermal_runs[128][0]["interface_profile"]) == 128,
              "调温接口径向剖面存在且点数等于径向格数")

    # 温度守恒上界：两壁温度均为 0 时出口应保持 0
    zero_params = dict(THERMAL_REF, wall1=0.0, wall2=0.0)
    dz, _, _ = run_thermal_json(args.solver, zero_params, 128)
    rep.check(abs(dz["outlet_mean_flow"]) < 1e-12 and dz["exceed_fraction"] == 0.0,
              "调温两壁温度均为 0 时出口温度恒为 0")

    # 长段极限：第一段足够长且外壁温度 1、第二段 0 时，出口应显著升温
    warm_params = dict(THERMAL_REF, length1=50.0)
    dw, _, _ = run_thermal_json(args.solver, warm_params, 64)
    rep.check(dw["outlet_mean_flow"] > 0.9,
              f"调温长热段极限均温 {dw['outlet_mean_flow']:.4f} > 0.9")

    # 调温模式 RSS（256 格）
    p = subprocess.run([sys.executable, probe, "--solver", args.solver, "--thermal"],
                       capture_output=True, text=True, timeout=180)
    rss_line = [ln for ln in p.stdout.splitlines() if ln.startswith("RSS_KB=")]
    if p.returncode != 0 or not rss_line:
        rep.check(False, f"调温 RSS 探针失败 rc={p.returncode} stderr={p.stderr[-300:]}")
    else:
        rss_kb = int(rss_line[-1].split("=", 1)[1])
        print(f"  调温 peak RSS = {rss_kb} KiB = {rss_kb / 1024:.2f} MiB "
              f"(limit 32 MiB = {RSS_LIMIT_KB} KiB)")
        rep.check(0 < rss_kb <= RSS_LIMIT_KB,
                  f"调温 256 格峰值 RSS {rss_kb/1024:.2f} MiB ≤ 32 MiB")

    # ---------- 7. 可选 HTTP 契约 ----------
    if args.url:
        rep.section(f"7. HTTP 网页契约 @ {args.url}")
        http_suite(rep, args.url)

    # ---------- 汇总 ----------
    print(f"\n==== 核验汇总：{rep.checks - len(rep.failures)}/{rep.checks} 项通过 ====")
    if rep.failures:
        print("VERIFY_FAILED")
        for m in rep.failures:
            print("  - " + m)
        return 1
    print("VERIFY_ALL_OK")
    return 0


def http_request(url, payload=None, method="POST"):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = {"raw": body[:300]}
        return exc.code, parsed


def http_suite(rep, base):
    # 首页
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/", timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="replace")
        rep.check(resp.status == 200 and "套管冲洗" in html, "GET / 返回试算页面")
    except Exception as exc:  # noqa: BLE001
        rep.check(False, f"GET / 失败: {exc}")

    status, meta = http_request(base.rstrip("/") + "/api/meta", method="GET")
    rep.check(status == 200 and meta.get("ok") and len(meta.get("samples", [])) == 3,
              "GET /api/meta 返回限界与三组样例")
    rep.check(status == 200 and "thermal_limits" in meta and len(meta.get("thermal_samples", [])) >= 1,
              "GET /api/meta 返回调温限界与调温样例")

    # 首页包含调温区块
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/", timeout=15) as resp:
            html2 = resp.read().decode("utf-8", errors="replace")
        rep.check("两段调温" in html2 and "th-chart" in html2,
                  "GET / 页面包含两段调温输入与温度图")
    except Exception as exc:  # noqa: BLE001
        rep.check(False, f"GET /（调温区块）失败: {exc}")

    # 三个样例经 HTTP 以 256 格试算
    http_results = {}
    for name, e, q in SAMPLES:
        status, data = http_request(base.rstrip("/") + "/api/solve",
                                    {"offset": e, "flow": q, "grid": 256})
        ok = status == 200 and data.get("ok") is True
        rep.check(ok, f"HTTP 样例 {name} (e={e},Q={q},N=256) → 200 且 ok")
        if ok:
            http_results[name] = data
            qe = abs(data["q_integrated"] - q) / q
            rep.check(qe <= 0.005, f"HTTP {name} Q 偏差 {qe:.2e} ≤ 0.5%")

    # HTTP 重复一致性（右极限连算 3 次，规范化 JSON 相等）
    sigs = set()
    for _ in range(3):
        _, data = http_request(base.rstrip("/") + "/api/solve",
                               {"offset": 0.45, "flow": 1.0, "grid": 256})
        sigs.add(json.dumps(data, sort_keys=True, ensure_ascii=False))
    rep.check(len(sigs) == 1, "HTTP 右极限工况重复 3 次结果一致")

    # 越界/非法输入：必须 400 且只报错
    bad_payloads = [
        ("offset 超上限", {"offset": 0.5, "flow": 1, "grid": 128}),
        ("offset 超下限", {"offset": -0.5, "flow": 1, "grid": 128}),
        ("flow 超上限", {"offset": 0, "flow": 2.1, "grid": 128}),
        ("flow 超下限", {"offset": 0, "flow": 0.4, "grid": 128}),
        ("grid 非法档", {"offset": 0, "flow": 1, "grid": 100}),
        ("缺参数", {"offset": 0, "flow": 1}),
        ("类型错误", {"offset": "x", "flow": 1, "grid": 128}),
        ("NaN", {"offset": float("nan"), "flow": 1, "grid": 128}),
    ]
    for label, payload in bad_payloads:
        status, data = http_request(base.rstrip("/") + "/api/solve", payload)
        rep.check(status == 400 and data.get("ok") is False and bool(data.get("error")),
                  f"越界/非法输入「{label}」返回 400 与中文错误")

    # 改回合法值可重算（越界后恢复）
    status, data = http_request(base.rstrip("/") + "/api/solve",
                                {"offset": 0.0, "flow": 1.0, "grid": 128})
    rep.check(status == 200 and data.get("ok") is True, "越界后改回合法值可重新试算（恢复）")
    status, data = http_request(base.rstrip("/") + "/api/solve",
                                {"offset": -0.45, "flow": 1.0, "grid": 256})
    rep.check(status == 200 and data.get("ok") is True, "恢复后左极限样例可算")

    # ---- 调温 HTTP 契约 ----
    for grid in (128, 256):
        payload = dict(THERMAL_REF, grid=grid)
        status, data = http_request(base.rstrip("/") + "/api/thermal/solve", payload)
        ok = status == 200 and data.get("ok") is True
        rep.check(ok, f"调温 HTTP N={grid} → 200 且 ok")
        if ok:
            rep.check(abs(data["outlet_mean_flow"] - THERMAL_REF_MEAN) <= THERMAL_TOL,
                      f"调温 HTTP N={grid} 均温绝对误差 ≤ {THERMAL_TOL}")
            rep.check(abs(data["exceed_fraction"] - THERMAL_REF_OVER) <= THERMAL_TOL,
                      f"调温 HTTP N={grid} 超温占比绝对误差 ≤ {THERMAL_TOL}")

    # 调温越界/非法输入：必须 400 且只报错
    th_bad = [
        ("flow 超上限", dict(THERMAL_REF, flow=2.1, grid=128)),
        ("flow 超下限", dict(THERMAL_REF, flow=0.4, grid=128)),
        ("length1 超上限", dict(THERMAL_REF, length1=60.0, grid=128)),
        ("length2 超下限", dict(THERMAL_REF, length2=0.001, grid=128)),
        ("wall1 超上限", dict(THERMAL_REF, wall1=1.2, grid=128)),
        ("wall2 超下限", dict(THERMAL_REF, wall2=-0.5, grid=128)),
        ("limit 超上限", dict(THERMAL_REF, limit=1.5, grid=128)),
        ("grid 非法档", dict(THERMAL_REF, grid=100)),
        ("缺参数", {k: v for k, v in THERMAL_REF.items() if k != "limit"} | {"grid": 128}),
        ("类型错误", dict(THERMAL_REF, length1="x", grid=128)),
    ]
    for label, payload in th_bad:
        status, data = http_request(base.rstrip("/") + "/api/thermal/solve", payload)
        rep.check(status == 400 and data.get("ok") is False and bool(data.get("error")),
                  f"调温越界/非法输入「{label}」返回 400 与中文错误")

    # 调温越界后改回合法值可重算
    status, data = http_request(base.rstrip("/") + "/api/thermal/solve",
                                dict(THERMAL_REF, grid=128))
    rep.check(status == 200 and data.get("ok") is True, "调温越界后改回合法值可重算")


if __name__ == "__main__":
    raise SystemExit(main())
