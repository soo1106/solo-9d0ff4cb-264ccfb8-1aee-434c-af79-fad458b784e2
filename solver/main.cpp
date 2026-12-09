// =============================================================================
// 套管冲洗 · 偏心环空充分发展稳态层流求解器
//
// 物理模型（无量纲，黏度 mu = 1）：
//   外壁圆   : 圆心 (0,0)   半径 R_OUT = 1.0
//   内壁管   : 圆心 (e,0)   半径 R_IN  = 0.4,  e ∈ [-0.45, 0.45]
//   两壁无滑移: w = 0
//   充分发展轴向流动: 0 = -dP/dz + mu * laplacian(w)
//   令单位长度压降 G = -dP/dz (>0)，mu=1，则  laplacian(u) = -1  (G=1)
//
// 数值方法：
//   * e = 0（同心）: 极坐标 (r, theta) 节点网格，通量型二阶中心差分，
//     离散矩阵对称正定，Jacobi 预条件 CG。
//   * e != 0（偏心）: 双极坐标 (tau, sigma)，两圆恰为 tau = 常数坐标线；
//     保角坐标下 laplacian(w) = H^-2 (w_tautau + w_sigmasigma)，
//     矩形计算域上为常系数二阶差分，矩阵对称正定，Jacobi 预条件 CG。
//   * 先求 G=1 的单位驱动场 u 与其截面积分 Q1；线性缩放 w = s*u，
//     s = Q_target / Q1，则所需单位长度压降 G_needed = s。
//   * 截面积分用复合 Simpson（径向/ta u 方向，N 为偶数）+ 周期梯形（角向）。
//
// 确定性：单线程、固定顺序、无随机数；同输入同二进制结果逐位一致。
// =============================================================================

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

using namespace std;

static const double PI = 3.14159265358979323846264338327950288;
static const double R_OUT = 1.0;
static const double R_IN  = 0.4;
static const double MU    = 1.0;
static const double E_MAX = 0.45;
static const double Q_MIN = 0.5;
static const double Q_MAX = 2.0;
static const double E_POLAR_LIMIT = 1e-9;  // |e| 小于此值按同心极坐标处理

// ---------------------------------------------------------------------------
// 数据结构
// ---------------------------------------------------------------------------
struct ProfilePoint { double x; double v; };

struct SideResult {
    vector<ProfilePoint> pts;  // 按 x 升序
    double peakV = 0.0;
    double peakX = 0.0;
};

struct SolveResult {
    bool ok = false;
    string error;

    double e = 0.0;
    double qTarget = 1.0;
    int N = 0;

    double G = 0.0;              // 目标流量下的单位长度压降 (-dp/dz)
    double q1 = 0.0;             // G=1 场的截面积分流量
    double qIntegrated = 0.0;    // 缩放后 Simpson 截面积分
    double qRelErr = 0.0;

    int iters = 0;
    double residRel = 0.0;
    int unknowns = 0;
    string method;

    double gapLeft = 0.0;
    double gapRight = 0.0;
    string narrowSide;           // "left" / "right" / "none"

    SideResult left;
    SideResult right;
};

// ---------------------------------------------------------------------------
// 解析解：同心圆环（用于网格精度对照）
//   w(r) = G/(4 mu) [ Ro^2 - r^2 - (Ro^2-Ri^2) ln(Ro/r)/ln(Ro/Ri) ]
//   Q    = pi G/(8 mu) [ Ro^4 - Ri^4 - (Ro^2-Ri^2)^2 / ln(Ro/Ri) ]
// ---------------------------------------------------------------------------
static double annularLogTerm(double Ro, double Ri) {
    return log(Ro / Ri);
}

static double analyticQForG(double G, double Ro, double Ri, double mu) {
    double L = annularLogTerm(Ro, Ri);
    double D = pow(Ro, 4) - pow(Ri, 4) - pow(Ro * Ro - Ri * Ri, 2) / L;
    return PI * G / (8.0 * mu) * D;
}

static double analyticGForQ(double Q, double Ro, double Ri, double mu) {
    return Q / analyticQForG(1.0, Ro, Ri, mu);
}

