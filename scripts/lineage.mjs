// lineage.mjs — build the failure/win graph the :5099/app Lineage view renders.
//
// Sources (all read-only): data/observability/guard.log, observability.db
// ledger, learned-paths.json (mined from the chat DB), learned-rules.json.
// The graph is derived, idempotent, redacted, and capped so the API stays fast.
//
//   node scripts/lineage.mjs --write     # data/observability/lineage.json
//   node scripts/lineage.mjs --stdout    # JSON on stdout
//   node scripts/lineage.mjs             # summary (# comments)
//   node scripts/lineage.mjs --self-test
//
// No writes to the chat DB. No secrets: command/detail are redacted.

import { existsSync, readFileSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../", import.meta.url));
const OBS = ROOT + "data/observability/";
const NODE_CAP = 500;
const EDGE_CAP = 1500;
// A stale advisory/test is archived after one week. This is a POLICY, not a
// proof of resolution: the raw event stays in the graph and the DB, and the
// operator can change the window. Seven days is the current REVIEW_WINDOW.
const RECENT_MS = 7 * 86400000;
// Container/agent probe paths and commands are evidence of our own tests, not
// product failures. Classifying them as archived keeps the backlog honest.
const TEST_PATH_RE = /^\/(?:tmp|workspace\/scripts|audit|scripts|usr|etc|mnt|home\/node)\//;
const AGENT_TEST_CMD_RE = /(?:\/tmp\/|live-ui|live-real|check-actionable|check-command-paths|ux-audit|learn-paths|learn-rules|response-gate|quarantine-untracked|tailnet-acl-check|stack-diagnostics|sqlite3\s+.*(?:PRAGMA|SELECT|\.tables))/;
const HOST_HOME_RE = /^\/home\/owner\//;

const GUARD_FAIL = new Set(["block", "advisory", "learned", "prose-actionable", "injection", "prose-warn"]);
const GUARD_WIN = new Set(["fix", "fix-advisory", "prose"]);

const sha = (s) => createHash("sha1").update(String(s)).digest("hex").slice(0, 16);

export function redact(value) {
  let text = String(value == null ? "" : value);
  text = text.replace(/\b([A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)[A-Za-z0-9_]*)=([^\s]+)/gi, "$1=***");
  text = text.replace(/Bearer\s+[A-Za-z0-9._-]+/gi, "Bearer ***");
  text = text.replace(/\bsk-[A-Za-z0-9_-]{8,}/g, "sk-***");
  return text.length > 240 ? text.slice(0, 240) + "..." : text;
}

function readJson(path, fallback) {
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    return fallback;
  }
}

function tsMs(value) {
  const n = Number(value);
  if (Number.isFinite(n) && n > 0) return n < 1e12 ? n * 1000 : n;
  const d = Date.parse(value);
  return Number.isFinite(d) ? d : 0;
}

export function guardNodes(rows) {
  const nodes = [];
  for (const row of rows) {
    const v = String(row.verdict || "");
    const kind = GUARD_FAIL.has(v) ? "failure" : GUARD_WIN.has(v) ? "win" : "";
    if (!kind) continue;
    const patterns = Array.isArray(row.patterns) ? row.patterns : [];
    const sig = patterns[0] || row.message || v;
    const command = redact(row.command || "");
    const at = tsMs(row.ts);
    nodes.push({
      id: "guard:" + sha([row.ts, v, sig, command].join("|")),
      kind,
      source: "guard",
      verdict: v,
      ts: row.ts || "",
      tsMs: at,
      sig,
      status: kind === "failure" ? "open" : "fixed",
      severity: v === "block" || v === "injection" ? "high" : v === "advisory" ? "medium" : "low",
      summary: redact(row.message || v),
      command,
      file: row.file || "",
      line: row.line || null,
      session: null,
      part: null,
    });
  }
  return nodes;
}

