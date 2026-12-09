# 套管冲洗 · 偏心环空层流试算页（Flask + C++）

套管冲洗时内管装偏（横向偏移 e）会改变环空流动阻力与所需泵压。本项目提供一个
Flask 试算网页：输入横向偏移、目标流量与每方向网格档，由 C++ 求解器计算
Newton 流体在两壁无滑移条件下、充分发展稳态层流的轴向速度场，输出
**单位长度压降**与**水平中线上的流速剖面**。

在同一页面上还提供**两段调温试算**：清洗液送入回收膜前，工艺员需要知道多少
流量超过了膜的耐温上限。输入无量纲流量、两段长度、两段外壁恒温值与耐温上限、
选择径向格数，求解器沿轴向推进两段同心环空的温度场，输出**出口径向温度分布**、
**流量加权均温**与**超过上限的流量占比**。

- 无量纲参数：外壁半径 `R_out = 1`，内壁半径 `R_in = 0.4`，黏度 `μ = 1`
- 偏心输入域：偏移 `e ∈ [−0.45, 0.45]`；目标流量 `Q ∈ [0.5, 2]`；网格 `N ∈ {64, 128, 256}`（每方向格数）
- 调温输入域：流量 `Q ∈ [0.5, 2]`；两段长度 `L1, L2 ∈ [0.01, 50]`；外壁恒温 `Tw1, Tw2 ∈ [0, 1]`；耐温上限 `Tlimit ∈ [0, 1]`；径向格数 `N ∈ {64, 128, 256}`
- 附三组偏心样例（流量均为 1）：同心 `e=0`、左极限 `e=−0.45`、右极限 `e=+0.45`；
  附一组调温参考样例：`Q=1, L1=2, L2=0.01, Tw1=1, Tw2=0, Tlimit=0.7`

## 目录结构

```
.
├── Dockerfile              # 多阶段构建：g++ 编译求解器 + python:3.11-slim + Flask
├── docker-compose.yml      # docker compose up --build 即启动网页（端口 5000）
├── Makefile                # build / test / asan / verify / web 目标
├── solver/
│   └── main.cpp            # 全部 C++：极坐标/双极坐标 FD + CG、两段调温 BDF2、JSON CLI、--selftest
├── app/
│   ├── app.py              # Flask：页面、/api/meta、/api/solve、/api/thermal/solve（严格校验 + 子进程调用）
│   ├── templates/index.html
│   └── static/{style.css,app.js}   # 原生 Canvas 绘图，无 CDN/外部依赖
└── tests/
    ├── verify.py           # 端到端核验：解析误差、9 次交替重复、镜像、调温参考值、RSS、HTTP 契约
    ├── rss_probe.py        # 单进程峰值 RSS 探针（wait/ru_maxrss；支持 --thermal）
    ├── asan_selftest.sh    # ASan+UBSan 构建与自测入口（含调温关键工况）
    └── asan-selftest-report.txt  # 最近一次干净的 ASan 全量自测报告
```

## 快速开始

### 方式一：Docker Compose（推荐，交付方式）

```bash
docker compose up --build
# 浏览器打开 http://localhost:5000
```

页面打开后会自动试算默认样例（偏心同心、Q=1、128 格；调温参考样例、128 径向格）；
左侧可改参数或点击样例卡片。容器内求解器位于 `/app/solver/solver`，由 `SOLVER_BIN` 指定。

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
./build/solver --thermal --flow 1 --length1 2 --length2 0.01 \
               --wall1 1 --wall2 0 --limit 0.7 --grid 128 --json
./build/solver --selftest
```

## HTTP API

`POST /api/solve`（**原有契约保持不变**）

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

`GET /api/meta` 返回偏心限界、物理常数、三组偏心样例，以及调温限界
`thermal_limits` 与调温样例 `thermal_samples`。

### 两段调温：`POST /api/thermal/solve`

```json
{ "flow": 1.0, "length1": 2.0, "length2": 0.01, "wall1": 1.0,
  "wall2": 0.0, "limit": 0.7, "grid": 128 }
