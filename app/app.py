#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
套管冲洗 · 偏心环空层流试算页（Flask 后端）

职责：
  * 提供试算页面与静态资源；
  * 严格校验横向偏移 / 目标流量 / 网格档（越界只返回 400 错误，不调用求解器）；
  * 以子进程方式调用 C++ 求解器（solver/main.cpp 编译产物），透传其 JSON；
  * 提供样例预设与元信息。

求解器路径可用环境变量 SOLVER_BIN 覆盖（Docker 中为 /app/solver/solver）。
"""

import json
import math
import os
import subprocess
import sys

# 本机无 root/pip 时，验证用 Flask 安装在仓库内 .localpylibs（已 gitignore）；
# 若该目录存在则加入 sys.path。Docker 镜像中不存在此目录，此段无副作用。
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOCAL_PYLIBS = os.path.join(REPO_ROOT, ".localpylibs")
if os.path.isdir(_LOCAL_PYLIBS) and _LOCAL_PYLIBS not in sys.path:
    sys.path.insert(0, _LOCAL_PYLIBS)

from flask import Flask, jsonify, render_template, request  # noqa: E402

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

SOLVER_BIN = os.environ.get(
    "SOLVER_BIN", os.path.join(REPO_ROOT, "build", "solver")
)
SOLVER_TIMEOUT = float(os.environ.get("SOLVER_TIMEOUT", "60"))

OFFSET_MIN, OFFSET_MAX = -0.45, 0.45
FLOW_MIN, FLOW_MAX = 0.5, 2.0
GRID_CHOICES = (64, 128, 256)

# 两段调温试算的输入域（见 /api/thermal/solve）
LEN_MIN, LEN_MAX = 0.01, 50.0
WALL_MIN, WALL_MAX = 0.0, 1.0

# 附在页面上的三组样例：流量均为 1，同心 + 左右极限偏心
SAMPLES = [
    {
        "id": "concentric",
        "title": "同心样例",
        "desc": "偏移 0 · 流量 1（对照解析解）",
        "offset": 0.0,
        "flow": 1.0,
    },
    {
        "id": "left-limit",
        "title": "左极限偏心",
        "desc": "偏移 −0.45 · 流量 1（内管贴左）",
        "offset": -0.45,
        "flow": 1.0,
    },
    {
        "id": "right-limit",
        "title": "右极限偏心",
        "desc": "偏移 +0.45 · 流量 1（内管贴右）",
        "offset": 0.45,
        "flow": 1.0,
    },
]

# 附在页面上的调温样例（见 /api/thermal/solve）
THERMAL_SAMPLES = [
    {
        "id": "thermal-reference",
        "title": "两段调温样例",
        "desc": "流量 1 · 长 2 / 0.01 · 外壁 1 / 0 · 上限 0.7",
        "flow": 1.0,
        "length1": 2.0,
        "length2": 0.01,
        "wall1": 1.0,
        "wall2": 0.0,
        "limit": 0.7,
    },
]

app = Flask(__name__)


def _error(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def _as_finite_number(value, name: str):
    """把 JSON 数值严格转为 float；拒绝 bool、字符串、NaN/Inf。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"参数「{name}」必须是数字")
    fv = float(value)
    if not math.isfinite(fv):
        raise ValueError(f"参数「{name}」必须是有限数值")
    return fv


def validate_payload(data):
    """返回 (offset, flow, grid) 或抛出 ValueError（中文消息）。"""
    if not isinstance(data, dict):
        raise ValueError("请求体必须是 JSON 对象")

    if "offset" not in data or "flow" not in data or "grid" not in data:
        raise ValueError("缺少参数：需要 offset（横向偏移）、flow（目标流量）、grid（每方向格数）")

    offset = _as_finite_number(data["offset"], "横向偏移")
    flow = _as_finite_number(data["flow"], "目标流量")

    grid_raw = data["grid"]
    # 网格必须是 JSON 整数档（拒绝 64.0 之外的浮点？64.0 也是合法数值，宽容接受整数值）
    if isinstance(grid_raw, bool):
        raise ValueError("网格档无效：只能是 64、128 或 256")
    if isinstance(grid_raw, int):
        grid = grid_raw
    elif isinstance(grid_raw, float) and math.isfinite(grid_raw) and grid_raw.is_integer():
        grid = int(grid_raw)
    else:
        raise ValueError("网格档无效：只能是 64、128 或 256")

    if offset < OFFSET_MIN or offset > OFFSET_MAX:
        raise ValueError(
            f"横向偏移越界：{offset:g} 不在允许范围 [{OFFSET_MIN:g}, {OFFSET_MAX:g}] 内；"
            "请改回合法值后重新试算"
        )
    if flow < FLOW_MIN or flow > FLOW_MAX:
        raise ValueError(
            f"目标流量越界：{flow:g} 不在允许范围 [{FLOW_MIN:g}, {FLOW_MAX:g}] 内；"
            "请改回合法值后重新试算"
        )
    if grid not in GRID_CHOICES:
        raise ValueError(f"每方向格数只能是 64、128 或 256，收到 {grid}")

    return offset, flow, grid