export function ledgerNodes(rows) {
  const nodes = [];
  for (const row of rows) {
    const verdict = String(row.verdict || "").toUpperCase();
    if (verdict !== "FAIL" && verdict !== "PASS") continue;
    const kind = verdict === "FAIL" ? "failure" : "win";
    nodes.push({
      id: "ledger:" + row.id,
      kind,
      source: "ledger",
      verdict,
      ts: row.ts || "",
      tsMs: tsMs(row.ts_epoch || row.ts),
      sig: String(row.type || "") + ":" + String(row.resource || "").replace(/ses_[A-Za-z0-9]+/g, "<session>"),
      status: kind === "failure" ? "open" : "fixed",
      severity: row.type === "GATE" ? "high" : "medium",
      summary: redact(row.detail || row.type || ""),
      command: "",
      file: "",
      line: null,
      rev: row.rev || "",
      session: null,
      part: null,
    });
  }
  return nodes;
}

export function learnedNodes(learned) {
  const nodes = [];
  const paths = learned && Array.isArray(learned.paths) ? learned.paths : [];
  for (const p of paths) {
    const samples = Array.isArray(p.samples) ? p.samples : [];
    const first = samples[0] || {};
    nodes.push({
      id: "path:" + sha(p.path),
      kind: "failure",
      source: "chat",
      verdict: "error",
      ts: first.ts ? new Date(first.ts).toISOString() : "",
      tsMs: Number(first.ts) || 0,
      sig: p.path,
      status: "open",
      severity: "high",
      summary: redact("No such file: " + p.path),
      command: "",
      file: p.path,
      line: null,
      path: p.path,
      root: p.root || "",
      count: p.count || 0,
      session: first.session || null,
      message: first.message || null,
      part: first.part || null,
      samples,
    });
  }
  const wins = learned && Array.isArray(learned.wins) ? learned.wins : [];
  for (const w of wins) {
    nodes.push({
      id: "win:" + sha((w.script || "") + "|" + (w.command || "")),
      kind: "win",
      source: "chat",
      verdict: "PASS",
      ts: w.last_ts ? new Date(w.last_ts).toISOString() : "",
      tsMs: Number(w.last_ts) || 0,
      sig: w.script || "self-test",
      status: "fixed",
      severity: "low",
      summary: redact("self-test PASS: " + (w.command || "")),
      command: redact(w.command || ""),
      file: w.script || "",
      line: null,
      session: w.session || null,
      message: w.message || null,
      part: w.part || null,
    });
  }
  return nodes;
}

export function ruleNodes(rules) {
  const nodes = [];
  const avoid = rules && Array.isArray(rules.avoid) ? rules.avoid : [];
  for (const a of avoid.slice(0, 50)) {
    if (!a || !a.shape) continue;
    nodes.push({
      id: "rule:" + sha(a.shape),
      kind: "failure",
      source: "rules",
      verdict: "avoid",
      ts: "",
      tsMs: 0,
      sig: a.shape,
      status: "open",
      severity: "medium",
      summary: redact("avoid shape " + a.shape + " (" + (a.total || 0) + " runs)"),
      command: "",
      file: "",
      line: null,
    });
  }
  return nodes;
}

export function connect(nodes) {
  const edges = [];
  const seen = new Set();
  const ids = new Set(nodes.map((n) => n.id));
  const add = (a, b, relation) => {
    if (!a || !b || a === b || !ids.has(a) || !ids.has(b)) return;
    const key = a + "|" + b + "|" + relation;
    if (seen.has(key) || edges.length >= EDGE_CAP) return;
    seen.add(key);
    edges.push({ source: a, target: b, relation });
  };
  const group = (keyFn, relation) => {
    const groups = new Map();
    for (const n of nodes) {
      const k = keyFn(n);
      if (!k) continue;
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(n);
    }
    for (const arr of groups.values()) {
      if (arr.length < 2) continue;
      const first = arr[0];
      for (const b of arr.slice(1, 9)) add(first.id, b.id, relation);
    }
  };
  group((n) => n.sig, "same-signature");
  group((n) => n.session, "same-session");
  group((n) => n.file && n.kind === "win" ? n.file : "", "same-script");
  group((n) => n.path ? (n.root || "path") : "", "same-root");

  const fails = new Map();
  for (const n of nodes) {
    if (n.kind !== "failure" || !n.sig) continue;
    if (!fails.has(n.sig)) fails.set(n.sig, []);
    fails.get(n.sig).push(n);
  }
  for (const w of nodes) {
    if (w.kind !== "win" || !w.sig) continue;
    const prior = (fails.get(w.sig) || [])
      .filter((f) => f.tsMs <= w.tsMs)
      .sort((a, b) => b.tsMs - a.tsMs)[0];
    if (prior) add(w.id, prior.id, "fixes");
  }
  return edges;
}