// ---------------------------------------------------------------------------
// 双极坐标几何
//
// 物理坐标 (x,y)（外圆中心在原点，内圆中心在 (e,0)）与双极坐标的关系：
//   x = x0 + a sinh(tau)/(cosh(tau)-cos(sigma))
//   y =       a sin(sigma)/(cosh(tau)-cos(sigma))
//   尺度因子 H = a/(cosh(tau)-cos(sigma)) （两方向相等，保角）
// 常数 tau 线是圆心在 x = x0 + a coth(tau)、半径 a/|sinh(tau)| 的圆。
// 由两圆的圆心/半径反解 x0、a 与两壁的 tau。
// ---------------------------------------------------------------------------
struct Bipolar {
    double e = 0.0;
    double x0 = 0.0;
    double a = 0.0;
    double tauIn = 0.0;   // 内壁（j=0）的 tau
    double tauOut = 0.0;  // 外壁（j=N）的 tau
    double Ltau = 0.0;    // |tauOut - tauIn|
    int signT = 1;        // tau(j) = tauIn + signT * Ltau * j/N

    double tauAt(int j, int N) const {
        return tauIn + signT * (Ltau * static_cast<double>(j) / N);
    }

    void map(double tau, double sigma, double &x, double &y, double &H) const {
        double den = cosh(tau) - cos(sigma);
        x = x0 + a * sinh(tau) / den;
        y = a * sin(sigma) / den;
        H = a / den;
    }
};

static Bipolar makeBipolar(double e) {
    Bipolar b;
    b.e = e;
    // 令两圆在平移坐标系 X = x - x0 中满足 圆心^2 - 半径^2 = a^2
    b.x0 = (e * e + R_OUT * R_OUT - R_IN * R_IN) / (2.0 * e);
    double aa = b.x0 * b.x0 - R_OUT * R_OUT;
    if (aa < 0.0) aa = 0.0;  // 浮点保护
    b.a = sqrt(aa);

    auto tauForCircle = [&](double centerPhys, double R) {
        double xcShifted = centerPhys - b.x0;       // 该圆在双极坐标系中的圆心
        double tAbs = asinh(b.a / R);                // |sinh(tau)| = a/R
        return xcShifted >= 0.0 ? tAbs : -tAbs;
    };

    b.tauOut = tauForCircle(0.0, R_OUT);   // 外圆中心物理坐标 0
    b.tauIn  = tauForCircle(e, R_IN);      // 内圆中心物理坐标 e
    b.Ltau = fabs(b.tauOut - b.tauIn);
    b.signT = (b.tauOut >= b.tauIn) ? 1 : -1;
    return b;
}

// ---------------------------------------------------------------------------
// 矩阵自由 CG（Jacobi 预条件，对角元由 diag[k] 给出）
// apply(p, Ap) 计算 A*p。返回 false 表示不收敛/非有限。
// ---------------------------------------------------------------------------
template <class Apply>
static bool cgSolve(int M, const vector<double> &b, const vector<double> &diag,
                     Apply apply, double tol, int maxIter,
                     vector<double> &x, int &iters, double &residRel) {
    x.assign(M, 0.0);
    vector<double> r(M), z(M), p(M), Ap(M);

    double bn2 = 0.0;
    for (int k = 0; k < M; ++k) bn2 += b[k] * b[k];
    double bn = sqrt(bn2);
    if (bn == 0.0) { iters = 0; residRel = 0.0; return true; }

    for (int k = 0; k < M; ++k) {
        r[k] = b[k];
        z[k] = r[k] / diag[k];
        p[k] = z[k];
    }
    double rsOld = 0.0;
    for (int k = 0; k < M; ++k) rsOld += r[k] * z[k];

    iters = 0;
    residRel = 1.0;
    for (int it = 0; it < maxIter; ++it) {
        iters = it + 1;
        apply(p, Ap);

        double pAp = 0.0;
        for (int k = 0; k < M; ++k) pAp += p[k] * Ap[k];
        if (!(pAp > 0.0) || !isfinite(pAp)) return false;

        double alpha = rsOld / pAp;
        double rr2 = 0.0;
        for (int k = 0; k < M; ++k) {
            x[k] += alpha * p[k];
            r[k] -= alpha * Ap[k];
            z[k] = r[k] / diag[k];
            rr2 += r[k] * r[k];
        }
        residRel = sqrt(rr2) / bn;
        if (residRel <= tol) return true;

        double rsNew = 0.0;
        for (int k = 0; k < M; ++k) rsNew += r[k] * z[k];
        if (!(rsNew > 0.0) || !isfinite(rsNew)) return false;

        double beta = rsNew / rsOld;
        for (int k = 0; k < M; ++k) p[k] = z[k] + beta * p[k];
        rsOld = rsNew;
    }
    return residRel <= 1e-9;  // 达到最大迭代但残差已足够小仍视为可用
}