def _as_grid(value):
    """把网格字段严格转为 64/128/256。"""
    if isinstance(value, bool):
        raise ValueError("网格档无效：只能是 64、128 或 256")
    if isinstance(value, int):
        grid = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        grid = int(value)
    else:
        raise ValueError("网格档无效：只能是 64、128 或 256")
    if grid not in GRID_CHOICES:
        raise ValueError(f"径向格数只能是 64、128 或 256，收到 {grid}")
    return grid


def validate_thermal_payload(data):
    """两段调温试算输入校验；返回 dict 或抛出 ValueError（中文消息）。"""
    if not isinstance(data, dict):
        raise ValueError("请求体必须是 JSON 对象")

    required = ("flow", "length1", "length2", "wall1", "wall2", "limit", "grid")
    missing = [name for name in required if name not in data]
    if missing:
        raise ValueError(
            "缺少参数：需要 flow（无量纲流量）、length1/length2（两段长度）、"
            "wall1/wall2（两段外壁恒温值）、limit（耐温上限）、grid（径向格数）"
        )

    flow = _as_finite_number(data["flow"], "无量纲流量")
    length1 = _as_finite_number(data["length1"], "第一段长度")
    length2 = _as_finite_number(data["length2"], "第二段长度")
    wall1 = _as_finite_number(data["wall1"], "第一段外壁恒温值")
    wall2 = _as_finite_number(data["wall2"], "第二段外壁恒温值")
    limit = _as_finite_number(data["limit"], "耐温上限")
    grid = _as_grid(data["grid"])

    if flow < FLOW_MIN or flow > FLOW_MAX:
        raise ValueError(
            f"无量纲流量越界：{flow:g} 不在允许范围 [{FLOW_MIN:g}, {FLOW_MAX:g}] 内；"
            "请改回合法值后重新试算"
        )
    for name, val in (("第一段长度", length1), ("第二段长度", length2)):
        if val < LEN_MIN or val > LEN_MAX:
            raise ValueError(
                f"{name}越界：{val:g} 不在允许范围 [{LEN_MIN:g}, {LEN_MAX:g}] 内；"
                "请改回合法值后重新试算"
            )
    for name, val in (("第一段外壁恒温值", wall1), ("第二段外壁恒温值", wall2)):
        if val < WALL_MIN or val > WALL_MAX:
            raise ValueError(
                f"{name}越界：{val:g} 不在允许范围 [{WALL_MIN:g}, {WALL_MAX:g}] 内；"
                "请改回合法值后重新试算"
            )
    if limit < WALL_MIN or limit > WALL_MAX:
        raise ValueError(
            f"耐温上限越界：{limit:g} 不在允许范围 [{WALL_MIN:g}, {WALL_MAX:g}] 内；"
            "请改回合法值后重新试算"
        )

    return {
        "flow": flow,
        "length1": length1,
        "length2": length2,
        "wall1": wall1,
        "wall2": wall2,
        "limit": limit,
        "grid": grid,
    }


def run_solver(offset: float, flow: float, grid: int) -> dict:
    """调用 C++ 求解器并解析其 JSON 输出。"""
    if not os.path.exists(SOLVER_BIN):
        raise FileNotFoundError(f"求解器可执行文件不存在：{SOLVER_BIN}")

    cmd = [
        SOLVER_BIN,
        "--offset", repr(offset),
        "--flow", repr(flow),
        "--grid", str(grid),
        "--json",
    ]
    return _run_solver_cmd(cmd)


