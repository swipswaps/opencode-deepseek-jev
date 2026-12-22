// test-dashboard-ui.mjs — headless execution test for the dashboard's
// inline browser scripts. Fetches a served page, runs its <script> in a
// minimal DOM shim against the live server, and asserts behaviour. This
// catches runtime client bugs and template-literal escape errors that a
// syntax-only check and a substring grep both miss. No browser required.
//
// Usage:
//   node scripts/test-dashboard-ui.mjs <base-url>            # home page: panes populate
//   node scripts/test-dashboard-ui.mjs <base-url> explore    # explore page: script executes (d3 stubbed)

import vm from "node:vm";

const BASE = process.argv[2] || "http://127.0.0.1:5099";
const MODE = process.argv[3] || "home";
const PATH = MODE === "explore" ? "/explore" : MODE === "graph" ? "/graph" : MODE === "usability" ? "/usability" : MODE === "settings" ? "/settings" : "/";

class El {
  constructor(tag) {
    this.tag = tag; this.children = []; this._html = ""; this._text = "";
    this.style = {}; this.dataset = {}; this.attrs = {}; this.listeners = {};
    this._classes = new Set();
    this.classList = {
      add: (c) => this._classes.add(c),
      remove: (c) => this._classes.delete(c),
      contains: (c) => this._classes.has(c),
      toggle: (c) => (this._classes.has(c) ? (this._classes.delete(c), false) : (this._classes.add(c), true)),
    };
  }
  set innerHTML(v) { this._html = String(v); this.children = []; }
  get innerHTML() { return this._html; }
  set textContent(v) { this._text = String(v); }
  get textContent() { return this._text; }
  appendChild(c) { this.children.push(c); return c; }
  removeChild(c) { this.children = this.children.filter((x) => x !== c); }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  setAttribute(k, v) { this.attrs[k] = v; }
  getAttribute(k) { return this.attrs[k]; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 640, height: 400, right: 640, bottom: 400 }; }
  getContext() { return makeStub(); }
  setPointerCapture() {}
  releasePointerCapture() {}
  querySelector() { return null; }
  querySelectorAll() { return []; }
  closest() { return null; }
  select() {}
}

const reg = {};
// Strict ids: an id that is not present in the served HTML is null, exactly as
// a browser behaves. This is what catches `getElementById('tabs')` on a div
// that only had class="tabs" — the stub-permissive shim used to hide it.
let validIds = null;
const getEl = (id) => {
  if (validIds && !validIds.has(id)) return null;
  return (reg[id] = reg[id] || new El("div"));
};
const timers = [];
const noop = () => {};

const document = {
  getElementById: getEl,
  createElement: (t) => new El(t),
  body: new El("body"),
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener: () => {},
  execCommand: () => true,
};

function fail(msg) { console.log("FAIL: " + msg); process.exit(1); }

function makeStub() {
  const handler = {
    get(t, p) {
      if (p === "then") return undefined;
      if (p === Symbol.toPrimitive) return () => "";
      if (p === "toString") return () => "";
      if (p === "valueOf") return () => 0;
      return stub;
    },
    apply() { return stub; },
    construct() { return stub; },
  };
  const stub = new Proxy(function () {}, handler);
  return stub;
}

process.on("unhandledRejection", (e) => fail("unhandled rejection: " + (e && e.message ? e.message : e)));