// Simpson 权重（N 必须为偶数）：端点 1，奇数点 4，偶数内点 2
static vector<double> simpsonWeights(int N) {
    vector<double> w(N + 1);
    for (int j = 0; j <= N; ++j) {
        if (j == 0 || j == N) w[j] = 1.0;
        else if (j % 2 == 1) w[j] = 4.0;
        else w[j] = 2.0;
    }
    return w;
}

// 由两列射线节点构造按 x 升序的剖面，并统计内点峰值
static SideResult buildSide(const vector<ProfilePoint> &ray) {
    SideResult s;
    s.pts = ray;
    sort(s.pts.begin(), s.pts.end(),
         [](const ProfilePoint &a, const ProfilePoint &b) { return a.x < b.x; });
    s.peakV = -1.0;
    for (const auto &p : ray) {
        // 端点是壁面零速点；峰值只取内部节点（ray 两端即 j=0/N）
        if (p.v > s.peakV) { s.peakV = p.v; s.peakX = p.x; }
    }
    // ray 中包含壁面零点不会成为最大（物理场严格为正），无需特殊剔除
    return s;
}

// 由两条水平中线射线构造左右分支剖面（射线速度已乘缩放系数），
// 按射线外壁端点 j=N 的 x 符号归类为 left/right，并按 x 升序输出。
static void finalizeResult(SolveResult &R,
                           const vector<ProfilePoint> &rayA,
                           const vector<ProfilePoint> &rayB) {
    SideResult a = buildSide(rayA);
    SideResult b = buildSide(rayB);
    double outerAx = rayA.back().x;  // 构造 ray 时按 j=0..N 顺序，back 为 j=N 外壁
    if (outerAx >= 0.0) { R.right = a; R.left = b; }
    else { R.left = a; R.right = b; }
}

