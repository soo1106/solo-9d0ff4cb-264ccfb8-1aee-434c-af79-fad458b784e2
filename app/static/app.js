/* 套管冲洗试算页前端逻辑：参数同步、校验、调用 /api/solve、Canvas 绘图 */
(function () {
  "use strict";

  // ---------------- DOM ----------------
  const $ = (id) => document.getElementById(id);
  const offsetRange = $("offset-range");
  const offsetNumber = $("offset-number");
  const flowRange = $("flow-range");
  const flowNumber = $("flow-number");
  const gridButtons = Array.from(document.querySelectorAll(".seg-btn"));
  const computeBtn = $("compute-btn");
  const errorBanner = $("error-banner");
  const sampleButtons = Array.from(document.querySelectorAll(".sample-btn"));
  const chartCanvas = $("profile-chart");
  const geomCanvas = $("geom-canvas");
  const chartEmpty = $("chart-empty");

  const LIMITS = { offset: [-0.45, 0.45], flow: [0.5, 2.0], grid: [64, 128, 256] };
  let selectedGrid = 128;
  let lastResult = null;

  // ---------------- 工具 ----------------
  function f5(v) {
    if (v === null || v === undefined || !isFinite(v)) return "—";
    return String(parseFloat(Number(v).toPrecision(5)));
  }

  function showError(msg) {
    errorBanner.textContent = msg;
    errorBanner.hidden = false;
  }
  function clearError() {
    errorBanner.hidden = true;
    errorBanner.textContent = "";
  }

  function setLoading(loading) {
    computeBtn.disabled = loading;
    computeBtn.classList.toggle("is-loading", loading);
    computeBtn.querySelector(".btn-label").textContent = loading ? "求解中…" : "开始试算";
  }

  // ---------------- 参数收集与校验（与后端一致） ----------------
  function collectPayload() {
    const eRaw = offsetNumber.value.trim();
    const qRaw = flowNumber.value.trim();
    const e = Number(eRaw);
    const q = Number(qRaw);

    if (eRaw === "" || !Number.isFinite(e)) {
      return { ok: false, error: "横向偏移必须是数字（允许范围 −0.45～0.45）。" };
    }
    if (qRaw === "" || !Number.isFinite(q)) {
      return { ok: false, error: "目标流量必须是数字（允许范围 0.5～2）。" };
    }
    if (e < LIMITS.offset[0] || e > LIMITS.offset[1]) {
      offsetNumber.classList.add("invalid");
      return {
        ok: false,
        error: `横向偏移越界：${e} 不在 [−0.45, 0.45] 内。越界不会求解；请改回合法值后重新试算。`,
      };
    }
    if (q < LIMITS.flow[0] || q > LIMITS.flow[1]) {
      flowNumber.classList.add("invalid");
      return {
        ok: false,
        error: `目标流量越界：${q} 不在 [0.5, 2] 内。越界不会求解；请改回合法值后重新试算。`,
      };
    }
    offsetNumber.classList.remove("invalid");
    flowNumber.classList.remove("invalid");
    return { ok: true, payload: { offset: e, flow: q, grid: selectedGrid } };
  }

  // ---------------- 控件同步 ----------------
  offsetRange.addEventListener("input", () => {
    offsetNumber.value = Number(offsetRange.value).toFixed(3);
    offsetNumber.classList.remove("invalid");
  });
  offsetNumber.addEventListener("input", () => {
    const v = Number(offsetNumber.value);
    if (Number.isFinite(v) && v >= -0.45 && v <= 0.45) offsetRange.value = String(v);
    offsetNumber.classList.remove("invalid");
  });
  offsetNumber.addEventListener("change", () => solve());
  offsetRange.addEventListener("change", () => solve());

  flowRange.addEventListener("input", () => {
    flowNumber.value = Number(flowRange.value).toFixed(2);
    flowNumber.classList.remove("invalid");
  });
  flowNumber.addEventListener("input", () => {
    const v = Number(flowNumber.value);
    if (Number.isFinite(v) && v >= 0.5 && v <= 2) flowRange.value = String(v);
    flowNumber.classList.remove("invalid");
  });
  flowNumber.addEventListener("change", () => solve());
  flowRange.addEventListener("change", () => solve());

  gridButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedGrid = Number(btn.dataset.grid);
      gridButtons.forEach((b) => {
        const active = b === btn;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-checked", active ? "true" : "false");
      });
      solve();
    });
  });

  sampleButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      offsetNumber.value = Number(btn.dataset.offset).toFixed(3);
      flowNumber.value = Number(btn.dataset.flow).toFixed(2);
      offsetRange.value = String(btn.dataset.offset);
      flowRange.value = String(btn.dataset.flow);
      offsetNumber.classList.remove("invalid");
      flowNumber.classList.remove("invalid");
      solve();
    });
  });

  computeBtn.addEventListener("click", () => solve());
  [offsetNumber, flowNumber].forEach((inp) =>
    inp.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") solve();
    })
  );

  function markActiveSample(payload) {
    sampleButtons.forEach((b) => {
      const match =
        Number(b.dataset.offset) === payload.offset &&
        Number(b.dataset.flow) === payload.flow;
      b.classList.toggle("is-active", match);
    });
  }

  // ---------------- 调用后端 ----------------
  async function solve() {
    const checked = collectPayload();
    if (!checked.ok) {
      showError(checked.error);
      return;
    }
    clearError();
    setLoading(true);
    try {
      const resp = await fetch("/api/solve", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(checked.payload),
      });
      let data = null;
      try { data = await resp.json(); } catch (_) { /* 非 JSON */ }
      if (!resp.ok || !data || data.ok === false) {
        showError((data && data.error) || `请求失败（HTTP ${resp.status}），请检查服务日志。`);
        return;
      }
      lastResult = data;
      render(data);
      markActiveSample(checked.payload);
    } catch (err) {
      showError("无法连接试算服务：" + err.message + "。请确认已用 Docker Compose 启动网页（或 Flask 与求解器正在运行）。");
    } finally {
      setLoading(false);
    }
  }

  // ---------------- 结果渲染 ----------------
  const METHOD_LABEL = {
    "bipolar-conformal-fd-cg": "双极坐标二阶差分 · CG",
    "polar-flux-fd-cg": "极坐标通量二阶差分 · CG",
  };

  function render(r) {
    $("kpi-g").textContent = f5(r.pressure_drop_per_length);
    $("kpi-q").textContent = f5(r.q_integrated);
    $("kpi-qt").textContent = Number(r.q_target).toFixed(3);
    $("kpi-qerr").textContent = (r.q_relative_error * 100).toExponential(1) + "%";

    const narrow = r.geometry.narrow_side;
    const pnEl = $("kpi-pn");
    const pwEl = $("kpi-pw");
    if (narrow === "right") {
      pnEl.textContent = f5(r.peaks.right.v);
      pwEl.textContent = f5(r.peaks.left.v);
      $("kpi-side").textContent = "窄侧：右间隙 " + f5(r.geometry.gap_right) +
        "；宽侧：左间隙 " + f5(r.geometry.gap_left);
    } else if (narrow === "left") {
      pnEl.textContent = f5(r.peaks.left.v);
      pwEl.textContent = f5(r.peaks.right.v);
      $("kpi-side").textContent = "窄侧：左间隙 " + f5(r.geometry.gap_left) +
        "；宽侧：右间隙 " + f5(r.geometry.gap_right);
    } else {
      pnEl.textContent = f5(r.peaks.left.v);
      pwEl.textContent = f5(r.peaks.right.v);
      pnEl.style.color = "var(--ink)";
      pwEl.style.color = "var(--ink)";
      $("kpi-side").textContent = "同心环空：左右对称，峰速相同";
    }
    if (narrow !== "none") {
      pnEl.style.color = "";
      pwEl.style.color = "";
    }

    $("kpi-grid").textContent = `${r.inputs.grid} × ${r.inputs.grid} 格`;
    $("kpi-solver").textContent =
      `${METHOD_LABEL[r.physics.method] || r.physics.method} · CG ${r.grid_info.cg_iterations} 次`;

    $("geom-gap-l").textContent = f5(r.geometry.gap_left);
    $("geom-gap-r").textContent = f5(r.geometry.gap_right);
    $("geom-narrow").textContent =
      narrow === "right" ? "右侧" : narrow === "left" ? "左侧" : "无（同心）";

    chartEmpty.style.display = "none";
    drawProfile(r);
    drawGeometry(r.inputs.offset);

    const brandInner = $("brand-inner");
    if (brandInner) brandInner.setAttribute("cx", String(20 + r.inputs.offset * 17));
  }

  // ---------------- Canvas 通用 ----------------
  function prepareCanvas(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(280, rect.width);
    const h = Math.max(220, rect.height);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function niceStep(raw) {
    if (raw <= 0 || !isFinite(raw)) return 1;
    const pow = Math.pow(10, Math.floor(Math.log10(raw)));
    const n = raw / pow;
    let f;
    if (n < 1.5) f = 1;
    else if (n < 3) f = 2;
    else if (n < 7) f = 5;
    else f = 10;
    return f * pow;
  }

  function tickLabel(v) {
    if (Math.abs(v) >= 100) return v.toFixed(0);
    if (Math.abs(v) >= 10) return v.toFixed(1);
    return String(parseFloat(v.toFixed(3)));
  }

  // ---------------- 流速剖面 ----------------
  function drawProfile(r) {
    const { ctx, w, h } = prepareCanvas(chartCanvas);
    ctx.clearRect(0, 0, w, h);

    const M = { l: 64, r: 20, t: 28, b: 48 };
    const pw = w - M.l - M.r;
    const ph = h - M.t - M.b;
    const xMin = -1.08, xMax = 1.08;

    let vMax = 0;
    ["left", "right"].forEach((side) =>
      r.profile[side].forEach((p) => { if (p.v > vMax) vMax = p.v; })
    );
    vMax = vMax > 0 ? vMax * 1.22 : 1;
    const yStep = niceStep(vMax / 5);
    const yTop = Math.ceil(vMax / yStep) * yStep;

    const X = (x) => M.l + ((x - xMin) / (xMax - xMin)) * pw;
    const Y = (v) => M.t + ph - (v / yTop) * ph;

    // 网格 + y 刻度
    ctx.font = "12px system-ui, sans-serif";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let v = 0; v <= yTop + 1e-12; v += yStep) {
      const y = Y(v);
      ctx.strokeStyle = v === 0 ? "#94a3b8" : "#eef2f7";
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(M.l, y); ctx.lineTo(w - M.r, y); ctx.stroke();
      ctx.fillStyle = "#64748b";
      ctx.fillText(tickLabel(v), M.l - 8, y);
    }

    // x 网格（每 0.25 细线，0.5 标刻度）
    for (let x = -1; x <= 1.0001; x += 0.25) {
      const xx = X(x);
      ctx.strokeStyle = Math.abs(x - Math.round(x * 2) / 2) < 1e-9 ? "#e2e8f0" : "#f1f5f9";
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(xx, M.t); ctx.lineTo(xx, M.t + ph); ctx.stroke();
    }
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    for (let x = -1; x <= 1.0001; x += 0.5) {
      ctx.fillStyle = "#64748b";
      ctx.fillText(x.toFixed(0), X(x), M.t + ph + 8);
    }

    // 坐标轴
    ctx.strokeStyle = "#334155";
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(M.l, M.t); ctx.lineTo(M.l, M.t + ph);
    ctx.lineTo(w - M.r, M.t + ph);
    ctx.stroke();

    // 轴标题
    ctx.fillStyle = "#334155";
    ctx.font = "13px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("水平坐标 x（无量纲，外壁半径 = 1）", M.l + pw / 2, h - 16);
    ctx.save();
    ctx.translate(16, M.t + ph / 2);
    ctx.rotate(-Math.PI / 2);
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText("轴向流速 w（按目标流量缩放）", 0, 0);
    ctx.restore();

    // 两支剖面（淡填充 + 折线）
    const sides = [
      { key: "left", color: "#1d4ed8" },
      { key: "right", color: "#ea580c" },
    ];
    sides.forEach(({ key, color }) => {
      const pts = r.profile[key];
      if (!pts || !pts.length) return;
      // 填充
      ctx.beginPath();
      ctx.moveTo(X(pts[0].x), Y(0));
      pts.forEach((p) => ctx.lineTo(X(p.x), Y(p.v)));
      ctx.lineTo(X(pts[pts.length - 1].x), Y(0));
      ctx.closePath();
      ctx.fillStyle = color + "14";
      ctx.fill();
      // 折线
      ctx.beginPath();
      pts.forEach((p, i) => {
        const px = X(p.x), py = Y(p.v);
        if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      });
      ctx.strokeStyle = color;
      ctx.lineWidth = 2.6;
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.stroke();
    });

    // 峰速标记 + 标注
    const narrow = r.geometry.narrow_side;
    const peakSpecs = [
      { pk: r.peaks.left, sideKey: "left", color: "#1d4ed8", tag: narrow === "left" ? "窄侧" : narrow === "none" ? "峰速" : "宽侧" },
      { pk: r.peaks.right, sideKey: "right", color: "#ea580c", tag: narrow === "right" ? "窄侧" : narrow === "none" ? "峰速" : "宽侧" },
    ];
    ctx.font = "bold 12.5px system-ui, sans-serif";
    peakSpecs.forEach(({ pk, tag }) => {
      if (!pk || !isFinite(pk.v)) return;
      const px = X(pk.x), py = Y(pk.v);
      ctx.beginPath();
      ctx.arc(px, py, 5.5, 0, Math.PI * 2);
      ctx.fillStyle = "#facc15";
      ctx.fill();
      ctx.lineWidth = 1.6;
      ctx.strokeStyle = "#92400e";
      ctx.stroke();

      const label = `${tag}峰速 ${f5(pk.v)}`;
      const ly = Math.max(M.t + 12, py - 14);
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      ctx.lineWidth = 4;
      ctx.strokeStyle = "rgba(255,255,255,.92)";
      ctx.strokeText(label, px, ly);
      ctx.fillStyle = tag === "窄侧" ? "#b91c1c" : tag === "宽侧" ? "#15803d" : "#334155";
      ctx.fillText(label, px, ly);
    });
  }

  // ---------------- 截面几何示意 ----------------
  function drawGeometry(e) {
    const { ctx, w, h } = prepareCanvas(geomCanvas);
    ctx.clearRect(0, 0, w, h);
    const cx = w / 2;
    const cy = h / 2 + 4;
    const s = Math.min(w, h) / 2 / 1.22;  // 外圆半径像素

    const Xp = (x) => cx + x * s;
    const Yp = (y) => cy - y * s;

    // 环空填充 + 内管实体
    ctx.beginPath();
    ctx.arc(cx, cy, s, 0, Math.PI * 2);
    ctx.fillStyle = "#e0f2fe";
    ctx.fill();

    const icx = cx + e * s;
    ctx.beginPath();
    ctx.arc(icx, cy, 0.4 * s, 0, Math.PI * 2);
    ctx.fillStyle = "#e2e8f0";
    ctx.fill();

    // 水平中心线
    ctx.setLineDash([5, 5]);
    ctx.strokeStyle = "#94a3b8";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(Xp(-1), cy);
    ctx.lineTo(Xp(1), cy);
    ctx.stroke();
    ctx.setLineDash([]);

    // 间隙段着色（窄红宽绿，同心青）
    const gapR0 = e + 0.4, gapR1 = 1.0;
    const gapL0 = -1.0, gapL1 = e - 0.4;
    const narrow = Math.abs(e) < 1e-9 ? "none" : e > 0 ? "right" : "left";
    const seg = (x0, x1, color) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = 6;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(Xp(x0), cy);
      ctx.lineTo(Xp(x1), cy);
      ctx.stroke();
    };
    if (narrow === "right") {
      seg(gapL0, gapL1, "rgba(22,163,74,.55)");   // 宽侧（左）绿
      seg(gapR0, gapR1, "rgba(220,38,38,.75)");  // 窄侧（右）红
    } else if (narrow === "left") {
      seg(gapL0, gapL1, "rgba(220,38,38,.75)");
      seg(gapR0, gapR1, "rgba(22,163,74,.55)");
    } else {
      seg(gapL0, gapL1, "rgba(15,118,110,.55)");
      seg(gapR0, gapR1, "rgba(15,118,110,.55)");
    }

    // 圆边界
    ctx.beginPath();
    ctx.arc(cx, cy, s, 0, Math.PI * 2);
    ctx.strokeStyle = "#0369a1";
    ctx.lineWidth = 2.6;
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(icx, cy, 0.4 * s, 0, Math.PI * 2);
    ctx.strokeStyle = "#334155";
    ctx.lineWidth = 2.4;
    ctx.stroke();

    // 偏移尺寸箭头（外中心 -> 内中心）
    if (Math.abs(e) > 1e-9) {
      const ay = cy - 0.16 * s;
      ctx.strokeStyle = "#7c3aed";
      ctx.fillStyle = "#7c3aed";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(cx, ay);
      ctx.lineTo(icx, ay);
      ctx.stroke();
      arrowHead(ctx, cx, ay, -1, 6);
      arrowHead(ctx, icx, ay, 1, 6);
      // 引导细线
      ctx.strokeStyle = "rgba(124,58,237,.4)";
      ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(cx, ay); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(icx, cy); ctx.lineTo(icx, ay); ctx.stroke();

      const label = "e = " + e.toFixed(3);
      ctx.font = "bold 12.5px system-ui, sans-serif";
      const tw = ctx.measureText(label).width + 14;
      const mx = (cx + icx) / 2;
      roundRect(ctx, mx - tw / 2, ay - 26, tw, 20, 6);
      ctx.fillStyle = "#ffffff";
      ctx.fill();
      ctx.strokeStyle = "#7c3aed";
      ctx.lineWidth = 1.2;
      ctx.stroke();
      ctx.fillStyle = "#6d28d9";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(label, mx, ay - 16);
    } else {
      ctx.font = "bold 12.5px system-ui, sans-serif";
      ctx.fillStyle = "#0c4a6e";
      ctx.textAlign = "center";
      ctx.textBaseline = "bottom";
      ctx.fillText("e = 0（同心）", cx, cy - s - 6);
    }

    // 中心圆点
    ctx.beginPath(); ctx.arc(cx, cy, 3.6, 0, Math.PI * 2);
    ctx.fillStyle = "#0c4a6e"; ctx.fill();
    ctx.beginPath(); ctx.arc(icx, cy, 3.2, 0, Math.PI * 2);
    ctx.fillStyle = "#334155"; ctx.fill();

    // 半径标注
    ctx.font = "11.5px system-ui, sans-serif";
    ctx.fillStyle = "#0369a1";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText("R=1", Xp(0.55), Yp(0.83));
    ctx.fillStyle = "#334155";
    ctx.textAlign = "center";
    ctx.fillText("r=0.4", icx + 0.2 * s, cy - 0.28 * s);
  }

  function arrowHead(ctx, x, y, dir, size) {
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(x + dir * size, y - size * 0.55);
    ctx.lineTo(x + dir * size, y + size * 0.55);
    ctx.closePath();
    ctx.fill();
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  // 窗口尺寸变化时重绘
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (lastResult) {
        drawProfile(lastResult);
        drawGeometry(lastResult.inputs.offset);
      }
    }, 120);
  });

  // 首次自动试算：同心 Q=1，默认 128 格
  solve();
})();