function resolveChatDb(arg) {
  if (arg) return arg;
  const env = process.env.OPENCODE_DB;
  if (env) return env;
  const home = process.env.HOME || "";
  const candidates = [
    ROOT + "data/opencode/opencode.db",
    home ? home + "/.local/share/opencode/opencode.db" : "",
    "/home/node/.local/share/opencode/opencode.db",
    "/home/owner/.local/share/opencode/opencode.db",
  ];
  return candidates.find((p) => p && existsSync(p)) || "";
}

export function chatNodes(chatDb) {
  const db = resolveChatDb(chatDb);
  if (!db) return [];
  let rows = [];
  try {
    const con = new DatabaseSync(db, { readOnly: true });
    rows = con.prepare(
      "select id, session_id, message_id, time_created, data from part " +
      "order by rowid desc limit 400"
    ).all();
  } catch {
    return [];
  }
  const nodes = [];
  for (const row of rows) {
    let part;
    try {
      part = JSON.parse(row.data);
    } catch {
      continue;
    }
    if (part.type !== "tool") continue;
    const state = part.state || {};
    const output = String(state.output || (state.metadata && state.metadata.output) || "");
    const command = String((state.input && state.input.command) || "");
    const at = Number(row.time_created) || 0;
    const exitCode = Number(state.metadata && state.metadata.exit);
    const failed = state.status === "error" || (Number.isFinite(exitCode) && exitCode !== 0);
    if (failed) {
      const line = (output.split("\n").find((l) => /No such file|cannot|command not found|error:|Error/.test(l)) || output).trim();
      nodes.push({
        id: "chatpart:" + row.id,
        kind: "failure",
        source: "chat-live",
        verdict: "error",
        ts: at ? new Date(at).toISOString() : "",
        tsMs: at,
        sig: redact(line).replace(/\b\d+\b/g, "N").slice(0, 120),
        status: "open",
        severity: "high",
        summary: redact(line).slice(0, 200),
        command: redact(command),
        file: "",
        line: null,
        session: row.session_id,
        message: row.message_id,
        part: row.id,
      });
    } else if (state.status === "completed" && /(?:self-test: PASS|RESULT: PASS)/.test(output)) {
      const script = (command.match(/([A-Za-z0-9._/-]+\.(?:py|sh|mjs))\b/) || [])[1] || "";
      nodes.push({
        id: "chatpart:" + row.id,
        kind: "win",
        source: "chat-live",
        verdict: "PASS",
        ts: at ? new Date(at).toISOString() : "",
        tsMs: at,
        sig: script || "self-test",
        status: "fixed",
        severity: "low",
        summary: redact("self-test PASS: " + command),
        command: redact(command),
        file: script,
        line: null,
        session: row.session_id,
        message: row.message_id,
        part: row.id,
      });
    }
  }
  return nodes;
}