// ---------------------------------------------------------------------------
// 同心：极坐标通量型二阶差分
//   方程乘 r 后: (r u_r)_r + (1/r) u_theta theta = -r
//   径向面通量用 r_{j±1/2}，离散矩阵对称；角向周期。
// ---------------------------------------------------------------------------
static SolveResult solveConcentric(double qTarget, int N) {
    SolveResult R;
    R.ok = false;
    R.e = 0.0;
    R.qTarget = qTarget;
    R.N = N;
    R.method = "polar-flux-fd-cg";
    R.gapLeft = R_OUT - R_IN;
    R.gapRight = R_OUT - R_IN;
    R.narrowSide = "none";

    const double hr = (R_OUT - R_IN) / N;
    const double hs = 2.0 * PI / N;

    vector<double> r(N + 1);
    for (int j = 0; j <= N; ++j) r[j] = R_IN + j * hr;

    const int M = (N - 1) * N;
    R.unknowns = M;
    vector<double> b(M), diag(M), cP(M), cM(M), cT(M);

    auto kid = [N](int j, int i) { return (j - 1) * N + i; };

    for (int j = 1; j <= N - 1; ++j) {
        double rp = r[j] + 0.5 * hr;
        double rm = r[j] - 0.5 * hr;
        double cp = rp / (hr * hr);
        double cm = rm / (hr * hr);
        double ct = 1.0 / (r[j] * hs * hs);
        for (int i = 0; i < N; ++i) {
            int k = kid(j, i);
            cP[k] = cp; cM[k] = cm; cT[k] = ct;
            diag[k] = cp + cm + 2.0 * ct;
            b[k] = r[j];  // A u = r  (A = -离散算子)
        }
    }

    auto getU = [&](const vector<double> &x, int j, int i) -> double {
        if (j <= 0 || j >= N) return 0.0;  // 壁面 u=0
        i %= N;
        if (i < 0) i += N;
        return x[kid(j, i)];
    };

    auto apply = [&](const vector<double> &p, vector<double> &Ap) {
        for (int j = 1; j <= N - 1; ++j) {
            for (int i = 0; i < N; ++i) {
                int k = kid(j, i);
                Ap[k] = diag[k] * p[k]
                      - cP[k] * getU(p, j + 1, i)
                      - cM[k] * getU(p, j - 1, i)
                      - cT[k] * getU(p, j, i + 1)
                      - cT[k] * getU(p, j, i - 1);
            }
        }
    };

    vector<double> x;
    int iters = 0;
    double resid = 0.0;
    if (!cgSolve(M, b, diag, apply, 1e-13, 40000, x, iters, resid)) {
        R.error = "concentric CG failed to converge";
        return R;
    }
    R.iters = iters;
    R.residRel = resid;

    vector<double> U((N + 1) * N, 0.0);
    for (int j = 1; j <= N - 1; ++j)
        for (int i = 0; i < N; ++i)
            U[j * N + i] = x[kid(j, i)];

    // Q1 = ∫ u dA = ∫∫ u r dr dtheta；径向 Simpson，角向周期梯形
    vector<double> sw = simpsonWeights(N);
    double q1 = 0.0;
    for (int i = 0; i < N; ++i)
        for (int j = 0; j <= N; ++j)
            q1 += sw[j] * r[j] * U[j * N + i];
    q1 *= (hr / 3.0) * hs;
    if (!(q1 > 0.0) || !isfinite(q1)) { R.error = "bad Q1"; return R; }
    R.q1 = q1;

    double scale = qTarget / q1;
    R.G = scale;  // 线性缩放：G 与 Q 成正比
    R.qIntegrated = q1 * scale;
    R.qRelErr = fabs(R.qIntegrated - qTarget) / qTarget;

    // 水平中线两条射线：theta=0（右，x=+r）与 theta=pi（左，x=-r）
    vector<ProfilePoint> rayRight, rayLeft;
    for (int j = 0; j <= N; ++j) {
        double v = scale * U[j * N + 0];          // i=0, theta=0
        rayRight.push_back({r[j], v});
        double v2 = scale * U[j * N + N / 2];     // i=N/2, theta=pi
        rayLeft.push_back({-r[j], v2});
    }
    // rayRight 按 j=0(内壁 r=.4) -> j=N(外壁 r=1)，back.x=+1 归右支
    finalizeResult(R, rayRight, rayLeft);

    R.ok = true;
    return R;
}

