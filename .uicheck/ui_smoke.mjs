// UI 集成冒烟（本地验证用，不属于项目运行依赖）：
// jsdom 直接加载 Flask 页面并执行真实 /static/app.js；beforeParse 中注入
// mock Canvas2D、布局矩形与 fetch 桥接；随后驱动 自动试算→样例→越界→恢复→256。
import { JSDOM, VirtualConsole } from "jsdom";

const BASE = "http://127.0.0.1:5000";
const ctxCalls = [];
const errors = [];

function makeMockCtx(ownerId) {
  return new Proxy(
    {},
    {
      get(_t, prop) {
        if (prop === "measureText")
          return () => ({ width: 120, actualBoundingBoxAscent: 8 });
        if (prop === "canvas") return { id: ownerId };
        return (...args) => ctxCalls.push({ ownerId, method: String(prop), n: args.length });
      },
      set() {
        return true;
      },
    }
  );
}

const vc = new VirtualConsole();
vc.on("jsdomError", (e) => errors.push("jsdomError: " + (e.message || e)));

const dom = await JSDOM.fromURL(BASE + "/", {
  runScripts: "dangerously",
  resources: "usable",
  pretendToBeVisual: true,
  virtualConsole: vc,
  beforeParse(window) {
    window.devicePixelRatio = 1;
    window.addEventListener("error", (e) => errors.push("window error: " + e.message));
    window.HTMLCanvasElement.prototype.getContext = function () {
      return makeMockCtx(this.id || "canvas");
    };
    window.Element.prototype.getBoundingClientRect = function () {
      if (this.id === "profile-chart")
        return { width: 960, height: 380, top: 0, left: 0, right: 960, bottom: 380 };
      if (this.id === "geom-canvas")
        return { width: 340, height: 300, top: 0, left: 0, right: 340, bottom: 300 };
      return { width: 800, height: 400, top: 0, left: 0, right: 800, bottom: 400 };
    };
    window.fetch = (url, opts) =>
      globalThis.fetch(new URL(url, BASE).toString(), opts);
  },
});

const { window } = dom;
const doc = window.document;
let failures = 0;
function assert(cond, msg) {
  console.log(`  [${cond ? "PASS" : "FAIL"}] ${msg}`);
  if (!cond) failures++;
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFor(fn, label, timeout = 45000) {
  const t0 = Date.now();
  let last;
  while (Date.now() - t0 < timeout) {
    try {
      last = fn();
      if (last) return last;
    } catch (e) {
      /* 暂态 */
    }
    await sleep(150);
  }
  throw new Error("timeout waiting: " + label + (last ? ` (last=${last})` : ""));
}
const $ = (id) => doc.getElementById(id);

try {
  await waitFor(() => typeof window.__appLoaded !== "undefined" || $("kpi-g"), "dom");
  console.log("page loaded, app.js executed by jsdom");

  // 1) 首次自动试算：同心 Q=1 N=128 → G ≈ 12.462
  await waitFor(() => $("kpi-g").textContent === "12.462", "auto concentric result");
  assert($("kpi-g").textContent === "12.462", `自动试算同心 G=${$("kpi-g").textContent}（期望 12.462）`);
  assert($("kpi-q").textContent === "1", `积分流量 KPI=${$("kpi-q").textContent}`);
  assert($("kpi-grid").textContent.includes("128"), `网格 KPI=${$("kpi-grid").textContent}`);
  assert($("error-banner").hidden === true, "成功后错误条隐藏");
  assert(ctxCalls.some((c) => c.ownerId === "profile-chart" && c.method === "arc"), "剖面 Canvas 绘制峰速圆点");
  assert(ctxCalls.some((c) => c.ownerId === "geom-canvas" && c.method === "arc"), "几何示意 Canvas 已绘制");
  const profileCalls = ctxCalls.filter((c) => c.ownerId === "profile-chart").length;
  assert(profileCalls > 100, `剖面绘图调用 ${profileCalls} 次（网格/折线/标注）`);

  // 2) 右极限样例
  doc.querySelector('[data-id="right-limit"]').click();
  await waitFor(() => $("kpi-g").textContent === "11.037", "right-limit result");
  assert($("kpi-g").textContent === "11.037", `右极限 G=${$("kpi-g").textContent}（期望 11.037）`);
  assert($("geom-narrow").textContent === "右侧", `窄侧=${$("geom-narrow").textContent}`);
  assert($("kpi-side").textContent.includes("右间隙 0.15"), `侧别说明=${$("kpi-side").textContent}`);
  // 默认网格为 128：峰速与 256 略有网格差异，按物理区间与格式化结果校验
  assert(Math.abs(Number($("kpi-pn").textContent) - 0.03248) < 2e-4, `窄侧峰速=${$("kpi-pn").textContent}（≈0.0325）`);
  assert(Number($("kpi-pw").textContent) > 1.3 && Number($("kpi-pw").textContent) < 1.4, `宽侧峰速=${$("kpi-pw").textContent}（≈1.338）`);

  // 3) 左极限样例
  doc.querySelector('[data-id="left-limit"]').click();
  await waitFor(() => $("geom-narrow").textContent === "左侧", "left-limit result");
  assert($("kpi-g").textContent === "11.037", `左极限 G=${$("kpi-g").textContent}（反号一致）`);
  assert($("kpi-side").textContent.includes("左间隙 0.15"), `侧别说明=${$("kpi-side").textContent}`);
  assert(Math.abs(Number($("kpi-pn").textContent) - 0.03248) < 2e-4, `左窄侧峰速=${$("kpi-pn").textContent}`);
  assert(Number($("kpi-pw").textContent) > 1.3 && Number($("kpi-pw").textContent) < 1.4, `右宽侧峰速=${$("kpi-pw").textContent}`);

  // 4) 越界只报错，不更新结果
  $("offset-number").value = "0.9";
  $("compute-btn").click();
  await sleep(500);
  assert($("error-banner").hidden === false, "越界后错误条显示");
  assert($("error-banner").textContent.includes("越界"), `错误文案=${$("error-banner").textContent.slice(0, 80)}`);
  assert($("kpi-g").textContent === "11.037", "越界时保留上一次合法结果");

  // 5) 改回合法值可重算
  $("offset-number").value = "0";
  $("compute-btn").click();
  await waitFor(() => $("kpi-g").textContent === "12.462" && $("error-banner").hidden, "recovery");
  assert($("error-banner").hidden === true, "改回合法值后错误清除并重新试算");

  // 6) 切换 256 格
  doc.querySelector('.seg-btn[data-grid="256"]').click();
  await waitFor(() => $("kpi-grid").textContent.includes("256"), "grid 256");
  assert($("kpi-grid").textContent === "256 × 256 格", `网格 KPI=${$("kpi-grid").textContent}`);
  assert($("kpi-g").textContent === "12.462", `256 同心 G=${$("kpi-g").textContent}`);

  await sleep(300);
  const realErrors = errors.filter((m) => !/Not implemented|Could not parse|CSS/.test(m));
  assert(realErrors.length === 0, `jsdom/window 无未捕获错误${realErrors.length ? "：" + realErrors.join(" | ") : ""}`);
  if (errors.length) console.log("  (jsdom 诊断，已过滤):", errors.slice(0, 5).join(" || "));
} catch (e) {
  console.error("HARNESS ERROR:", e);
  failures++;
}

console.log(failures === 0 ? "UI_SMOKE_OK" : `UI_SMOKE_FAILED (${failures})`);
process.exit(failures === 0 ? 0 : 1);
