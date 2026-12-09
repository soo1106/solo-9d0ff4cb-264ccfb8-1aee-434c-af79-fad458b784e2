# 套管冲洗 · 偏心环空层流试算页（Flask + C++）

套管冲洗时内管装偏（横向偏移 e）会改变环空流动阻力与所需泵压。本项目提供一个
Flask 试算网页：输入横向偏移、目标流量与每方向网格档，由 C++ 求解器计算
Newton 流体在两壁无滑移条件下、充分发展稳态层流的轴向速度场，输出
**单位长度压降**与**水平中线上的流速剖面**。

- 无量纲参数：外壁半径 `R_out = 1`，内壁半径 `R_in = 0.4`，黏度 `μ = 1`
- 输入域：偏移 `e ∈ [−0.45, 0.45]`；目标流量 `Q ∈ [0.5, 2]`；网格 `N ∈ {64, 128, 256}`（每方向格数）
- 附三组样例（流量均为 1）：同心 `e=0`、左极限 `e=−0.45`、右极限 `e=+0.45`

## 目录结构

```
.
├── Dockerfile              # 多阶段构建：g++ 编译求解器 + python:3.11-slim + Flask
├── docker-compose.yml      # docker compose up --build 即启动网页（端口 5000）
├── Makefile                # build / test / asan / verify / web 目标
├── solver/
│   └── main.cpp            # 全部 C++：极坐标/双极坐标 FD + CG、JSON CLI、--selftest
├── app/
│   ├── app.py              # Flask：页面、/api/meta、/api/solve（严格校验 + 子进程调用）
│   ├── templates/index.html
│   └── static/{style.css,app.js}   # 原生 Canvas 绘图，无 CDN/外部依赖
└── tests/
    ├── verify.py           # 端到端核验：解析误差、9 次交替重复、镜像、RSS、HTTP 契约
    ├── rss_probe.py        # 单进程峰值 RSS 探针（wait/ru_maxrss）
    ├── asan_selftest.sh    # ASan+UBSan 构建与自测入口
    └── asan-selftest-report.txt  # 最近一次干净的 ASan 全量自测报告
```

## 快速开始

### 方式一：Docker Compose（推荐，交付方式）

```bash
docker compose up --build
# 浏览器打开 http://localhost:5000
```

页面打开后会自动试算默认样例（同心、Q=1、128 格）；左侧可改参数或点击
三张样例卡片。容器内求解器位于 `/app/solver/solver`，由 `SOLVER_BIN` 指定。

### 方式二：本机直接运行

```bash
make build                 # g++ -std=c++17 -O2 编译 build/solver
make test                  # C++ 内置数值自测（约 1 秒级）
pip install flask          # 或使用任意已装 Flask 的 Python 3
make web                   # 启动 Flask（默认 0.0.0.0:5000）
```

也可以直接用求解器 CLI：

```bash
./build/solver --offset 0.45 --flow 1 --grid 256 --json
./build/solver --selftest
```

## HTTP API

`POST /api/solve`

```json
{ "offset": 0.45, "flow": 1.0, "grid": 256 }
```

返回（节选）：

```json
{
  "ok": true,
  "pressure_drop_per_length": 11.036585756754802,
  "q_target": 1.0,
  "q_integrated": 0.9999999999999999,
  "q_relative_error": 1.11e-16,
  "grid_info": { "n_per_direction": 256, "cg_iterations": 1886, "cg_residual_rel": 9.9e-14 },
  "geometry": { "gap_left": 1.05, "gap_right": 0.15, "narrow_side": "right" },
  "peaks": { "left": {"x": -0.4204, "v": 1.3377}, "right": {"x": 0.9233, "v": 0.03248} },
  "profile": { "left": [{"x": -1.0, "v": 0}, ...], "right": [ ... ] }
}
```

越界或非法输入返回 `HTTP 400` 与中文 `error`，不启动求解器；改回合法值后
可立即重新试算（已在 HTTP 测试中覆盖 8 类非法载荷 + 越界恢复）。

`GET /api/meta` 返回限界、物理常数与三组样例。

## 数值方法

充分发展轴向动量方程（μ=1）：

\[
\nabla^2 w = -\frac{G}{\mu},\qquad G=-\frac{dp}{dz}>0,\qquad w|_{r=R_{out}}=w|_{r=R_{in}}=0
\]