// ---------------------------------------------------------------------------
// 偏心：双极坐标常系数差分 + CG
// ---------------------------------------------------------------------------
static SolveResult solveEccentric(double e, double qTarget, int N) {
    SolveResult R;
    R.ok = false;
    R.e = e;
    R.qTarget = qTarget;
    R.N = N;
    R.method = "bipolar-conformal-fd-cg";
    R.gapRight = R_OUT - (e + R_IN);   // 右侧间隙（内圆右缘 e+Ri 到外圆右缘 1）
    R.gapLeft  = (e - R_IN) + R_OUT;   // 左侧间隙（内圆左缘 e-Ri 到外圆左缘 -1）
    if (R.gapRight < R.gapLeft - 1e-12) R.narrowSide = "right";
    else if (R.gapLeft < R.gapRight - 1e-12) R.narrowSide = "left";
    else R.narrowSide = "none";

    Bipolar bp = makeBipolar(e);
    const double ht = bp.Ltau / N;
    const double hs = 2.0 * PI / N;
    const double at = 1.0 / (ht * ht);
    const double as = 1.0 / (hs * hs);
    const double diag0 = 2.0 * (at + as);

    const int M = (N - 1) * N;
    R.unknowns = M;
    vector<double> b(M), diag(M), Hgrid((N + 1) * N, 0.0);

    auto kid = [N](int j, int i) { return (j - 1) * N + i; };

    for (int j = 0; j <= N; ++j) {
        double tau = bp.tauAt(j, N);
        for (int i = 0; i < N; ++i) {
            double sig = 2.0 * PI * i / N;
            double x, y, H;
            bp.map(tau, sig, x, y, H);
            Hgrid[j * N + i] = H;
            if (j >= 1 && j <= N - 1) {
                int k = kid(j, i);
                b[k] = H * H;     // A u = H^2 （变换后方程 u_tt+u_ss = -H^2）
                diag[k] = diag0;
            }
        }
    }

    auto getU = [&](const vector<double> &x, int j, int i) -> double {
        if (j <= 0 || j >= N) return 0.0;
        i %= N;
        if (i < 0) i += N;
        return x[kid(j, i)];
    };

    auto apply = [&](const vector<double> &p, vector<double> &Ap) {
        for (int j = 1; j <= N - 1; ++j) {
            for (int i = 0; i < N; ++i) {
                int k = kid(j, i);
                Ap[k] = diag[k] * p[k]
                      - at * getU(p, j + 1, i)
                      - at * getU(p, j - 1, i)
                      - as * getU(p, j, i + 1)
                      - as * getU(p, j, i - 1);
            }
        }
    };

    vector<double> x;
    int iters = 0;
    double resid = 0.0;
    if (!cgSolve(M, b, diag, apply, 1e-13, 40000, x, iters, resid)) {
        R.error = "bipolar CG failed to converge";
        return R;
    }
    R.iters = iters;
    R.residRel = resid;

    vector<double> U((N + 1) * N, 0.0);
    for (int j = 1; j <= N - 1; ++j)
        for (int i = 0; i < N; ++i)
            U[j * N + i] = x[kid(j, i)];

    // Q1 = ∫ w dA = ∫∫ u * J dτ dσ，保角映射 J = H^2
    vector<double> sw = simpsonWeights(N);
    double q1 = 0.0;
    for (int i = 0; i < N; ++i)
        for (int j = 0; j <= N; ++j)
            q1 += sw[j] * U[j * N + i] * Hgrid[j * N + i];
    q1 *= (ht / 3.0) * hs;
    if (!(q1 > 0.0) || !isfinite(q1)) { R.error = "bad Q1"; return R; }
    R.q1 = q1;

    double scale = qTarget / q1;
    R.G = scale;
    R.qIntegrated = q1 * scale;
    R.qRelErr = fabs(R.qIntegrated - qTarget) / qTarget;

    // 水平中线：sigma=0 与 sigma=pi 两条坐标射线（y 严格为 0）
    vector<ProfilePoint> rayA, rayB;
    int iA = 0;          // sigma = 0
    int iB = N / 2;     // sigma = pi
    for (int j = 0; j <= N; ++j) {
        double tau = bp.tauAt(j, N);
        double xA, yA, HA;
        bp.map(tau, 2.0 * PI * iA / N, xA, yA, HA);
        rayA.push_back({xA, scale * U[j * N + iA]});
        double xB, yB, HB;
        bp.map(tau, 2.0 * PI * iB / N, xB, yB, HB);
        rayB.push_back({xB, scale * U[j * N + iB]});
    }
    // rayA 顺序 j=0(内壁) -> j=N(外壁)，finalize 按其外壁 x 符号归类
    finalizeResult(R, rayA, rayB);

    R.ok = true;
    return R;
}

static SolveResult solveCase(double e, double qTarget, int N) {
    if (fabs(e) <= E_POLAR_LIMIT) return solveConcentric(qTarget, N);
    return solveEccentric(e, qTarget, N);
}

// ---------------------------------------------------------------------------
// JSON / 文本输出
// ---------------------------------------------------------------------------
static string num(double v) {
    ostringstream o;
    o << setprecision(17) << v;
    return o.str();
}

static string sideJson(const SideResult &s) {
    ostringstream o;
    o << "[";
    for (size_t k = 0; k < s.pts.size(); ++k) {
        if (k) o << ",";
        o << "{\"x\":" << num(s.pts[k].x) << ",\"v\":" << num(s.pts[k].v) << "}";
    }
    o << "]";
    return o.str();
}