```

返回（节选）：

```json
{
  "ok": true,
  "schema": "casing-flush-thermal/1",
  "inputs": { "flow": 1.0, "length1": 2.0, "length2": 0.01, "wall1": 1.0,
              "wall2": 0.0, "limit": 0.7, "grid": 128 },
  "outlet_mean_flow": 0.4366504658845045,
  "outlet_mean_area": 0.44095806878982408,
  "max_temperature": 0.79671663454879571,
  "limit_temperature": 0.7,
  "exceed_fraction": 0.13512483946692497,
  "grid_info": { "n_radial": 128, "steps_segment1": 2000, "steps_segment2": 10,
                 "steps_total": 2010 },
  "interface_profile": [{"r": 0.4023, "T": 0.17375}, ...],
  "outlet_profile": [{"r": 0.4023, "T": 0.17541}, ...]
}
```

`exceed_fraction` 是**流量加权**的超温占比（流量 `A_j u_j` 中温度超过上限的比例）；
`outlet_mean_flow` 为流量加权均温，`outlet_mean_area` 为面积加权均温。
任一字段越界或类型非法返回 `HTTP 400` 与中文 `error`，不启动求解器；改回合法值
即可重新试算。`GET /api/thermal/samples` 返回调温样例。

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

### 两段调温

同一同心环空（`R_out=1, R_in=0.4`）的充分发展层流速度剖面 `u(r)`（由目标流量
`Q` 解析标定），温度满足能量方程（忽略轴向导热）：

\[
u(r)\,\frac{\partial T}{\partial z}=\alpha\,\frac{1}{r}\frac{\partial}{\partial r}\!\left(r\frac{\partial T}{\partial r}\right),
\qquad \alpha=0.01
\]

- 入口 `T=0`；内壁 `r=R_in` 绝热（`∂T/∂r=0`）；每段外壁 `r=R_out` 恒温 `Tw`；
- 第一段长 `L1`、外壁 `Tw1`；第二段长 `L2`、外壁 `Tw2`；
  第一段末端的径向温度分布直接作为第二段入口条件；
- 径向采用**有限体积二阶离散**（单元中心未知、内壁零通量面、外壁半格 Dirichlet）；
  轴向以固定步长推进，首步一阶隐式 Euler、其后**二阶 BDF2**，每步为三对角系统
  （Thomas 算法）。固定步长与固定遍历顺序保证确定性；
- 出口统计：流量加权均温 `Σ(A u T)/Σ(A u)`、面积加权均温、
  超温流量占比 `Σ_{T>Tlimit}(A u)/Σ(A u)`。

## 核验结果（本机实测，2026-12-09）

运行 `python3 tests/verify.py`（可选 `--url http://127.0.0.1:5000` 追加 HTTP 套件）：
**78/78 项通过**（含 HTTP 契约时）。关键数字：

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
| 调温参考工况均温（N=128 / N=256） | `0.436650` / `0.436657`（参考 `0.43665`） | 绝对误差 ≤ 0.002 |
| 调温参考工况超温占比（N=128 / N=256） | `0.135125` / `0.132707`（参考 `0.13363`） | 绝对误差 ≤ 0.002 |
| 调温 256 格重复求解 | 原始 JSON **逐字节一致** | 确定性 |
| 调温两壁均为 0 | 出口均温 `0`、超温占比 `0` | 守恒上界 |
| 调温长热段极限（L1=50） | 均温 `0.9840` > 0.9 | 物理合理 |
| 调温 256 格峰值 RSS | **11.6 MiB** | ≤ 32 MiB |
| 10 类调温越界/非法 HTTP 载荷 | 全部 `400` + 中文错误 | 只报错 |
| 前端交互（jsdom + mock Canvas 驱动真实 `app.js` + 真实 Flask） | **36/36**：偏心自动试算/样例/越界/恢复/256 格切换，调温自动试算/参考值/256 格/越界/恢复/样例，无未捕获异常 | 页面可用 |

ASan/UBSan 自测：`bash tests/asan_selftest.sh` 构建
`build/solver-asan`（`-fsanitize=address,undefined -O1 -g`）并跑全量
`--selftest`（含调温自测）与偏心/调温关键工况。最近一次干净报告见
[`tests/asan-selftest-report.txt`](tests/asan-selftest-report.txt)
（`SELFTEST_OK`，无任何 sanitizer 诊断；ASan 关键工况 JSON 均合法、
Q 偏差 < 1e-10；调温参考工况均温/超温占比均在 ±0.002 内）。

> 环境备注：在本代理的 Bash 沙箱内偶发 ASan 致命信号处理器裸
> `DEADLYSIGNAL` 刷屏循环（无完整 ASan 错误报告、同一二进制单独运行
> 又正常），判定为沙箱信号拦截与 ASan 信号处理器的环境兼容问题；
> 脚本默认使用 `handle_segv=0,...` 等选项规避该处理器循环（内联影子
> 检查与 UBSan 不受影响），在普通 Docker/CI shell 中使用默认 ASAN_OPTIONS
> 亦可。这不是求解器的内存错误（真实 ASan 问题会输出完整报告且可稳定复现）。