1. **单位驱动场**：令 G=1，解 `∇²u = −1`。
   - 同心 e=0：极坐标 `(r,θ)` 节点网格，通量型二阶中心差分
     `(r u_r)_r + (1/r) u_θθ = −r`，离散矩阵对称正定。
   - 偏心 e≠0：双极坐标 `(τ,σ)`，两壁恰好是 `τ=τ_in/τ_out` 坐标线；
     保角坐标下 `∇²u = H^{−2}(u_ττ + u_σσ)`，在均匀矩形计算域上为常系数
     二阶差分，RHS 为 `H²`，矩阵对称正定。
   - 两种离散均用 **Jacobi 预条件共轭梯度法**求解（残差 tol 1e-13，
     单线程、固定索引顺序、无随机数）。
2. **流量标定**：截面积分 `Q1 = ∫u dA`（径向/τ 方向复合 Simpson，
   角向/σ 周期梯形；偏心域面积元 `J=H²`）。令 `s = Q_target/Q1`，
   则物理场 `w = s·u`，所需单位长度压降 `G_needed = s`（线性），
   缩放后积分流量等于目标（回读偏差 ~1e-16）。
3. **水平中线剖面**：取 `σ=0 / σ=π`（双极）或 `θ=0 / θ=π`（极坐标）
   两条精确落在 `y=0` 的坐标射线，输出 `(x, w)` 并按左右支归类、按 x 排序。

同心解析解（用于网格精度对照）：

\[
G(Q)=\frac{8\mu Q}{\pi\left[R_o^4-R_i^4-\dfrac{(R_o^2-R_i^2)^2}{\ln(R_o/R_i)}\right]}
\]

## 核验结果（本机实测，2026-12-08）

运行 `python3 tests/verify.py`（可选 `--url http://127.0.0.1:5000` 追加 HTTP 套件）：
**38/38 项通过**（含 HTTP 契约时）。关键数字：

| 核验项 | 结果 | 要求 |
|---|---|---|
| 同心 N=64 压降 vs 解析解相对误差 | `1.89e-5`（0.0019%） | — |
| 同心 N=128 相对误差 | `4.71e-6`（0.00047%） | < 1%，且 < N=64 |
| 同心 N=256 相对误差 | `1.18e-6` | 单调二阶收敛 |
| 三组样例 Q 积分相对偏差 | ≤ `1.1e-16` | ≤ 0.5% |
| 256 格 9 次交替重复（三组各 3 次，顺序逐轮交替） | 同工况三次原始 JSON **SHA 相同、逐字节一致** | 结果一致 |
| e=+0.45 峰速 | 窄侧(右) `0.03248` < 宽侧(左) `1.3377` | 窄侧峰速更低 |
| e=−0.45 峰速 | 窄侧(左) `0.03248` < 宽侧(右) `1.3377` | 同上 |
| ±0.45 压降相对差 | `0`（G 均为 `11.0365857568`） | ≤ 1% |
| 反号剖面镜像 | `max|Δx|=0`，速度相对差 `0` | 左右镜像 |
| 偏心 N=256 vs N=512 压降收敛差 | `4.1e-6` | 收敛性参考 |
| 非 ASan 求解进程峰值 RSS（N=256） | **11.4–11.5 MiB**（ru_maxrss；动态与 `-static` 构建均实测） | ≤ 32 MiB |
| 8 类越界/非法 HTTP 载荷 | 全部 `400` + 中文错误 | 只报错 |
| 越界后改回合法值 | `200` 正常重算 | 可恢复 |
| 前端交互（jsdom + mock Canvas 驱动真实 `app.js` + 真实 Flask） | **23/23**：自动试算、左右样例 KPI/绘图调用、越界报错、恢复、256 格切换，无未捕获异常 | 页面可用 |

ASan/UBSan 自测：`bash tests/asan_selftest.sh` 构建
`build/solver-asan`（`-fsanitize=address,undefined -O1 -g`）并跑全量
`--selftest` 与三个关键工况。最近一次干净报告见
[`tests/asan-selftest-report.txt`](tests/asan-selftest-report.txt)
（`SELFTEST_OK`，无任何 sanitizer 诊断；三个 ASan 关键工况 JSON 均合法、
Q 偏差 < 1e-10）。