async function main() {
  let html;
  try {
    html = await (await fetch(BASE + PATH)).text();
  } catch (e) {
    fail("cannot reach " + BASE + PATH + " (" + e.message + ")");
  }
  const manifests = await fetch(BASE + "/manifest.webmanifest");
  if (!manifests.ok) fail("manifest: HTTP " + manifests.status);
  const manifest = await manifests.json();
  if (!Array.isArray(manifest.icons) || manifest.icons.length < 2) fail("manifest: missing icons");
  const appManifest = await fetch(BASE + "/app-manifest.webmanifest");
  if (!appManifest.ok) fail("app manifest: HTTP " + appManifest.status);
  const appManifestJson = await appManifest.json();
  if (appManifestJson.start_url !== "/app/") fail("app manifest: start_url is not /app/");
  const appPage = await fetch(BASE + "/app/");
  if (!appPage.ok || !(await appPage.text()).includes('id="root"')) fail("app: /app/ shell missing");
  const sw = await (await fetch(BASE + "/sw.js")).text();
  if (sw.indexOf('addEventListener("fetch"') < 0) fail("sw.js: no fetch handler");
  for (const icon of manifest.icons.map((i) => i.src)) {
    const r = await fetch(new URL(icon, BASE));
    if (!r.ok || !String(r.headers.get("content-type") || "").startsWith("image/png")) fail("icon " + icon + ": bad response");
  }
  const scripts = [...html.matchAll(/<script([^>]*)>([\s\S]*?)<\/script>/g)]
    .filter((m) => !/\bsrc\s*=/.test(m[1]))
    .map((m) => m[2]);
  if (!scripts.length) fail("no inline <script> in " + PATH);
  const code = scripts.join("\n;\n");
  validIds = new Set([...html.matchAll(/id="([^"]+)"/g)].map((x) => x[1]));

  const sandbox = {
    document,
    fetch: (u, o) => fetch(new URL(u, BASE), o),
    console, navigator: {},
    setTimeout, clearTimeout,
    setInterval: (fn) => { timers.push(fn); return timers.length; },
    requestAnimationFrame: (fn) => { timers.push(fn); return timers.length; },
    clearInterval: noop,
    Date, JSON, Math, Number, String, Boolean, Object, Array, Promise, RegExp,
    encodeURIComponent, decodeURIComponent, URLSearchParams,
    location: { search: "", hash: "", href: BASE + PATH },
    window: { addEventListener: () => {} },
  };
  if (MODE === "explore") sandbox.d3 = makeStub();
  if (MODE === "explore") sandbox.Plot = makeStub();
  if (MODE === "graph") {
    sandbox.requestAnimationFrame = () => 0; // draw loop is browser-only; never reschedule in the shim
    sandbox.confirm = () => false;
    sandbox.URL = URL;
    sandbox.Blob = Blob;
  }

  try {
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox, { filename: "inline.js" });
  } catch (e) {
    fail(PATH + " inline script threw at load: " + e.message);
  }

  await new Promise((r) => setTimeout(r, 400));
  for (const fn of timers) {
    try { fn(); } catch (e) { fail(PATH + " interval refresher threw: " + e.message); }
  }

  if (MODE === "explore") {
    await new Promise((r) => setTimeout(r, 500));
    const tabs = getEl("tabs");
    if (!tabs || !tabs.listeners.click || !tabs.listeners.click.length) {
      fail("explore: #tabs click handler not wired (id present?)");
    }
    console.log("PASS explore: inline script executes and #tabs is wired (d3 stubbed)");
    process.exit(0);
  }

  if (MODE === "graph") {
    await new Promise((r) => setTimeout(r, 700));
    const cv = getEl("cv");
    if (!cv || !cv.listeners.pointerdown || !cv.listeners.pointerdown.length) {
      fail("graph: canvas pointer handlers not wired");
    }
    const side = getEl("side-body");
    if (!side || !side._html) fail("graph: side panel did not render");
    const status = getEl("status");
    if (!status || !/nodes/.test(status._text || "")) fail("graph: load status not set: " + (status && status._text));
    console.log("PASS graph: inline script executes, canvas wired, graph loaded");
    process.exit(0);
  }

  if (MODE === "usability") {
    const st = getEl("u-status");
    const t0 = Date.now();
    while (Date.now() - t0 < 5000 && (!st._text || /^loading/.test(st._text))) {
      await new Promise((r) => setTimeout(r, 250));
    }
    if (!/task/.test(st._text || "")) fail("usability: task status not set: " + (st && st._text));
    if (typeof getEl("u-start").onclick !== "function") fail("usability: start handler not wired");
    const auto = getEl("auto-body");
    if (!auto || !auto._html) fail("usability: automated evidence did not render");
    console.log("PASS usability: script executes, tasks load, guided start is wired");
    process.exit(0);
  }

  if (MODE === "settings") {
    const prov = getEl("prov");
    const t0 = Date.now();
    while ((!(prov && prov._html)) && Date.now() - t0 < 5000) {
      await new Promise((r) => setTimeout(r, 250));
    }
    const h = (prov && prov._html) || "";
    if (!h) fail("settings: provider table did not render");
    if (h.indexOf("<table") < 0) fail("settings: no table in #prov");
    let settings = null;
    try {
      settings = await (await fetch(BASE + "/api/settings")).json();
    } catch (e) {
      fail("settings: /api/settings unreadable: " + e.message);
    }
    const ids = ((settings && settings.providers) || []).map((p) => p.id);
    if (!ids.length) fail("settings: /api/settings returned no providers");
    for (const id of ids) if (h.indexOf(id) < 0) fail("settings: provider " + id + " missing from table");
    if (!getEl("confirm") || !getEl("status")) fail("settings: confirmation controls missing");
    console.log("PASS settings: inline script executes and provider table renders");
    process.exit(0);
  }

  const panes = ["session", "stats", "sessions", "timeline", "config"];
  // Per-pane wait. #activity aggregates recent parts and can exceed 20s on a
  // loaded host; a slow-but-correct pane is not a broken page. Callers that
  // gate a deploy (deploy.sh) raise UI_PANE_MS so load does not false-fail.
  const paneMs = Number(process.env.UI_PANE_MS || 20000);
  let ok = true;
  for (const id of panes) {
    const el = getEl(id);
    const t0 = Date.now();
    while ((el._html || el._text || "").length === 0 && Date.now() - t0 < paneMs) {
      await new Promise((r) => setTimeout(r, 250));
    }
    const n = (el._html || el._text || "").length;
    console.log((n > 0 ? "PASS " : "FAIL ") + "pane #" + id + " populated (" + n + " bytes, " + (Date.now() - t0) + "ms)");
    if (n <= 0) ok = false;
  }
  // F3: a failed/timed-out search must render a VISIBLE degraded state. The old
  // code used a null-returning helper, so a saturated server looked like
  // "no matches". Stub fetch to fail both legs and drive the real doSearch().
  const qel = getEl("q");
  const sres = getEl("searchres");
  if (!qel || !sres) fail("F3: #q/#searchres missing from served page");
  qel.value = "session";
  sres.innerHTML = "";
  const liveFetch = sandbox.fetch;
  sandbox.fetch = () => Promise.reject(Object.assign(new Error("timed out"), { name: "TimeoutError" }));
  try {
    await sandbox.doSearch();
    await new Promise((r) => setTimeout(r, 100));
  } catch (e) {
    sandbox.fetch = liveFetch;
    fail("F3: doSearch threw on a timeout: " + e.message);
  }
  sandbox.fetch = liveFetch;
  if (String(sres.innerHTML).indexOf("search degraded") < 0) {
    fail("F3: search failure rendered no degraded state: " + sres.innerHTML);
  }
  console.log("PASS search: timeout renders a visible degraded state");
  console.log("PASS pwa: manifests, /app/ shell, service worker, and PNG icons served");

  if (!getEl("activity-card") || !getEl("activity")) fail("combined activity card missing (#activity-card/#activity)");
  const tl = getEl("timeline");
  const tlHtml = (tl && tl._html) || "";
  if (tlHtml.indexOf("tl-text") < 0 || tlHtml.indexOf("data-copy=") < 0 || tlHtml.indexOf("tl-now") < 0) {
    fail("timeline: expected time-aligned rows with detail/copy/now, got " + tlHtml.slice(0, 200));
  }
  console.log("PASS timeline: rows expose full command/text, duration bar, now line, copy");

  process.exit(ok ? 0 : 1);
}

main();