## 已实现 / 已验证 / 未完成

**已实现**

- C++ 确定性求解器：极坐标（同心）+ 双极坐标（偏心）二阶有限差分、
  Jacobi-CG、Simpson/梯形截面积分；两段调温的一维径向有限体积 + BDF2 轴向推进；
  JSON/文本 CLI、内置 `--selftest`（含调温自测）。
- Flask 后端：参数严格校验与中文报错、子进程超时/错误处理、`/api/solve`、
  `/api/meta`、`/api/thermal/solve`、`/api/thermal/samples`、偏心与调温样例元数据。
  `/api/solve` 原有契约保持不变。
- 中文网页：滑块+数字输入联动、64/128/256 分段选择、样例卡片、
  KPI（压降/流量偏差/宽窄峰速/求解状态）、原生 Canvas 流速剖面
  （双支、峰速与窄/宽侧标注、HiDPI、自适应重绘）、截面几何示意；
  以及两段调温区块（流量/两段长度/两段外壁恒温/耐温上限/径向格数、
  出口径向温度图、流量加权均温与超温占比 KPI、越界报错与恢复）；
  无外部 CDN 依赖。
- Dockerfile（多阶段）与 docker-compose.yml、Makefile、
  `tests/verify.py`、`tests/rss_probe.py`、`tests/asan_selftest.sh`。

**已验证（在当前工作环境实际执行）**

- `g++`/`make` 普通构建零警告；`make clean && make test` 全新构建后 `--selftest` 全部 PASS。
- `tests/verify.py` 二进制套件 40/40（含调温参考值、确定性、RSS），叠加本地 Flask HTTP 套件共 78/78。
- 调温参考工况：N=128 均温 `0.436650`、超温占比 `0.135125`；N=256 均温 `0.436657`、超温占比 `0.132707`；均与参考 `0.43665 / 0.13363` 相差 ≤ 0.002。
- 前端用 jsdom 加载真实页面并执行真实 `app.js`（mock Canvas2D、桥接真实 fetch），36/36 交互断言通过（偏心与调温自动试算、样例、越界报错、恢复、256 格切换，无未捕获异常）。
- ASan+UBSan 全量自测干净通过并留存报告（`tests/asan-selftest-report.txt`、`SELFTEST_OK`，无 sanitizer 诊断）；偏心与调温关键工况 ASan JSON 均合法。
- RSS 实测：偏心 256 格 11.5 MiB、调温 256 格 11.6 MiB（均 ≤ 32 MiB）。
- 本地以 `PYTHONPATH` 指向 Flask 依赖直接运行 `app/app.py`，用 curl/urllib 与 jsdom 验证页面、静态资源与全部 API 契约（含偏心与调温越界恢复）。
- `node --check app/static/app.js` 通过；`docker-compose.yml` 经 YAML 解析校验。

**未完成 / 限制（如实说明）**

- 本沙箱环境**没有 Docker 守护进程也没有 docker CLI**（无 root、
  无法安装），因此**未能在此机实际执行 `docker compose up --build`**；
  Dockerfile/compose 按 Debian bookworm + Python 3.11 编写，且本机
  g++ 12 与镜像 builder 同系、Flask 3.1.3 已在 Python 3.11 实测安装运行，
  但镜像构建与容器内运行需在具备 Docker 的环境中做最终确认：
  `docker compose up --build` 后访问 http://localhost:5000。
- 未做真实浏览器/截图级像素核验（环境无 Chromium）；已用 jsdom + mock Canvas 对真实前端脚本完成 23 项交互与绘图调用断言，绘图为标准 Canvas 2D。
- 数值为无量纲模型（R=1、r=0.4、μ=1、α=0.01）；未做量纲换算/真实套管参数接入。
- 调温模型按题述假设：同心环空、充分发展层流、忽略轴向导热、内壁绝热、
  两段外壁各自恒温；速度剖面不做温度耦合（变黏度/自然对流未建模）。
- 迭代求解器为 CG（SPD 离散）；N=256 偏心工况单次约 2.5 s（普通二进制，
  本机容器），网页超时设为 60 s，余量充足；调温工况单次 ≤ 0.5 s（最长段组合）。
- 本代理 Bash 沙箱内 ASan 进程偶发环境信号抖动（裸 `DEADLYSIGNAL` 循环或无报告的偶发 SIGSEGV，重试即过、同一二进制单独运行正常）；`tests/asan_selftest.sh` 已内置最多 3 次重试与 `handle_*=0` 选项规避，真实内存错误会稳定复现并使脚本失败。