// Deduplicate failures into signatures and resolve what the evidence already
// closed. Raw event counts are not a backlog: 560 failures may be a handful of
// recurring signatures. A later win for the same source+signature closes it; a
// guard block is caught by policy; a stale or test/fixture path is accepted.
//
// Status vocabulary (stable API keys, human labels live in the UI):
//   open     -> Unresolved: a current signature with no later win
//   caught   -> Blocked by guard: the guard stopped the command itself
//   accepted -> Archived (monitor/test): monitoring noise, test/agent paths,
//               or a stale record past RECENT_MS
//   fixed    -> Resolved later: a later win with the same signature
export function triageNodes(nodes, now = Date.now()) {
  const groups = new Map();
  for (const n of nodes) {
    if (n.kind !== "failure" && n.kind !== "win") continue;
    const key = n.source + ":" + n.sig;
    let g = groups.get(key);
    if (!g) {
      g = { key, source: n.source, sig: n.sig, events: 0, failures: [], wins: [], first: 0, last: 0 };
      groups.set(key, g);
    }
    if (n.kind === "failure") {
      g.events += 1;
      g.failures.push(n);
    } else {
      g.wins.push(n);
    }
    if (n.tsMs) {
      g.first = g.first ? Math.min(g.first, n.tsMs) : n.tsMs;
      g.last = Math.max(g.last, n.tsMs);
    }
  }
  const list = [];
  for (const g of groups.values()) {
    const fails = g.failures.sort((a, b) => (a.tsMs || 0) - (b.tsMs || 0));
    const lastFail = fails[fails.length - 1];
    const winAfter = g.wins
      .filter((w) => (w.tsMs || 0) > (lastFail?.tsMs || 0))
      .sort((a, b) => (b.tsMs || 0) - (a.tsMs || 0))[0];
    let status = "open", reason = "", closedBy = null;
    if (winAfter) {
      status = "fixed";
      reason = "later win";
      closedBy = winAfter.id;
    } else if (!lastFail) {
      status = "fixed";
      reason = "win only";
    } else if (lastFail.source === "guard" && (lastFail.verdict === "block" || lastFail.verdict === "injection")) {
      status = "caught";
      reason = "guard blocked";
    } else if ((lastFail.source === "chat" || lastFail.source === "chat-live") &&
      (!lastFail.sig || TEST_PATH_RE.test(lastFail.path || lastFail.sig) || HOST_HOME_RE.test(lastFail.path || lastFail.sig) ||
       AGENT_TEST_CMD_RE.test(lastFail.command || "") || now - (lastFail.tsMs || 0) > RECENT_MS)) {
      status = "accepted";
      reason = "test/agent path or stale";
    } else if (lastFail.source === "ledger" && lastFail.sig.startsWith("ADVISORY:")) {
      status = "accepted";
      reason = "monitor advisory";
    } else if (lastFail.source === "ledger" && now - (lastFail.tsMs || 0) > RECENT_MS) {
      status = "accepted";
      reason = "stale ledger FAIL";
    } else if (lastFail.source === "ledger") {
      status = "open";
      reason = lastFail.sig.startsWith("GATE:") ? "gate failure" : "recent ledger FAIL";
    } else if (lastFail.source === "guard" && now - (lastFail.tsMs || 0) > RECENT_MS) {
      status = "accepted";
      reason = "stale advisory";
    } else if (lastFail.source === "guard") {
      status = "open";
      reason = "guard advisory";
    } else if (lastFail.source === "rules") {
      status = "open";
      reason = "learned avoidance rule";
    }
    for (const f of fails) {
      const win = g.wins.find((w) => (w.tsMs || 0) > (f.tsMs || 0));
      if (win) f.status = "fixed";
      else if (f.source === "guard" && (f.verdict === "block" || f.verdict === "injection")) f.status = "caught";
      else if (status === "accepted") f.status = "accepted";
      else if (status === "fixed") f.status = "fixed";
      else f.status = "open";
    }
    g.status = status;
    g.reason = reason;
    g.closedBy = closedBy;
    list.push(g);
  }
  const open = list.filter((g) => g.status === "open").sort((a, b) => b.last - a.last);
  return { groups: list, open };
}