static string toJson(const SolveResult &R) {
    ostringstream o;
    o << "{\n";
    o << "  \"ok\": true,\n";
    o << "  \"schema\": \"casing-flush-solver/1\",\n";
    o << "  \"inputs\": {\"offset\":" << num(R.e)
      << ",\"flow\":" << num(R.qTarget) << ",\"grid\":" << R.N << "},\n";
    o << "  \"physics\": {\"outer_radius\":" << num(R_OUT)
      << ",\"inner_radius\":" << num(R_IN)
      << ",\"viscosity\":" << num(MU)
      << ",\"method\":\"" << R.method << "\"},\n";
    o << "  \"pressure_drop_per_length\": " << num(R.G) << ",\n";
    o << "  \"pressure_gradient\": " << num(R.G) << ",\n";
    o << "  \"q_target\": " << num(R.qTarget) << ",\n";
    o << "  \"q_integrated\": " << num(R.qIntegrated) << ",\n";
    o << "  \"q_relative_error\": " << num(R.qRelErr) << ",\n";
    o << "  \"q_unit_gradient\": " << num(R.q1) << ",\n";
    o << "  \"grid_info\": {\"n_per_direction\":" << R.N
      << ",\"unknowns\":" << R.unknowns
      << ",\"cg_iterations\":" << R.iters
      << ",\"cg_residual_rel\":" << num(R.residRel) << "},\n";
    o << "  \"geometry\": {\"gap_left\":" << num(R.gapLeft)
      << ",\"gap_right\":" << num(R.gapRight)
      << ",\"narrow_side\":\"" << R.narrowSide << "\"},\n";
    o << "  \"peaks\": {\"left\": {\"x\":" << num(R.left.peakX)
      << ",\"v\":" << num(R.left.peakV)
      << "}, \"right\": {\"x\":" << num(R.right.peakX)
      << ",\"v\":" << num(R.right.peakV) << "}},\n";
    o << "  \"profile\": {\"left\": " << sideJson(R.left)
      << ", \"right\": " << sideJson(R.right) << "}\n";
    o << "}\n";
    return o.str();
}

static void printHuman(const SolveResult &R) {
    cout << fixed << setprecision(6);
    cout << "=== 套管冲洗偏心环空层流试算 (C++ 求解器) ===\n";
    cout << "偏移 e = " << R.e << "  目标流量 Q = " << R.qTarget
         << "  每方向格数 N = " << R.N << "\n";
    cout << "方法: " << R.method << "  CG 迭代 " << R.iters
         << "  相对残差 " << scientific << setprecision(3) << R.residRel << "\n";
    cout << fixed << setprecision(6);
    cout << "单位长度压降 -dp/dz = " << R.G << "\n";
    cout << "截面积分流量 Q_int  = " << R.qIntegrated
         << "  (相对目标偏差 " << scientific << setprecision(3)
         << R.qRelErr * 100.0 << " %)\n";
    cout << fixed << setprecision(6);
    cout << "间隙: 左 " << R.gapLeft << "  右 " << R.gapRight
         << "  窄侧: " << R.narrowSide << "\n";
    cout << "峰速: 左 v=" << R.left.peakV << " @x=" << R.left.peakX
         << " | 右 v=" << R.right.peakV << " @x=" << R.right.peakX << "\n";
}

