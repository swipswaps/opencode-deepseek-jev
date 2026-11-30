#!/usr/bin/env node
// ux-audit.mjs — reproducible Playwright audit for :5099/app.
//
// Runs in the pinned official Playwright image (docker/playwright.yml) or
// against a host Chrome over CDP. It does not install browser libraries; that
// is the image's job. Terraform/Ansible are not the right layer for this.
//
//   node scripts/ux-audit.mjs --url https://10.100.0.24:5099/app/
//   CDP_URL=http://127.0.0.1:9222 node scripts/ux-audit.mjs
//   node scripts/ux-audit.mjs --help
//
// Reads OPENCODE_SERVER_PASSWORD for the dashboard Basic auth. Writes
// <out>/<view>-<viewport>.png and <out>/audit.json; never prints the password.

import { mkdirSync, writeFileSync } from "node:fs";

async function loadChromium() {
  try {
    return (await import("playwright")).chromium;
  } catch {
    return (await import("playwright-core")).chromium;
  }
}

function args(argv) {
  const opts = {
    url: "https://10.100.0.24:5099/app/",
    out: "data/observability/ux-audit",
    cdp: process.env.CDP_URL || "",
  };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === "--url") opts.url = argv[++i] || opts.url;
    else if (a === "--out") opts.out = argv[++i] || opts.out;
    else if (a === "--cdp") opts.cdp = argv[++i] || opts.cdp;
    else if (a === "--help" || a === "-h") opts.help = true;
  }
  return opts;
}

function metrics() {
  const main = document.querySelector("main");
  const vw = window.innerWidth;
  return {
    overflow: main ? main.scrollWidth > main.clientWidth + 1 : null,
    headings: [...document.querySelectorAll("main h1,main h2,main h3,main h4,main h5,main h6")]
      .map((e) => [e.tagName, e.textContent.trim()]),
    cards: [...document.querySelectorAll("main .MuiCard-root")].map((el) => {
      const r = el.getBoundingClientRect();
      return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
    }),
    wide: [...document.querySelectorAll("main *")].map((el) => {
      const r = el.getBoundingClientRect();
      return { tag: el.tagName, text: (el.textContent || "").trim().slice(0, 24), left: Math.round(r.left), right: Math.round(r.right) };
    }).filter((x) => x.right > vw + 1 || x.left < -1).slice(0, 8),
    smallTargets: [...document.querySelectorAll("main button, main a, main [role=button]")].map((el) => {
      const r = el.getBoundingClientRect();
      return { text: el.textContent.trim().slice(0, 24), w: Math.round(r.width), h: Math.round(r.height) };
    }).filter((x) => x.w > 0 && x.h > 0 && (x.w < 44 || x.h < 44)),
    lineage: {
      graph: Boolean(document.querySelector("svg.lineage-graph")),
      nodes: document.querySelectorAll("g.lineage-node").length,
      links: document.querySelectorAll("svg.lineage-graph line").length,
      table: Boolean(document.querySelector("main table")),
    },
    d3: typeof window.d3,
  };
}

async function run() {
  const opts = args(process.argv.slice(2));
  if (opts.help) {
    console.log("usage: ux-audit.mjs [--url URL] [--out DIR] [--cdp URL]");
    console.log("env: OPENCODE_SERVER_PASSWORD (Basic auth), CDP_URL (connectOverCDP)");
    return 0;
  }
  const password = process.env.OPENCODE_SERVER_PASSWORD || "";
  if (!password) {
    console.error("OPENCODE_SERVER_PASSWORD is not set");
    return 2;
  }
  const chromium = await loadChromium();
  const browser = opts.cdp
    ? await chromium.connectOverCDP(opts.cdp)
    : await chromium.launch({ args: ["--no-sandbox"] });
  const base = opts.url.split("#")[0].replace(/\/?$/, "/");
  const out = opts.out.replace(/\/+$/, "");
  mkdirSync(out, { recursive: true });
  const report = { url: base, cdp: Boolean(opts.cdp), generated: new Date().toISOString(), views: {} };
  for (const [hash, label] of [["overview", "overview"], ["lineage", "lineage"]]) {
    for (const [name, viewport] of [["desktop", { width: 1440, height: 900 }], ["mobile", { width: 390, height: 844 }]]) {
      const ctx = await browser.newContext({
        httpCredentials: { username: "opencode", password },
        ignoreHTTPSErrors: true,
        viewport,
        colorScheme: "dark",
      });
      const page = await ctx.newPage();
      const errors = [];
      page.on("console", (m) => {
        if (m.type() === "error" && !/SSL certificate error/i.test(m.text())) errors.push("console: " + m.text());
      });
      page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
      await page.goto(base + "#" + hash, { waitUntil: "domcontentloaded", timeout: 30000 });
      await page.waitForSelector("main", { timeout: 20000 });
      await page.waitForTimeout(2500);
      const m = await page.evaluate(metrics);
      const file = `${out}/${label}-${name}.png`;
      await page.screenshot({ path: file, fullPage: true });
      report.views[`${label}-${name}`] = { viewport, file, errors, metrics: m };
      await ctx.close();
    }
  }
  await browser.close();
  writeFileSync(`${out}/audit.json`, JSON.stringify(report, null, 2) + "\n");
  const failures = Object.entries(report.views).filter(([, v]) => v.metrics.overflow || v.errors.length);
  console.log(`ux-audit: ${Object.keys(report.views).length} views -> ${out}`);
  for (const [name, v] of Object.entries(report.views)) {
    console.log(`# ${name}: overflow=${v.metrics.overflow} nodes=${v.metrics.lineage.nodes} table=${v.metrics.lineage.table} errors=${v.errors.length}`);
  }
  console.log(`# ${failures.length ? "REVIEW" : "PASS"}: ${failures.length} view(s) need review`);
  return failures.length ? 1 : 0;
}

run().then((code) => process.exit(code)).catch((err) => {
  console.error("ux-audit failed: " + (err && err.message ? err.message : err));
  process.exit(1);
});