export function lineageFromSources({ guardRows = [], ledgerRows = [], learned = {}, rules = {}, chatLive = [], chatDb, diagnostics = {} } = {}) {
  let nodes = [
    ...guardNodes(guardRows),
    ...ledgerNodes(ledgerRows),
    ...learnedNodes(learned),
    ...ruleNodes(rules),
    ...chatLive,
    ...(diagnostics.nodes || []),
  ];
  const byId = new Map();
  for (const n of nodes) if (!byId.has(n.id)) byId.set(n.id, n);
  const allNodes = [...byId.values()].sort((a, b) => (b.tsMs || 0) - (a.tsMs || 0));
  // Counts are the full picture; the graph is capped so it stays responsive.
  // A cap that also capped the counts made a new failure look like no change:
  // one failure replaced another and "open" stayed flat.
  const triage = triageNodes(allNodes.filter((n) => n.kind !== "diag"));
  const counts = {
    failure: 0, win: 0, open: 0, openEvents: 0, outstanding: 0,
    caught: 0, accepted: 0, fixedEvents: 0,
  };
  const sources = {};
  for (const n of allNodes) {
    if (n.kind === "diag") {
      sources[n.source] = (sources[n.source] || 0) + 1;
      continue;
    }
    if (n.kind === "failure") {
      counts.failure += 1;
      if (n.status === "open") counts.openEvents += 1;
      else if (n.status === "caught") counts.caught += 1;
      else if (n.status === "accepted") counts.accepted += 1;
      else if (n.status === "fixed") counts.fixedEvents += 1;
    } else {
      counts.win += 1;
    }
    sources[n.source] = (sources[n.source] || 0) + 1;
  }
  counts.outstanding = triage.open.length;
  counts.open = triage.open.length;
  nodes = allNodes.slice(0, NODE_CAP);
  const edges = [...connect(nodes), ...(diagnostics.edges || [])];
  const compact = triage.groups.map((g) => ({
    key: g.key, source: g.source, sig: g.sig, status: g.status, events: g.events,
    first: g.first, last: g.last, reason: g.reason, closedBy: g.closedBy,
  }));
  return {
    generated: new Date().toISOString(), rev: lineageRev(chatDb), counts, sources,
    nodes, edges, total: allNodes.length,
    triage: { open: compact.filter((g) => g.status === "open"), groups: compact.slice(0, 100) },
  };
}

function readGuardRows() {
  const rows = [];
  try {
    for (const line of readFileSync(OBS + "guard.log", "utf8").split("\n")) {
      if (!line.trim()) continue;
      try {
        rows.push(JSON.parse(line));
      } catch {
        /* skip malformed */
      }
    }
  } catch {
    /* absent */
  }
  return rows;
}

function readLedgerRows() {
  try {
    // GUARD rows duplicate guard.log; the guard log is the source of truth.
    // Session IDs are normalised in ledgerNodes so the same advisory class is
    // one signature, not one per session.
    const db = new DatabaseSync(OBS + "observability.db", { readOnly: true });
    return db.prepare(
      "select id, ts, type, actor, tool, resource, verdict, detail, rev, source, source_key, ts_epoch " +
      "from ledger where type in ('GATE','ADVISORY','closeout') " +
      "and verdict in ('FAIL','PASS') order by id desc limit 400"
    ).all();
  } catch {
    return [];
  }
}

export function lineageRev(chatDb) {
  let max = 0;
  for (const f of ["guard.log", "learned-paths.json", "learned-rules.json", "observability.db", "observability.db-wal", "last-gate.json", "diagnostics.json"]) {
    try {
      max = Math.max(max, statSync(OBS + f).mtimeMs);
    } catch {
      /* absent */
    }
  }
  const db = resolveChatDb(chatDb);
  if (db) {
    for (const f of [db, db + "-wal"]) {
      try {
        max = Math.max(max, statSync(f).mtimeMs);
      } catch {
        /* absent */
      }
    }
  }
  return String(Math.floor(max));
}

export function buildLineage({ chatDb } = {}) {
  return lineageFromSources({
    guardRows: readGuardRows(),
    ledgerRows: readLedgerRows(),
    learned: readJson(OBS + "learned-paths.json", {}),
    rules: readJson(OBS + "learned-rules.json", {}),
    chatLive: chatNodes(chatDb),
    chatDb,
    diagnostics: readJson(OBS + "diagnostics.json", { nodes: [], edges: [] }),
  });
}