// ---------------------------------------------------------------------------
// 内置自测：解析解对照、网格收敛、偏心对称性/镜像、峰值次序、进程内确定性
// ---------------------------------------------------------------------------
static int runSelftest() {
    int failures = 0;
    auto check = [&](bool cond, const string &msg) {
        cout << (cond ? "  [PASS] " : "  [FAIL] ") << msg << "\n";
        if (!cond) ++failures;
    };

    cout << "== solver selftest ==\n";
    const double GanaQ1 = analyticGForQ(1.0, R_OUT, R_IN, MU);
    cout << fixed << setprecision(12);
    cout << "analytic concentric G(Q=1) = " << GanaQ1 << "\n";
    cout << "analytic Q(G=1)            = " << analyticQForG(1.0, R_OUT, R_IN, MU) << "\n";

    // --- 同心网格研究：64/128/256 对照解析解 ---
    double err[257] = {0};
    SolveResult conc[257];
    for (int N : {64, 128, 256}) {
        SolveResult R = solveCase(0.0, 1.0, N);
        if (!R.ok) {
            cout << "  [FAIL] concentric N=" << N << " solve error: " << R.error << "\n";
            ++failures;
            continue;
        }
        conc[N] = R;
        err[N] = fabs(R.G - GanaQ1) / GanaQ1;
        cout << "concentric N=" << setw(3) << N
             << "  G_num=" << setprecision(12) << R.G
             << "  relerr=" << scientific << setprecision(4) << err[N]
             << "  cg_it=" << R.iters << "  resid=" << R.residRel << "\n";
    }
    if (conc[128].ok && conc[64].ok) {
        check(err[128] < 0.01, "同心 N=128 压降对解析解相对误差 < 1%");
        check(err[128] < err[64], "同心 N=128 误差小于 N=64 误差");
        cout << "    err64=" << scientific << setprecision(4) << err[64]
             << " err128=" << err[128] << " err256=" << err[256] << "\n";
        if (conc[256].ok)
            check(err[256] < err[128], "同心 N=256 误差小于 N=128 误差（二阶收敛）");
    } else {
        ++failures;
    }

    // --- 最大偏心：±0.45，N=256 ---
    SolveResult Rp = solveCase(+E_MAX, 1.0, 256);
    SolveResult Rm = solveCase(-E_MAX, 1.0, 256);
    if (!Rp.ok || !Rm.ok) {
        cout << "  [FAIL] eccentric solve error: " << Rp.error << " / " << Rm.error << "\n";
        return ++failures;
    }
    cout << fixed << setprecision(10);
    cout << "e=+0.45: G=" << Rp.G << "  leftPeak=" << Rp.left.peakV
         << "  rightPeak=" << Rp.right.peakV << "  narrow=" << Rp.narrowSide << "\n";
    cout << "e=-0.45: G=" << Rm.G << "  leftPeak=" << Rm.left.peakV
         << "  rightPeak=" << Rm.right.peakV << "  narrow=" << Rm.narrowSide << "\n";

    double dg = fabs(Rp.G - Rm.G) / Rp.G;
    check(dg <= 0.01, "偏移反号压降相对差 <= 1%（实测 " + num(dg) + "）");
    check(Rp.narrowSide == "right", "e=+0.45 窄侧判定为右侧");
    check(Rm.narrowSide == "left", "e=-0.45 窄侧判定为左侧");
    check(Rp.right.peakV < Rp.left.peakV, "e=+0.45 窄侧(右)峰速低于宽侧(左)");
    check(Rm.left.peakV < Rm.right.peakV, "e=-0.45 窄侧(左)峰速低于宽侧(右)");
    check(Rp.qRelErr < 1e-12, "流量积分与目标一致（缩放构造，误差 < 1e-12）");

    // --- 剖面左右镜像：Rp 左支(x<0) 镜像后应与 Rm 右支一致 ---
    auto mirrorDiff = [](const SideResult &wideA, const SideResult &wideB) {
        // 两支均按 x 升序；镜像关系 wideB.x ≈ -wideA.x（顺序反转后比较）
        size_t n = min(wideA.pts.size(), wideB.pts.size());
        double maxV = 0.0, maxX = 0.0;
        double vscale = max(1.0, wideA.peakV);
        for (size_t k = 0; k < n; ++k) {
            const ProfilePoint &a = wideA.pts[k];
            const ProfilePoint &b = wideB.pts[n - 1 - k];  // 反转：x 升序镜像
            maxX = max(maxX, fabs(b.x + a.x));
            maxV = max(maxV, fabs(b.v - a.v) / vscale);
        }
        return pair<double,double>{maxX, maxV};
    };
    auto d1 = mirrorDiff(Rp.left, Rm.right);   // +e 的宽侧(左) <-> -e 的宽侧(右)
    auto d2 = mirrorDiff(Rp.right, Rm.left);   // +e 的窄侧(右) <-> -e 的窄侧(左)
    cout << "mirror max|dx| wide=" << scientific << setprecision(3) << d1.first
         << " relV=" << d1.second << " | narrow max|dx|=" << d2.first
         << " relV=" << d2.second << "\n";
    check(d1.second < 1e-8 && d2.second < 1e-8, "反号剖面左右镜像（速度相对差 < 1e-8）");
    check(d1.first < 1e-10 && d2.first < 1e-10, "镜像剖面 x 坐标严格对称（< 1e-10）");

    // --- 偏心网格收敛（64/128/256/512 对照 512）---
    SolveResult e64 = solveCase(+E_MAX, 1.0, 64);
    SolveResult e128 = solveCase(+E_MAX, 1.0, 128);
    SolveResult e512 = solveCase(+E_MAX, 1.0, 512);
    if (e64.ok && e128.ok && e512.ok) {
        double c64 = fabs(e64.G - e512.G) / e512.G;
        double c128 = fabs(e128.G - e512.G) / e512.G;
        double c256 = fabs(Rp.G - e512.G) / e512.G;
        cout << "e=+0.45 conductance convergence vs N=512:"
             << " N64=" << scientific << setprecision(4) << c64
             << " N128=" << c128 << " N256=" << c256 << "\n";
        check(c256 < 5e-4, "e=+0.45 N=256 压降相对 N=512 收敛差 < 5e-4");
        check(c128 < c64, "偏心 N=128 收敛误差小于 N=64");
    }

    // --- 进程内重复求解确定性 ---
    SolveResult Rp2 = solveCase(+E_MAX, 1.0, 256);
    bool same = Rp2.ok && Rp2.G == Rp.G && Rp2.left.pts.size() == Rp.left.pts.size();
    if (same) {
        for (size_t k = 0; k < Rp.left.pts.size(); ++k) {
            if (Rp2.left.pts[k].x != Rp.left.pts[k].x ||
                Rp2.left.pts[k].v != Rp.left.pts[k].v ||
                Rp2.right.pts[k].v != Rp.right.pts[k].v) { same = false; break; }
        }
    }
    check(same, "同进程重复求解 256 工况结果逐位一致");

    cout << (failures == 0 ? "SELFTEST_OK\n" : "SELFTEST_FAILED\n");
    return failures == 0 ? 0 : 1;
}