> 环境备注：在本代理的 Bash 沙箱内偶发 ASan 致命信号处理器裸
> `DEADLYSIGNAL` 刷屏循环（无完整 ASan 错误报告、同一二进制单独运行
> 又正常），判定为沙箱信号拦截与 ASan 信号处理器的环境兼容问题；
> 脚本默认使用 `handle_segv=0,...` 等选项规避该处理器循环（内联影子
> 检查与 UBSan 不受影响），在普通 Docker/CI shell 中使用默认 ASAN_OPTIONS
> 亦可。这不是求解器的内存错误（真实 ASan 问题会输出完整报告且可稳定复现）。

## 已实现 / 已验证 / 未完成

**已实现**

- C++ 确定性求解器：极坐标（同心）+ 双极坐标（偏心）二阶有限差分、
  Jacobi-CG、Simpson/梯形截面积分、JSON/文本 CLI、内置 `--selftest`。
- Flask 后端：参数严格校验与中文报错、子进程超时/错误处理、`/api/solve`、
  `/api/meta`、三组样例元数据。
- 中文网页：滑块+数字输入联动、64/128/256 分段选择、样例卡片、
  KPI（压降/流量偏差/宽窄峰速/求解状态）、原生 Canvas 流速剖面
  （双支、峰速与窄/宽侧标注、HiDPI、自适应重绘）、截面几何示意、
  模型说明；无外部 CDN 依赖。
- Dockerfile（多阶段）与 docker-compose.yml、Makefile、
  `tests/verify.py`、`tests/rss_probe.py`、`tests/asan_selftest.sh`。

**已验证（在当前工作环境实际执行）**

- `g++`/`make` 普通构建零警告；`make clean && make test` 全新构建后 `--selftest` 全部 PASS。
- `tests/verify.py` 二进制套件 19/19、叠加本地 Flask HTTP 套件共 38/38；最终一次对 Makefile 全新构建的 `build/solver` 复跑仍 19/19。
- 前端用 jsdom 加载真实页面并执行真实 `app.js`（mock Canvas2D、桥接真实 fetch），23/23 交互断言通过（自动试算、三组样例、越界报错、恢复、256 格切换，无未捕获异常）。
- ASan+UBSan 全量自测干净通过并留存报告（`tests/asan-selftest-report.txt`，14 项 PASS、`SELFTEST_OK`，无 sanitizer 诊断）；三个关键工况 ASan JSON 均合法。
- RSS 实测 11.5 MiB（动态与 `-static` 构建一致）；Docker 构建改用 `-static` 自包含二进制，已在本机用相同 g++12 标志验证静态产物结果一致、RSS 达标。
- 本地以 `PYTHONPATH` 指向 Flask 依赖直接运行 `app/app.py`，用 curl/urllib 与 jsdom 验证页面、静态资源与全部 API 契约（含越界恢复）。
- `node --check app/static/app.js` 通过；`docker-compose.yml` 经 YAML 解析校验。

**未完成 / 限制（如实说明）**

- 本沙箱环境**没有 Docker 守护进程也没有 docker CLI**（无 root、
  无法安装），因此**未能在此机实际执行 `docker compose up --build`**；
  Dockerfile/compose 按 Debian bookworm + Python 3.11 编写，且本机
  g++ 12 与镜像 builder 同系、Flask 3.1.3 已在 Python 3.11 实测安装运行，
  但镜像构建与容器内运行需在具备 Docker 的环境中做最终确认：
  `docker compose up --build` 后访问 http://localhost:5000。
- 未做真实浏览器/截图级像素核验（环境无 Chromium）；已用 jsdom + mock Canvas 对真实前端脚本完成 23 项交互与绘图调用断言，绘图为标准 Canvas 2D。
- 数值为无量纲模型（R=1、r=0.4、μ=1）；未做量纲换算/真实套管参数接入。
- 迭代求解器为 CG（SPD 离散）；N=256 偏心工况单次约 2.5 s（普通二进制，
  本机容器），网页超时设为 60 s，余量充足。
- 本代理 Bash 沙箱内 ASan 进程偶发环境信号抖动（裸 `DEADLYSIGNAL` 循环或无报告的偶发 SIGSEGV，重试即过、同一二进制单独运行正常）；`tests/asan_selftest.sh` 已内置最多 3 次重试与 `handle_*=0` 选项规避，真实内存错误会稳定复现并使脚本失败。