function selfTest() {
  let fails = 0;
  const guard = guardNodes([
    { ts: "2026-01-01T00:00:00Z", verdict: "block", message: "blocked sed", patterns: ["sed"], command: "sed -i x" },
    { ts: "2026-01-01T00:01:00Z", verdict: "fix", message: "removed 2>/dev/null", patterns: ["2>/dev/null"], command: "ls 2>/dev/null" },
    { ts: "2026-01-01T00:02:00Z", verdict: "warn", message: "echo", patterns: ["echo"] },
  ]);
  if (guard.length === 2 && guard.filter((n) => n.kind === "win").length === 1) {
    console.log("  PASS guard mapping (block failure, fix win, warn skipped)");
  } else {
    fails += 1;
    console.log("  FAIL guard mapping");
  }
  const learned = learnedNodes({
    paths: [{ path: "/tmp/x", root: "/tmp", count: 2, samples: [{ session: "s1", part: "p1", ts: 10 }] }],
    wins: [{ script: "x.sh", command: "./x.sh --self-test", last_ts: 20, session: "s2", part: "p2" }],
  });
  if (learned.length === 2 && learned[0].session === "s1" && learned[1].session === "s2") {
    console.log("  PASS learned nodes carry session drill-down");
  } else {
    fails += 1;
    console.log("  FAIL learned nodes");
  }
  const g = lineageFromSources({ guardRows: [
    { ts: "2026-01-01T00:00:00Z", verdict: "block", message: "blocked sed", patterns: ["sed"] },
    { ts: "2026-01-01T00:01:00Z", verdict: "fix", message: "fixed sed", patterns: ["sed"] },
  ] });
  if (g.nodes.length === 2 && g.edges.some((e) => e.relation === "fixes")) {
    console.log("  PASS fix edge links win to prior failure");
  } else {
    fails += 1;
    console.log("  FAIL fix edge");
  }
  const dg = lineageFromSources({ diagnostics: { nodes: [
    { id: "diag:edge:dashboard", kind: "diag", status: "PASS", source: "diagnostics",
      sig: "edge · dashboard", summary: "401", tsMs: 1 },
  ], edges: [] } });
  if (dg.counts.failure === 0 && dg.counts.win === 0 &&
      dg.nodes.some((n) => n.id === "diag:edge:dashboard") && dg.triage.open.length === 0) {
    console.log("  PASS diagnostics nodes stay out of failure/win/triage counts");
  } else {
    fails += 1;
    console.log("  FAIL diagnostics accounting");
  }
  if (redact("TOKEN=abc123 Bearer xyz sk-abcdefghij").includes("***")) {
    console.log("  PASS redaction");
  } else {
    fails += 1;
    console.log("  FAIL redaction");
  }
  const dbPath = "/tmp/lineage-chat-selftest-" + process.pid + ".db";
  try {
    const con = new DatabaseSync(dbPath);
    con.exec("create table part (id text, session_id text, message_id text, time_created integer, data text)");
    const errPart = {
      type: "tool",
      state: { status: "error", output: "No such file or directory: /tmp/x", input: { command: "python3 /tmp/x" } },
    };
    const winPart = {
      type: "tool",
      state: { status: "completed", output: "self-test: PASS", input: { command: "python3 scripts/x.py --self-test" } },
    };
    const noisyPart = {
      type: "tool",
      state: {
        status: "completed",
        output: "error: cannot bind http://0.0.0.0:5099 (EADDRINUSE)",
        metadata: { exit: 0 },
        input: { command: "bash scripts/web-restart.sh" },
      },
    };
    con.prepare("insert into part values (?,?,?,?,?)").run("p1", "s1", "m1", 10, JSON.stringify(errPart));
    con.prepare("insert into part values (?,?,?,?,?)").run("p2", "s1", "m2", 20, JSON.stringify(winPart));
    con.prepare("insert into part values (?,?,?,?,?)").run("p3", "s1", "m3", 30, JSON.stringify(noisyPart));
    con.close();
    const live = chatNodes(dbPath);
    if (live.length === 2 && live.some((n) => n.kind === "failure" && n.session === "s1") &&
        live.some((n) => n.kind === "win" && n.part === "p2") &&
        !live.some((n) => n.part === "p3")) {
      console.log("  PASS live chat tail (error failure + self-test win)");
    } else {
      fails += 1;
      console.log("  FAIL live chat tail");
    }
  } catch (e) {
    fails += 1;
    console.log("  FAIL live chat tail: " + e.message);
  }
  for (const f of [dbPath, dbPath + "-wal", dbPath + "-shm"]) {
    try { unlinkSync(f); } catch { /* absent */ }
  }
  const now = Date.now();
  const tri = lineageFromSources({
    guardRows: [
      { ts: new Date(now - 3600e3).toISOString(), verdict: "advisory", message: "recent advisory", patterns: ["adv"] },
      { ts: new Date(now - 2 * 86400e3).toISOString(), verdict: "block", message: "blocked rm", patterns: ["rm -rf"] },
      { ts: new Date(now - 10 * 86400e3).toISOString(), verdict: "advisory", message: "old advisory", patterns: ["old"] },
    ],
    ledgerRows: [
      { id: 1, ts: new Date(now - 7200e3).toISOString(), type: "GATE", resource: "harness", verdict: "FAIL", detail: "gate fail", ts_epoch: Math.floor((now - 7200e3) / 1000) },
      { id: 2, ts: new Date(now - 3600e3).toISOString(), type: "GATE", resource: "harness", verdict: "PASS", detail: "gate pass", ts_epoch: Math.floor((now - 3600e3) / 1000) },
    ],
    learned: { paths: [{ path: "/tmp/opencode/x", count: 1, samples: [{ session: "s", part: "p", ts: now - 1000 }] }], wins: [] },
    rules: { avoid: [{ shape: "kill", total: 4 }] },
  });
  const openKeys = tri.triage.open.map((g) => g.key);
  if (tri.counts.outstanding === 2 && tri.counts.failure === 6 && tri.counts.caught === 1 &&
      tri.counts.accepted === 2 && tri.counts.fixedEvents === 1 &&
      openKeys.includes("guard:adv") && openKeys.includes("rules:kill")) {
    console.log("  PASS triage (recent advisory + rule open; block caught; stale/path accepted; ledger PASS fixed)");
  } else {
    fails += 1;
    console.log("  FAIL triage counts " + JSON.stringify(tri.counts) + " open=" + JSON.stringify(openKeys));
  }
  console.log("self-test: " + (fails ? "FAIL" : "PASS"));
  return fails ? 1 : 0;
}