// ---------------------------------------------------------------------------
// CLI
// ---------------------------------------------------------------------------
static void printUsage(const char *prog) {
    cerr << "Usage:\n"
         << "  " << prog << " --offset <e> --flow <Q> --grid <64|128|256 [--json]\n"
         << "  " << prog << " --selftest\n"
         << "  " << prog << " --help\n";
}

int main(int argc, char **argv) {
    vector<string> args(argv + 1, argv + argc);
    bool wantJson = false, wantSelftest = false, wantHelp = false;
    double e = 0.0, q = 0.0;
    int N = 0;
    bool hasE = false, hasQ = false, hasN = false;

    try {
        for (size_t k = 0; k < args.size(); ++k) {
            const string &a = args[k];
            auto nextValue = [&](const string &name) -> string {
                if (k + 1 >= args.size()) throw runtime_error("missing value for " + name);
                return args[++k];
            };
            if (a == "--json") { wantJson = true; }
            else if (a == "--selftest") { wantSelftest = true; }
            else if (a == "--help" || a == "-h") { wantHelp = true; }
            else if (a == "--offset") { e = stod(nextValue(a)); hasE = true; }
            else if (a == "--flow") { q = stod(nextValue(a)); hasQ = true; }
            else if (a == "--grid") { N = stoi(nextValue(a)); hasN = true; }
            else { cerr << "unknown argument: " << a << "\n"; printUsage(argv[0]); return 2; }
        }
    } catch (const exception &ex) {
        cerr << "argument parse error: " << ex.what() << "\n";
        printUsage(argv[0]);
        return 2;
    }

    if (wantHelp) { printUsage(argv[0]); return 0; }
    if (wantSelftest) return runSelftest();

    if (!hasE || !hasQ || !hasN) {
        cerr << "error: --offset, --flow and --grid are required\n";
        printUsage(argv[0]);
        return 2;
    }
    if (!isfinite(e) || e < -E_MAX || e > E_MAX) {
        cerr << "validation error: offset must be within [-0.45, 0.45], got " << e << "\n";
        return 2;
    }
    if (!isfinite(q) || q < Q_MIN || q > Q_MAX) {
        cerr << "validation error: flow must be within [0.5, 2.0], got " << q << "\n";
        return 2;
    }
    if (N != 64 && N != 128 && N != 256) {
        cerr << "validation error: grid must be one of 64, 128, 256, got " << N << "\n";
        return 2;
    }

    SolveResult R = solveCase(e, q, N);
    if (!R.ok) {
        cerr << "solver error: " << R.error << "\n";
        return 1;
    }
    if (wantJson) cout << toJson(R);
    else printHuman(R);
    return 0;
}