def run_thermal_solver(params: dict) -> dict:
    """调用 C++ 求解器的两段调温模式并解析 JSON。"""
    if not os.path.exists(SOLVER_BIN):
        raise FileNotFoundError(f"求解器可执行文件不存在：{SOLVER_BIN}")

    cmd = [
        SOLVER_BIN,
        "--thermal",
        "--flow", repr(params["flow"]),
        "--length1", repr(params["length1"]),
        "--length2", repr(params["length2"]),
        "--wall1", repr(params["wall1"]),
        "--wall2", repr(params["wall2"]),
        "--limit", repr(params["limit"]),
        "--grid", str(params["grid"]),
        "--json",
    ]
    return _run_solver_cmd(cmd)


def _run_solver_cmd(cmd):
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=SOLVER_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"求解超过 {SOLVER_TIMEOUT:.0f} 秒超时")
    except OSError as exc:
        raise RuntimeError(f"无法启动求解器：{exc}")

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-800:]
        raise RuntimeError(f"C++ 求解器退出码 {proc.returncode}：{detail}")

    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"求解器输出不是有效 JSON：{exc}; 输出片段：{proc.stdout[:200]!r}")

    if not result.get("ok"):
        raise RuntimeError(f"求解器返回失败：{result.get('error', '未知错误')}")
    return result


@app.route("/")
def index():
    return render_template(
        "index.html", samples=SAMPLES, thermal_samples=THERMAL_SAMPLES
    )


@app.route("/api/meta", methods=["GET"])
def api_meta():
    return jsonify(
        {
            "ok": True,
            "limits": {
                "offset": {"min": OFFSET_MIN, "max": OFFSET_MAX},
                "flow": {"min": FLOW_MIN, "max": FLOW_MAX},
                "grid": list(GRID_CHOICES),
            },
            "thermal_limits": {
                "flow": {"min": FLOW_MIN, "max": FLOW_MAX},
                "length": {"min": LEN_MIN, "max": LEN_MAX},
                "wall": {"min": WALL_MIN, "max": WALL_MAX},
                "limit": {"min": WALL_MIN, "max": WALL_MAX},
                "grid": list(GRID_CHOICES),
            },
            "physics": {
                "outer_radius": 1.0,
                "inner_radius": 0.4,
                "viscosity": 1.0,
                "thermal_diffusivity": 0.01,
            },
            "samples": SAMPLES,
            "thermal_samples": THERMAL_SAMPLES,
            "solver_bin": SOLVER_BIN,
        }
    )


@app.route("/api/solve", methods=["POST"])
def api_solve():
    try:
        payload = request.get_json(silent=True)
        offset, flow, grid = validate_payload(payload)
    except ValueError as exc:
        # 越界/格式错误：只报错，不产生求解结果
        return _error(str(exc), 400)

    try:
        result = run_solver(offset, flow, grid)
    except FileNotFoundError as exc:
        app.logger.error("solver missing: %s", exc)
        return _error(str(exc), 500)
    except (RuntimeError, subprocess.SubprocessError) as exc:
        app.logger.error("solver failed: %s", exc)
        return _error(str(exc), 502)

    return jsonify(result)


@app.route("/api/thermal/solve", methods=["POST"])
def api_thermal_solve():
    try:
        payload = request.get_json(silent=True)
        params = validate_thermal_payload(payload)
    except ValueError as exc:
        # 越界/格式错误：只报错，不产生求解结果
        return _error(str(exc), 400)

    try:
        result = run_thermal_solver(params)
    except FileNotFoundError as exc:
        app.logger.error("solver missing: %s", exc)
        return _error(str(exc), 500)
    except (RuntimeError, subprocess.SubprocessError) as exc:
        app.logger.error("thermal solver failed: %s", exc)
        return _error(str(exc), 502)

    return jsonify(result)


@app.route("/api/thermal/samples", methods=["GET"])
def api_thermal_samples():
    return jsonify({"ok": True, "samples": THERMAL_SAMPLES})


@app.route("/api/samples", methods=["GET"])
def api_samples():
    return jsonify({"ok": True, "samples": SAMPLES})


if __name__ == "__main__":
    # 容器内由 Dockerfile CMD 启动；本地调试同样可用
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), threaded=True)