function main(argv) {
  if (argv.includes("--self-test")) return selfTest();
  const data = buildLineage();
  if (argv.includes("--stdout") || argv.includes("--json")) {
    console.log(JSON.stringify(data, null, 2));
    return 0;
  }
  if (argv.includes("--triage")) {
    const t = data.triage;
    console.log("# outstanding signatures: " + t.open.length);
    for (const g of t.open) {
      const when = g.last ? new Date(g.last).toISOString() : "";
      console.log("# OPEN " + g.source + " " + g.sig + " events=" + g.events + " last=" + when + " (" + g.reason + ")");
    }
    for (const g of t.groups.filter((x) => x.status !== "open").slice(0, 10)) {
      console.log("# " + g.status.toUpperCase() + " " + g.source + " " + g.sig + " events=" + g.events + " (" + g.reason + ")");
    }
    writeFileSync(OBS + "lineage-triage.json", JSON.stringify(t, null, 2) + "\n");
    return 0;
  }
  if (argv.includes("--write")) {
    writeFileSync(OBS + "lineage.json", JSON.stringify(data, null, 2) + "\n");
  }
  console.log("# lineage: failures=" + data.counts.failure + " wins=" + data.counts.win +
    " open=" + data.counts.open + " nodes=" + data.nodes.length + " edges=" + data.edges.length);
  console.log("# sources: " + JSON.stringify(data.sources));
  if (argv.includes("--write")) console.log("# wrote: " + OBS + "lineage.json");
  return 0;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  process.exitCode = main(process.argv.slice(2));
}
