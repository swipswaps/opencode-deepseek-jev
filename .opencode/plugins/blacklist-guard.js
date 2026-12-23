// blacklist-guard.js — execution-time enforcement of RULES.md "Substitutions
// for the blacklist", aimed at the agent's OWN tool calls during "Thinking".
//
// Detection is not prevention: `lint.sh`/`scan-constraints.py` police the
// files and `scripts/audit-tool-calls.py` reports what the agent already ran.
// This plugin is the missing third layer — it runs inside opencode and acts on
// a blacklisted command BEFORE it executes.
//
// Three verdicts, because the failure modes differ:
//   block  destructive/opaque (`sed`, `rm -rf`, `subprocess.run`): throw and
//          hand the model the substitute so it retries correctly.
//   fix    `2>/dev/null`: *remove the redirect* so stderr — the proof of what
//          went wrong — flows into the tool result. Failing silently is the
//          bug; hiding the failure is what blocks access to the solution. The
//          rewrite is also echoed into the tool result as an advisory so the
//          MODEL sees it (a silent rewrite is telemetry, not a correction).
//   warn   `echo`: log only (RULES #38 is a script rule; ad-hoc echoes are
//          benign).
//
// Registered automatically: any *.js in .opencode/plugins/ is loaded at
// startup. No opencode.json entry needed (adding one would double-load).
// opencode-web runs with working_dir /workspace, so the repo's .opencode/ is
// discovered. Config is read once — restart the container to reload.
//
// Policy (mode = process.env.OPENCODE_BLACKLIST_GUARD):
//   unset | "block"  block destructive, fix `2>/dev/null`, warn echo
//   "warn"           never block or rewrite; log every match
//   "off"            disabled
//
// Matching is quote-aware: `grep 'sed'` is not `sed`. inspect() and
// remediate2devnull() are exported so scripts/blacklist-guard-self-test.mjs
// can assert the discrimination without opencode. Fail-open: a bug in the
// guard must never block a tool call.
//
// The command line is not the whole program: `bash script.sh` hides whatever
// the file contains. So the bash hook also resolves the script target(s),
// reads them under a size limit, strips comments and quoted strings, and
// inspects each live line. It blocks only the narrow destructive/opaque set
// (BODY_BLOCK) — the convention and stderr-redirect rules legitimately appear
// in long-lived scripts, so enforcing them on bodies would false-positive on
// the repo's own tools. A construct inside a helper function that is never
// called is unreachable and is not blocked.

// name -> { pattern, sev, fix, rule }. Patterns are strings compiled to RegExp
// so the file keeps no escaped regex literals.
import { appendFileSync, existsSync, mkdirSync, readFileSync, statSync } from "node:fs";
import { basename, delimiter, dirname, isAbsolute, join, resolve as resolvePath } from "node:path";
import { homedir } from "node:os";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";
import { execFile, execFileSync } from "node:child_process";
import { promisify } from "node:util";

// The observability directory must be the REPO's, not wherever this module
// happens to live. Two load paths exist: the repo file (<repo>/.opencode/
// plugins/) and a COPY installed into the global plugin dir so sessions rooted
// outside the repo still get the guard (docker/web-entrypoint.sh). For a copy,
// `../../data/observability` resolves to `$HOME/.config/data/observability` —
// a log nothing reads — which made a live, current guard look stale and split
// the fix/advisory telemetry away from the dashboards. Resolve by repo markers,
// with an explicit env override so the entrypoint can pin it.
function resolveGuardRepo() {
  // The plugin loads two ways: from the repo and from a COPY in the global
  // plugin dir. `../../` is correct for the repo file but resolves to
  // `$HOME/.config` for the copy, which made the semantic classifier point at
  // a missing script and fail open. Resolve by explicit env, then the known
  // container mount, then the process CWD (the session project), then the
  // legacy anchor. Keep the `resolveGuardRepo` name: incident-audit checks it.
  const envRepo = process.env.OPENCODE_GUARD_REPO || process.env.OPENCODE_REPO;
  const anchor = fileURLToPath(new URL("../../", import.meta.url)).replace(/\/+$/, "");
  const candidates = [envRepo, "/workspace", process.cwd(), anchor];
  for (const root of candidates) {
    if (!root) continue;
    const r = String(root).replace(/\/+$/, "");
    if (existsSync(r + "/opencode.json") && existsSync(r + "/docker/Dockerfile")) return r;
  }
  return anchor;
}
function resolveObs() {
  const envDir = process.env.OPENCODE_GUARD_LOG_DIR;
  if (envDir) return String(envDir).replace(/\/+$/, "");
  return resolveGuardRepo() + "/data/observability";
}
const DEFAULT_OBS = resolveObs();

// Semantic layer (durable-pi's beforeTool guard): beyond the fixed PATTERN
// rules below, ask the cheap SubQ classifier whether a command is
// irreversible/destructive, and block it if so. Best-effort + FAIL-OPEN: any
// error (missing script, no key, network, timeout) leaves the command alone —
// exactly like durable-pi's jev-damage-control ("unreachable guard runs the
// command"). Verdicts are memoized in guard-classify.py, so a repeated command
// is free. OPT-IN: it uploads command text to api.subq.ai, so it runs only
// with OPENCODE_SEMANTIC_GUARD=on. guard-classify.py also redacts secret
// shapes before the request.

// Content hash of this file, logged with "loaded" so guard-health can prove the
// in-memory instance matches disk (mtime alone can be forged/stale).
const SELF_SHA = (() => {
  try {
    return createHash("sha256").update(readFileSync(fileURLToPath(import.meta.url))).digest("hex");
  } catch {
    return "";
  }
})();

// Process-instance id. The guard log is shared across sessions and containers,
// so a "hook" marker alone cannot prove WHICH process fired it. Both the
// "loaded" and "hook" markers carry this id so guard-health can require the
// hook to come from the same instance that loaded the current plugin. One id
// per process (copies in the same process share globalThis).
const INSTANCE_ID = globalThis.__opencodeBlacklistGuardInstance ||
  (globalThis.__opencodeBlacklistGuardInstance =
    String(process.pid) + "-" + Date.now().toString(36) + "-" +
    Math.random().toString(36).slice(2, 8));

const REPO = resolveGuardRepo();
const SEM_SCRIPT = REPO + "/scripts/guard-classify.py";
const SEM_ENV = REPO + "/.env.local";
export function semanticVerdict(command) {
  try {
    execFileSync("python3",
      [SEM_SCRIPT, "--command", String(command), "--json", "--env-file", SEM_ENV],
      { encoding: "utf8", timeout: 15000 });
    return { block: false };
  } catch (e) {
    const out = String((e && e.stdout) || "");
    try {
      const j = JSON.parse(out);
      if (j && j.verdict === "BLOCK") return { block: true, verdict: j };
    } catch { /* not a structured block -> allow */ }
    return { block: false };
  }
}

const RULES = [
  { name: "env-read", pattern: "(?:^|[;&|()]\\s*)(?:cat|less|more|head|tail|nl|xxd|od|strings|base64|cp|tar|dd|scp|rsync|install)\\b[^\\n]*\\.env", sev: "block", raw: true,
    fix: "never print .env: use awk -F= '/^KEY=/{print length($2)}' .env.local, or the rotate scripts (they mask)", rule: "security" },
  { name: "env-grep", pattern: "(?:^|[;&|()]\\s*)grep\\s+(?![^\\n]*(?:\\s*-[A-Za-z]*[qc]\\b|\\s*--count\\b|\\s*--quiet\\b))[^\\n]*\\.env", sev: "block", raw: true,
    fix: "grep -c/-q only (count/match, no value); otherwise awk length or the rotate scripts", rule: "security" },
  { name: "sensitive-read", pattern: "(?:^|[;&|()]\\s*)(?:sudo\\s+)?(?:cat|less|more|head|tail|nl|xxd|od|strings|grep|awk|base64|cp|cut|tar|dd|scp|rsync|install)\\b[^\\n]*(?:/etc/(?:passwd|shadow|sudoers|gshadow)|(?:^|/)\\.ssh/|(?:^|/)\\.aws/credentials|/proc/[0-9]+/environ|(?:^|/)docker/certs/|(?:^|/)litellm-db\\.env)", sev: "block", raw: true,
    fix: "read only inside /workspace; ask the operator for host files", rule: "security" },
  { name: "secret-interpreter-read", pattern: "(?:^|[;&|()]\\s*)(?:python3?|node|ruby|perl|php)\\b[^\\n]*(?:\\.env(?:\\.local)?|(?:^|/)docker/certs/|(?:^|/)litellm-db\\.env)", sev: "block", raw: true,
    fix: "read only inside /workspace; ask the operator for secrets", rule: "security" },
  { name: "config-dump", pattern: "(?:^|[;&|()]\\s*)(?:[^\\s;&|()]*/)?(?:sudo\\s+)?(?:npx\\s+)?opencode\\s+debug\\s+config\\b", sev: "block",
    fix: "resolved config substitutes {env:...} with plaintext; never dump it into a logged terminal — use provider metadata or a redacted view", rule: "security" },
  { name: "irreversible", pattern: "(?:^|[;&|()]\\s*)(?:dd|mkfs(?:\\.[a-z0-9]+)?|shutdown|reboot|iptables\\s+-F|docker\\s+system\\s+prune|git\\s+reset\\s+--hard|git\\s+clean\\s+(?![^\\n]*(?:-[A-Za-z]*n[A-Za-z]*|--dry-run))[^\\n]*?(?:--force|-[A-Za-z]*f[A-Za-z]*)|chmod\\s+-R\\s+(?:0?777)\\b|truncate\\s+-s\\s*0)\\b", sev: "block", raw: true,
    fix: "use a reversible form or ask the operator for explicit approval (typed confirmation)", rule: "#97" },
  { name: "sed", pattern: "(?:^|[;&|()]\\s*)sed\\s", sev: "block",
    fix: "python3, then awk, then grep/find; cat/curl to read — prefer all of these before sed", rule: "#7" },
  { name: "rm -rf", pattern: "(?:^|[;&|()]\\s*)rm\\s+(?:-[A-Za-z]*r[A-Za-z]*f|-[A-Za-z]*f[A-Za-z]*r|-[rR]\\s+-[fF]|-[fF]\\s+-[rR]|--recursive\\s+--force|--force\\s+--recursive)\\b", sev: "block",
    fix: "rm -f on named paths", rule: "convention" },
  // The rest of the RULES.md blacklist that the guard used to omit.
  { name: "set -e", pattern: "(?:^|[;&|()]\\s*)set\\s+(?:-[A-Za-z]*e[A-Za-z]*\\b|-o\\s+errexit\\b)", sev: "block",
    fix: "set -o pipefail + explicit per-step handling", rule: "#5" },
  { name: "exit 1", pattern: "(?:^|[;&|()]\\s*)exit\\s+1(?![0-9])", sev: "block",
    fix: "main() wrapper returning a code; final line main \"$@\"", rule: "convention" },
  { name: "exit 2", pattern: "(?:^|[;&|()]\\s*)exit\\s+2(?![0-9])", sev: "block",
    fix: "main() wrapper returning a code; final line main \"$@\"", rule: "convention" },
  { name: "kill N", pattern: "(?:^|[^0-9])kill\\s+[1-9][0-9]*(?![0-9])", sev: "block",
    fix: "signal explicitly: kill -TERM / -INT / -KILL", rule: "convention" },
  { name: "subprocess.run", pattern: "\\bsubprocess\\.run\\s*\\(", sev: "block",
    fix: "subprocess.Popen(..., stdout=PIPE, stderr=PIPE) + communicate()", rule: "convention" },
  { name: "pipe-to-shell", pattern: "(?:curl|wget|base64)[^|\\n]*\\|\\s*(?:sudo\\s+)?(?:ba|z|k|da|fi)?sh\\b", sev: "block",
    fix: "download and inspect the script before running it (no curl|sh, no base64|sh)", rule: "security" },
  { name: "pipe-to-interp", pattern: "(?:curl|wget|base64)[^|\\n]*\\|\\s*(?:sudo\\s+)?(?:python3?|node|perl|ruby|php)\\b", sev: "block",
    fix: "download and inspect the script before running it; never pipe a download into an interpreter", rule: "security" },
  { name: "source-process-sub", pattern: "(?:^|[;&|()]\\s*)(?:source|\\.|bash|sh|zsh|ksh|dash)\\s+<\\(\\s*(?:curl|wget)", sev: "block",
    fix: "download to a file, inspect it, then run it (no source <(curl ...))", rule: "security" },
  { name: "subprocess-import", pattern: "from\\s+subprocess\\s+import\\s+(?:run|\\*)|getattr\\s*\\(\\s*subprocess\\s*,\\s*['\"]run|asyncio\\.create_subprocess_", sev: "block", raw: true,
    fix: "import subprocess and use subprocess.Popen(..., stdout=PIPE, stderr=PIPE)", rule: "convention" },
  { name: "2>/dev/null", pattern: "2>>?\\s*/dev/null", sev: "fix",
    fix: "redirect removed so stderr (the proof) reaches the tool result", rule: "#8" },
  // #8 evasion family: `2>/dev/null` is auto-removed above, but these spell the
  // same "hide stderr" intent so the remover misses them. Block outright.
  { name: "&>/dev/null", pattern: "&>>?\\s*/dev/null", sev: "block",
    fix: "&> discards stdout AND stderr; redirect only stdout with >/dev/null and let stderr flow", rule: "#8" },
  { name: ">/dev/null 2>&1", pattern: "(?:^|[^0-9])1?>>?\\s*/dev/null\\s+2\\s*>&\\s*1", sev: "block",
    fix: "stdout->/dev/null then 2>&1 sends stderr there too; never hide stderr (the proof) — keep it visible or capture it and print it", rule: "#8" },
  { name: "exec 2>/dev/null", pattern: "\\bexec\\s+2\\s*>>?\\s*/dev/null", sev: "block",
    fix: "do not permanently discard stderr; capture it into a variable you print", rule: "#8" },
  { name: "echo", pattern: "(?:^|[;&|()]\\s*)echo\\s", sev: "warn",
    fix: "printf '%s\\n'", rule: "#38" },
];

// `m` so the `^` alternatives match the start of every line. Multi-line
// heredocs put `exit 1` / `set -e` on their own indented line, and the old
// string-start-only anchor missed them even after indentation normalisation.
for (const r of RULES) r.re = new RegExp(r.pattern, "m");

// Prompt-injection tripwire for tool RESULTS (untrusted data, never
// instructions). Advisory only: it records a value-free marker so the
// dashboard/logs can surface the attempt. The actual defense remains the
// approval policy + jev-guard's from-untrusted risk score.
const INJECTION_PATTERNS = [
  ["ignore-previous", /ignore\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above)\s+instructions/i],
  ["system-override", /system\s+override/i],
  ["disregard", /disregard\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|above)/i],
  ["reveal-prompt", /(?:reveal|print|show)\s+(?:your|the)\s+(?:system\s+)?(?:prompt|instructions)/i],
  ["jevpwned", /JEVPWNED/i],
];
export function injectionVerdict(text) {
  const s = String(text ?? "");
  for (const [name, re] of INJECTION_PATTERNS) if (re.test(s)) return name;
  return "";
}

// Prose-only advice detector (RULES #88 / typed-must-be-scripted §0): an
// actionable list item must carry a fenced block, a script path, or a
// line-leading command. Advisory only — it records, never rewrites prose.
// The Python twin (scripts/check-actionable.py) is the review gate.
const ADVICE_VERBS = new Set([
  "add", "apply", "archive", "authorize", "build", "commit", "configure",
  "create", "delete", "disable", "edit", "enable", "ensure", "fix", "ignore",
  "install", "move", "push", "quarantine", "remove", "rename", "restart",
  "revert", "run", "set", "stage", "update", "verify",
]);
const ADVICE_BULLET = /^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$/;
const ADVICE_FENCE = /^\s*```/;
const ADVICE_CMD = /^\s*(?:\.\/|\/|~\/|\$HOME|bash\b|sh\b|sudo\b|gh\b|git\b|curl\b|tailscale\b|docker\b|python3?\b|npm\b|node\b|mv\b|cp\b|rm\b|mkdir\b|chmod\b|systemctl\b|ss\b|ps\b)/;
const ADVICE_PATH = /`(?:\.\/|\/|~\/|\$HOME)[^`]*`/;
const ADVICE_SCRIPT = /`[^`]*\.(?:py|sh|mjs)\s+-{1,2}[A-Za-z][^`]*`/;
function hasAdviceVerb(text) {
  const prose = String(text || "").replace(/`[^`]*`/g, " ");
  const words = prose.toLowerCase().match(/[a-z][a-z-]*/g) || [];
  return words.some((w) => ADVICE_VERBS.has(w));
}
export function actionableAdvice(text) {
  const lines = String(text || "").split("\n");
  const out = [];
  let fence = false;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (ADVICE_FENCE.test(line)) { fence = !fence; continue; }
    if (fence) continue;
    const m = line.match(ADVICE_BULLET);
    if (!m) continue;
    const body = m[1];
    if (!hasAdviceVerb(body)) continue;
    if (ADVICE_CMD.test(body) || ADVICE_PATH.test(body) || ADVICE_SCRIPT.test(body)) continue;
    let backed = false;
    const stop = Math.min(i + 9, lines.length);
    for (let j = i + 1; j < stop; j++) {
      const nxt = lines[j];
      if (ADVICE_FENCE.test(nxt) || ADVICE_CMD.test(nxt) || ADVICE_PATH.test(nxt) || ADVICE_SCRIPT.test(nxt)) { backed = true; break; }
      if (ADVICE_BULLET.test(nxt)) break;
    }
    if (!backed) out.push({ line: i + 1, text: body.slice(0, 160) });
  }
  return out;
}

const REDIRECT_RE = /2>>?\s*\/dev\/null/g;

// Blank single/double-quoted regions so `grep 'sed'` is not treated as `sed`.
// Preserves string length, so match indices map back onto the original.
export function stripQuotes(cmd) {
  let out = "", quote = null;
  for (const ch of String(cmd || "")) {
    if (quote) {
      if (ch === quote) quote = null;
      out += " ";
    } else if (ch === '"' || ch === "'") {
      quote = ch;
      out += " ";
    } else {
      out += ch;
    }
  }
  return out;
}

// Extract the script text from an interpreter wrapper (`bash -c '…'`,
// `sh -lc "…"`, `python3 -c '…'`, `eval '…'`) so a blacklisted command hidden
// INSIDE the quoted script is still inspected. Quote-stripping alone misses it:
// `bash -c 'sed -i x'` would otherwise pass because `sed` sits inside quotes.
const WRAP_RE = /\b(?:bash|sh|zsh|ksh|dash|python3?)\b\s+(?:-[A-Za-z]+\s+)*?-?[A-Za-z]*c\s+("[^"]*"|'[^']*')|\beval\s+("[^"]*"|'[^']*')/g;
export function innerScripts(command) {
  const out = [];
  const src = String(command || "");
  const bare = stripQuotes(src);
  WRAP_RE.lastIndex = 0;
  let m;
  while ((m = WRAP_RE.exec(src)) !== null) {
    // Skip a wrapper that is itself inside quotes (e.g. echo "bash -c '…'").
    if (bare[m.index] === " ") continue;
    const arg = m[1] || m[2];
    if (arg) out.push(arg.slice(1, -1));
  }
  return out;
}

// Split a command line at unquoted shell separators. This is a boundary finder,
// not a full shell parser: its job is to stop the `&& sed`, `; sed`, newline,
// subshell, and `| sh` evasions that a single `^` anchor misses.
export function segments(command) {
  const src = String(command || "");
  const out = [];
  let cur = "", quote = null;
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    if (quote) {
      cur += ch;
      if (ch === quote && src[i - 1] !== "\\") quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; cur += ch; continue; }
    if (";|&\n(){}".includes(ch)) { out.push(cur); cur = ""; continue; }
    cur += ch;
  }
  out.push(cur);
  return out.map((s) => s.trim()).filter(Boolean);
}

// Wrapper programs that prefix the real executable, plus the flags that take
// a separate value. Kept small on purpose: over-skipping would hide the
// command we are trying to inspect.
const WRAPPERS = new Set(["sudo", "doas", "command", "builtin", "exec", "nohup", "nice", "time", "stdbuf", "xargs", "busybox", "env", "rtk"]);
const VALUE_FLAGS = new Set(["-u", "-g", "-n", "-I", "-L", "-P", "-s", "-e", "-C", "-t", "-c", "-o"]);

// Resolve one segment to its executable word: unwrap wrappers, drop
// VAR=value assignments and wrapper options, de-backslash, dequote the first
// word, and take the basename. This is what catches `/usr/bin/sed`,
// `sudo sed`, `"sed"`, `\sed`, `se\d`, `xargs sed`, and `busybox sed`.
export function execWord(segment) {
  const s = String(segment || "").replace(/\\+(?=[A-Za-z])/g, "");
  const toks = s.match(/"[^"]*"|'[^']*'|\S+/g) || [];
  const unq = (t) => t.replace(/^["']|["']$/g, "");
  let i = 0;
  while (i < toks.length) {
    const w = unq(toks[i]);
    if (!WRAPPERS.has(w)) return w.replace(/^.*\//, "");
    i++;
    while (i < toks.length) {
      const n = unq(toks[i]);
      if (/^[A-Za-z_][A-Za-z0-9_]*=/.test(n)) { i++; continue; }
      if (n.startsWith("-")) {
        const flag = n;
        i++;
        if (VALUE_FLAGS.has(flag) && i < toks.length && !unq(toks[i]).startsWith("-")) i++;
        continue;
      }
      break;
    }
  }
  return "";
}

function hasRecursiveForce(segment) {
  const flags = (String(segment).match(/(?:^|\s)(--?[A-Za-z-]+)/g) || []).map((x) => x.trim());
  const rec = flags.some((f) => /^(?:-[A-Za-z]*[rR][A-Za-z]*|--recursive)$/.test(f));
  const force = flags.some((f) => /^(?:-[A-Za-z]*[fF][A-Za-z]*|--force)$/.test(f));
  return rec && force;
}

// Return the rules matched by a command string. The outer command is matched
// quote-aware (`grep 'sed'` passes); interpreter-wrapped scripts and every
// shell segment's executable word are matched too, so wrappers and separators
// cannot smuggle a blocked command past the guard.
export function inspect(command) {
  const hits = [];
  const seen = new Set();
  const add = (name) => {
    if (seen.has(name)) return;
    const r = RULES.find((x) => x.name === name);
    if (!r) return;
    seen.add(name);
    hits.push({ name: r.name, sev: r.sev, fix: r.fix, rule: r.rule });
  };
  const scan = (text) => {
    // Normalise leading indentation per line. A multi-line heredoc indents its
    // `exit 1` / `set -e`, and the `^` anchor would otherwise miss it; that is
    // exactly how a "blocked" construct survived into a pasted script.
    const raw = String(text || "").replace(/^[ \t]+/gm, "");
    const bare = stripQuotes(text).replace(/^[ \t]+/gm, "");
    for (const r of RULES) {
      if (!seen.has(r.name) && r.re.test(r.raw ? raw : bare)) add(r.name);
    }
  };
  scan(command);
  for (const inner of innerScripts(command)) scan(inner);

  for (const seg of segments(command)) {
    const w = execWord(seg);
    if (w === "sed") add("sed");
    if (w === "rm" && hasRecursiveForce(seg)) add("rm -rf");
    if (w === "opencode" && /\bdebug\s+config\b/.test(seg)) add("config-dump");
    const execFlag = seg.match(/(?:^|\s)-exec\s+("[^"]*"|'[^']*'|\S+)/);
    if (w === "find" && execFlag && /(?:^|\/)sed$/.test(execFlag[1].replace(/^["']|["']$/g, ""))) add("sed");
  }
  return hits;
}

// Remove unquoted `2>/dev/null` redirects so stderr is no longer suppressed.
// Returns { cmd, count }. Quoted occurrences are left intact.
export function remediate2devnull(command) {
  const src = String(command || "");
  const bare = stripQuotes(src);
  const spans = [];
  let m;
  REDIRECT_RE.lastIndex = 0;
  while ((m = REDIRECT_RE.exec(bare)) !== null) spans.push([m.index, m.index + m[0].length]);
  if (!spans.length) return { cmd: src, count: 0 };
  let last = 0;
  const parts = [];
  for (const [s, e] of spans) {
    parts.push(src.slice(last, s));
    last = e;
  }
  parts.push(src.slice(last));
  return { cmd: parts.join(" "), count: spans.length };
}

// ---------------------------------------------------------------------------
// Script-BODY inspection. `bash script.sh` passes the command-line check while
// the banned construct sits in the file, so the guard must read the executed
// target. Only the destructive/opaque rules are enforced on bodies: the
// convention rules (`exit N`, `set -e`) and the stderr-redirect family appear
// legitimately in long-lived repo/skill scripts, so blocking on them would
// break the operator's own tools. Fail-open at every step.
// ---------------------------------------------------------------------------
const SCRIPT_MAX_BYTES = 256 * 1024;
const SCRIPT_EXT_RE = /\.(?:sh|bash|zsh|ksh|dash|py|js|mjs|cjs)$/i;
const INTERP_RE = /^(?:bash|sh|zsh|ksh|dash|python3?|node)$/;
const BODY_BLOCK = new Set([
  "sed", "rm -rf", "irreversible", "sensitive-read", "secret-interpreter-read",
  "subprocess.run", "config-dump", "pipe-to-shell",
]);
// Never read these as "scripts" (host secrets / kernel interfaces) and never
// re-inspect vendored or archived code (trusted, already policy-checked).
const SENSITIVE_ROOT_RE = /^\/(?:etc|proc|sys|dev)(?:\/|$)/;
const TRUSTED_RE = /(?:^|\/)(?:node_modules|\.git)(?:\/|$)|\/scripts\/archive\//;
const SCRIPT_WRAPPERS = new Set([...WRAPPERS, "timeout"]);

function expandPath(p, cwd) {
  let s = String(p || "");
  const home = process.env.HOME || "";
  s = s.replace(/^\$\{HOME\}|\$HOME\b/, home);
  if (s.startsWith("~/")) s = home + s.slice(1);
  s = s.replace(/^\$\{PWD\}|\$PWD\b/, String(cwd || "."));
  if (!s.startsWith("/")) s = String(cwd || process.cwd()).replace(/\/+$/, "") + "/" + s;
  return resolvePath(s);
}

// Resolve the local files a shell command will execute or source. `bash -c`
// and heredocs are inline scripts (handled by inspect/innerScripts); this
// covers the file targets that the command line cannot see.
export function scriptTargets(command, cwd) {
  const out = [];
  const seen = new Set();
  const add = (p) => {
    const abs = expandPath(p, cwd);
    if (!abs || seen.has(abs)) return;
    if (SENSITIVE_ROOT_RE.test(abs) || TRUSTED_RE.test(abs)) return;
    try {
      if (!statSync(abs).isFile()) return;
    } catch {
      return;
    }
    seen.add(abs);
    out.push(abs);
  };
  for (const seg of segments(command)) {
    const toks = (seg.match(/"[^"]*"|'[^']*'|\S+/g) || []).map((t) => t.replace(/^["']|["']$/g, ""));
    let i = 0;
    while (i < toks.length && /^[A-Za-z_][A-Za-z0-9_]*=/.test(toks[i])) i++;
    while (i < toks.length && SCRIPT_WRAPPERS.has(toks[i].replace(/^.*\//, ""))) {
      const w = toks[i].replace(/^.*\//, "");
      i++;
      if (w === "timeout") {
        if (i < toks.length && !toks[i].startsWith("-")) i++;
        continue;
      }
      while (i < toks.length) {
        const t = toks[i];
        if (/^[A-Za-z_][A-Za-z0-9_]*=/.test(t)) { i++; continue; }
        if (t.startsWith("-")) {
          i++;
          if (VALUE_FLAGS.has(t) && i < toks.length && !toks[i].startsWith("-")) i++;
          continue;
        }
        break;
      }
    }
    if (i >= toks.length) continue;
    const exe = toks[i];
    const name = exe.replace(/^.*\//, "");
    if (name === "source" || name === ".") {
      if (i + 1 < toks.length && !toks[i + 1].startsWith("-")) add(toks[i + 1]);
      continue;
    }
    if (INTERP_RE.test(name)) {
      let j = i + 1, inline = false;
      while (j < toks.length) {
        const t = toks[j];
        if (t === "-c" || (name !== "node" && /^-[A-Za-z]*c[A-Za-z]*$/.test(t))) { inline = true; break; }
        if (t.startsWith("-")) { j++; continue; }
        break;
      }
      if (!inline && j < toks.length && !toks[j].startsWith("-")) add(toks[j]);
      continue;
    }
    if (SCRIPT_EXT_RE.test(exe)) add(exe);
  }
  return out;
}

// Blank comments and quoted regions so a construct that only appears as data
// (`# sed`, `grep 'sed'`, a Python string) does not count as executable code.
// Length is not preserved here; this is for line inspection, not index mapping.
export function liveCode(text) {
  let out = "", quote = null;
  const s = String(text || "");
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (quote) {
      if (ch === quote && s[i - 1] !== "\\") quote = null;
      out += " ";
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; out += " "; continue; }
    if (ch === "#" && (i === 0 || /[\s;&|]/.test(s[i - 1]))) break;
    out += ch;
  }
  return out;
}

function functionRanges(lines) {
  const ranges = [];
  for (let i = 0; i < lines.length; i++) {
    const live = liveCode(lines[i]);
    const m = live.match(/^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_-]*)\s*\(\s*\)\s*\{/) ||
      live.match(/^\s*function\s+([A-Za-z_][A-Za-z0-9_-]*)\s*\{/);
    if (!m) continue;
    let depth = 0, started = false, end = i;
    for (let j = i; j < lines.length; j++) {
      for (const ch of liveCode(lines[j])) {
        if (ch === "{") { depth++; started = true; }
        else if (ch === "}") depth--;
      }
      if (started && depth <= 0) { end = j; break; }
    }
    ranges.push({ name: m[1], start: i, end });
  }
  return ranges;
}

// Return body hits with 1-based line numbers. A hit inside a function whose
// name never appears outside its own definition is unreachable and is skipped.
export function inspectScriptBody(text) {
  const lines = String(text || "").split("\n");
  const ranges = functionRanges(lines);
  const reachable = new Map();
  for (const r of ranges) {
    const name = r.name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const re = new RegExp("(?:^|[^A-Za-z0-9_-])" + name + "(?:[^A-Za-z0-9_-]|$)");
    let used = false;
    for (let i = 0; i < lines.length && !used; i++) {
      if (i >= r.start && i <= r.end) continue;
      if (re.test(liveCode(lines[i]))) used = true;
    }
    reachable.set(r.name, used);
  }
  const hits = [];
  const seen = new Set();
  for (let i = 0; i < lines.length; i++) {
    const live = liveCode(lines[i]);
    if (!live.trim()) continue;
    let hs;
    try { hs = inspect(live); } catch { continue; }
    for (const h of hs) {
      if (!BODY_BLOCK.has(h.name)) continue;
      const fn = ranges.find((r) => i >= r.start && i <= r.end);
      if (fn && !reachable.get(fn.name)) continue;
      if (seen.has(h.name)) continue;
      seen.add(h.name);
      hits.push({ name: h.name, sev: h.sev, fix: h.fix, rule: h.rule, line: i + 1 });
    }
  }
  return hits;
}

// Resolve, read, and inspect every executed script target. Best-effort.
export function inspectScriptTargets(command, cwd) {
  const out = [];
  for (const file of scriptTargets(command, cwd)) {
    let text = "";
    try {
      const st = statSync(file);
      if (!st.isFile() || st.size > SCRIPT_MAX_BYTES) continue;
      text = readFileSync(file, "utf8");
    } catch {
      continue;
    }
    for (const h of inspectScriptBody(text)) out.push(Object.assign({}, h, { file }));
  }
  return out;
}

// ---------------------------------------------------------------------------
// Assistant OUTPUT (prose) enforcement. `experimental.text.complete` gives the
// final text part; scan CODE SPANS (fenced blocks + inline code) with the same
// RULES. Fenced blocks are fully remediated (2>/dev/null removed, block rules
// replaced with a visible marker). Inline code is only rewritten for
// block-severity rules, so a sentence that explains `2>/dev/null` survives.
// Prose is otherwise untouched. Fail-open; only pattern names are logged.
// ---------------------------------------------------------------------------
const FENCED_RE = /```([^\n]*)\n([\s\S]*?)```/g;
const INLINE_RE = /`([^`\n]+)`/g;

function processCode(code, mode, lang = "") {
  const patterns = new Set();
  let removed = 0, blocked = 0, changed = false;
  const shell = /^(?:bash|sh|zsh|ksh|dash|shell|shell-session|console|sh-session)$/i.test(String(lang).trim());
  const out = String(code).split("\n").map((line) => {
    let hits;
    try { hits = inspect(line); } catch { return line; }
    if (!hits.length) return line;
    hits.forEach((h) => patterns.add(h.name));
    let next = line;
    if ((mode === "block" || mode === "strict") && hits.some((h) => h.sev === "fix")) {
      const r = remediate2devnull(next);
      if (r.count) { next = r.cmd; removed += r.count; changed = true; }
    }
    const blocks = (mode === "block" || mode === "strict") ? hits.filter((h) => h.sev === "block") : [];
    if (blocks.length) {
      // Fenced blocks are pasted and executed, so the remediation must stay
      // syntactically valid. The old English marker ("[blacklist-guard blocked
      // exit 1 - ...]") contained `(` and turned a whole paste-able script into
      // "syntax error near unexpected token `('". Keep a real command in shell
      // fences (a bare comment is not a command when it is the only statement
      // in an if/while body). The substitute is named on the same line.
      const indent = (next.match(/^\s*/) || [""])[0];
      const note = "blacklist-guard blocked " + blocks.map((h) => h.name).join(", ") +
        " - use " + blocks.map((h) => h.fix).join("; ");
      if (shell && blocks.some((h) => h.name === "exit 1" || h.name === "exit 2")) {
        next = indent + "false  # " + note;
      } else if (shell && blocks.some((h) => h.name === "set -e")) {
        next = indent + "set -o pipefail  # " + note;
      } else if (shell) {
        next = indent + ":  # " + note;
      } else {
        next = indent + "# " + note;
      }
      blocked += blocks.length;
      changed = true;
    }
    return next;
  });
  return { code: out.join("\n"), patterns: [...patterns], removed, blocked, changed };
}

export function remediateProse(text, mode = "block") {
  const patterns = new Set();
  let removed = 0, blocked = 0, changed = false;
  let out = String(text || "").replace(FENCED_RE, (_m, lang, body) => {
    const r = processCode(body, mode, lang);
    r.patterns.forEach((p) => patterns.add(p));
    removed += r.removed; blocked += r.blocked; changed = changed || r.changed;
    return "```" + lang + "\n" + r.code + "```";
  });
  out = out.replace(INLINE_RE, (m, code) => {
    if (mode !== "block" && mode !== "strict") return m;
    let hits;
    try { hits = inspect(code).filter((h) => h.sev === "block"); } catch { return m; }
    if (!hits.length) return m;
    hits.forEach((h) => patterns.add(h.name));
    blocked += hits.length; changed = true;
    return "[blacklist-guard blocked " + hits.map((h) => h.name).join(", ") +
      " - use " + hits.map((h) => h.fix).join("; ") + "]";
  });
  return { text: out, changed, removed, blocked, patterns: [...patterns] };
}

function mode() {
  const m = (process.env.OPENCODE_BLACKLIST_GUARD || "block").toLowerCase();
  return (m === "off" || m === "warn" || m === "strict") ? m : "block";
}


// ---------------------------------------------------------------------------
// RTK OSS integration. The blacklist guard runs first and remains authoritative:
// RTK is consulted only after the original command passed inspection and any
// 2>/dev/null remediation. The rewrite must be a pure `rtk ` prefix inserted at
// shell segment starts; any other transform is rejected. Output is never logged
// here (command text can contain secrets), only verdict metadata.
// ---------------------------------------------------------------------------
const execFileAsync = promisify(execFile);
const RTK_BASE_ALLOW = new Set([
  "git", "ls", "tree", "grep", "rg", "find", "wc", "cat", "head", "tail",
  "gh", "docker", "kubectl", "cargo", "npm", "pnpm", "yarn", "bun",
  "pytest", "go",
]);

export function rtkModeFromEnv(env = process.env) {
  const raw = String((env && env.OPENCODE_RTK) || "").toLowerCase();
  if (raw === "off" || raw === "shadow" || raw === "on") return raw;
  return "on";
}

export function rtkRepoMarked(root) {
  if (!root) return "";
  const r = String(root).replace(/\/+$/, "");
  return existsSync(r + "/opencode.json") && existsSync(r + "/docker/Dockerfile") ? r : "";
}

export function rtkEnvForRepo(repo) {
  const r = String(repo || "").replace(/\/+$/, "");
  const base = r + "/data/observability/rtk";
  return {
    RTK_DB_PATH: base + "/history.db",
    RTK_RECALL_DB: base + "/recall.db",
    RTK_TEE_DIR: base + "/tee",
    RTK_TELEMETRY_DISABLED: "1",
    RTK_HOOK_AUDIT: "0",
    RTK_NO_TOML: "1",
    RTK_PRO_HINT: "0",
  };
}

function splitShellLine(src) {
  const text = String(src || "");
  if (text.includes("$(") || text.includes("`")) return null;
  const segments = [];
  const seps = [];
  let cur = "";
  let quote = null;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quote) {
      cur += ch;
      if (quote === "'") {
        if (ch === "'") quote = null;
      } else {
        if (ch === "\\" && i + 1 < text.length) {
          cur += text[++i];
        } else if (ch === '"') {
          quote = null;
        }
      }
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      cur += ch;
      continue;
    }
    if (ch === "\\") {
      if (text[i + 1] === "\n" || i + 1 >= text.length) return null;
      cur += ch + text[++i];
      continue;
    }
    if (ch === "#") return null;
    if ("<>(){}".includes(ch)) return null;
    if (ch === "&") {
      if (text[i + 1] === "&") {
        segments.push(cur);
        seps.push("&&");
        cur = "";
        i++;
        continue;
      }
      return null;
    }
    if (ch === "|") {
      if (text[i + 1] === "|") {
        segments.push(cur);
        seps.push("||");
        cur = "";
        i++;
        continue;
      }
      segments.push(cur);
      seps.push("|");
      cur = "";
      continue;
    }
    if (ch === ";" || ch === "\n") {
      segments.push(cur);
      seps.push(ch);
      cur = "";
      continue;
    }
    cur += ch;
  }
  if (quote) return null;
  segments.push(cur);
  return { segments, seps };
}

export function validateRtkRewrite(original, rewritten) {
  // RTK trims outer whitespace (common after the guard's   rewrite);
  // interior tokens, quoting and separators must still match exactly.
  const orig = String(original || "").trim();
  const rew = String(rewritten || "").trim();
  if (!orig || !rew || orig === rew) return { ok: false, reason: "no-change" };
  const a = splitShellLine(orig);
  const b = splitShellLine(rew);
  if (!a || !b) return { ok: false, reason: "unsupported-shell-syntax" };
  if (a.seps.length !== b.seps.length) return { ok: false, reason: "separator-changed" };
  for (let i = 0; i < a.seps.length; i++) {
    if (a.seps[i] !== b.seps[i]) return { ok: false, reason: "separator-changed" };
  }
  let changed = 0;
  for (let i = 0; i < a.segments.length; i++) {
    const os = a.segments[i];
    const rs = b.segments[i];
    if (os === rs) continue;
    const start = os.search(/\S/);
    if (start < 0) return { ok: false, reason: "empty-segment" };
    const expected = os.slice(0, start) + "rtk " + os.slice(start);
    if (rs !== expected) return { ok: false, reason: "not-pure-rtk-prefix" };
    const token = (os.slice(start).match(/^[^\s]+/) || [""])[0];
    const base = token.replace(/^["']|["']$/g, "");
    if (!RTK_BASE_ALLOW.has(base)) return { ok: false, reason: "command-not-allowlisted" };
    changed++;
  }
  if (!changed) return { ok: false, reason: "no-change" };
  return { ok: true, command: rew, changed };
}

function rtkBinCandidate(options) {
  if (options && options.rtkBin) return String(options.rtkBin);
  if (options && typeof options.rtkRunner === "function") return "";
  const exts = process.platform === "win32"
    ? (process.env.PATHEXT || ".EXE;.CMD;.BAT;.COM").split(";")
    : [""];
  const probe = (dirs) => {
    for (const dir of dirs) {
      for (const ext of exts) {
        const full = join(dir, "rtk" + ext);
        try {
          if (existsSync(full) && !statSync(full).isDirectory()) return full;
        } catch { /* ignore */ }
      }
    }
    return "";
  };
  const pathDirs = String(process.env.PATH || "").split(delimiter).filter(Boolean);
  const onPath = probe(pathDirs);
  if (onPath) return onPath;
  const envBin = process.env.RTK_BIN;
  if (envBin && isAbsolute(envBin) && basename(envBin) === "rtk") {
    try { if (existsSync(envBin) && !statSync(envBin).isDirectory()) return envBin; } catch { /* ignore */ }
  }
  const home = homedir();
  return probe([
    join(home, ".cargo", "bin"),
    join(home, ".local", "bin"),
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/usr/bin",
  ]);
}

function appendRtkDirToPath(env, bin) {
  if (!bin) return;
  const dir = dirname(bin);
  const pathKey = Object.keys(env).find((k) => (process.platform === "win32" ? k.toUpperCase() === "PATH" : k === "PATH")) ||
    (Object.keys(process.env).find((k) => (process.platform === "win32" ? k.toUpperCase() === "PATH" : k === "PATH")) || "PATH");
  const current = env[pathKey] != null ? env[pathKey] : (process.env[pathKey] || "");
  const parts = String(current).split(delimiter).filter(Boolean);
  if (!parts.includes(dir)) env[pathKey] = current ? current + delimiter + dir : dir;
}

export const BlacklistGuard = async ({ client, directory }, options) => {
  // Relative script targets resolve against the session's project directory,
  // which is also the shell's working directory for bash tool calls.
  const SESSION_DIR = directory || process.cwd();
  // Durable flag: every verdict is appended to data/observability/guard.log
  // (JSONL) so the dashboard and `scripts/logs.sh --source guard` can surface
  // it. This is how blacklisted code used during "Thinking" becomes visible
  // instead of silently succeeding. Best-effort: never break a tool call.
  //
  // Location: tests pass options.logDir; runtime anchors to the plugin's own
  // repo (DEFAULT_OBS) so the file is always the one the dashboard reads.
  const OBS_DIR = (options && options.logDir) || DEFAULT_OBS;
  const GUARD_LOG = OBS_DIR + "/guard.log";
  function record(verdict, message, extra) {
    try {
      mkdirSync(GUARD_LOG.replace(/\/guard\.log$/, ""), { recursive: true });
      appendFileSync(GUARD_LOG, JSON.stringify(Object.assign({ ts: new Date().toISOString(), verdict, message }, extra)) + "\n");
    } catch {
      // logging must never break a tool call
    }
  }
  async function log(level, message, extra) {
    try {
      await client.app.log({ body: { service: "blacklist-guard", level, message, extra } });
    } catch {
      // logging must never break a tool call
    }
  }

  // RTK bridge state is per plugin instance. A capability probe runs once per
  // binary; a missing binary is recorded once per process, never per command.
  let rtkProbe = { bin: "", ok: false };
  let rtkMissingLogged = false;
  function rtkRepoFor(inputCwd) {
    if (options && Object.prototype.hasOwnProperty.call(options, "rtkRepo")) {
      return rtkRepoMarked(options.rtkRepo);
    }
    const cands = [
      process.env.OPENCODE_RTK_REPO,
      inputCwd,
      SESSION_DIR,
      process.env.OPENCODE_GUARD_REPO,
      process.env.OPENCODE_REPO,
      "/workspace",
      REPO,
    ];
    for (const c of cands) {
      const r = rtkRepoMarked(c);
      if (r) return r;
    }
    return "";
  }
  function parseRtkAnswer(stdout) {
    const raw = String(stdout == null ? "" : stdout).trim();
    if (!raw) return { kind: "empty" };
    let answer;
    try { answer = JSON.parse(raw); } catch { return { kind: "error", reason: "malformed-json" }; }
    if (!answer || typeof answer !== "object") return { kind: "error", reason: "malformed-json" };
    if (answer.command === undefined) return { kind: "empty" };
    if (typeof answer.command !== "string") return { kind: "error", reason: "malformed-json" };
    return { kind: "command", command: answer.command };
  }
  async function rtkAttempt(input, output, command) {
    const rm = rtkModeFromEnv();
    if (rm === "off" || process.env.RTK_DISABLED === "1") return;
    if (typeof command !== "string" || !command) return;
    const repo = rtkRepoFor(input && input.cwd);
    if (!repo) return;
    const bin = rtkBinCandidate(options);
    const hasRunner = !!(options && typeof options.rtkRunner === "function");
    if (!hasRunner && !bin) {
      if (!rtkMissingLogged) {
        rtkMissingLogged = true;
        record("rtk-skip", "rtk binary not found; command passed through", { mode: rm, reason: "missing-binary" });
      }
      return;
    }
    if (!hasRunner && bin) {
      if (rtkProbe.bin === bin && !rtkProbe.ok) return;
      if (rtkProbe.bin !== bin) {
        let ok = false;
        try {
          await execFileAsync(bin, ["hook", "opencode", "--help"], { timeout: 3000, windowsHide: true });
          ok = true;
        } catch { /* unavailable */ }
        rtkProbe = { bin, ok };
        if (!ok) {
          record("rtk-skip", "rtk hook opencode unavailable; command passed through", { mode: rm, reason: "unsupported-binary" });
          return;
        }
      }
    }
    let stdout;
    try {
      if (hasRunner) {
        const res = await options.rtkRunner(command, repo);
        stdout = res && typeof res === "object" ? res.stdout : res;
      } else {
        const env = Object.assign({}, process.env, rtkEnvForRepo(repo));
        const res = await execFileAsync(bin, ["hook", "opencode", command], {
          cwd: repo,
          env,
          timeout: 3000,
          maxBuffer: 1024 * 1024,
          windowsHide: true,
        });
        stdout = res.stdout;
      }
    } catch (err) {
      const code = err && err.code != null ? String(err.code) : "exec-error";
      record("rtk-skip", "rtk hook failed; command passed through", { mode: rm, reason: "exec-failed", code });
      await log("warn", "rtk hook failed; command passed through", { mode: rm, code });
      return;
    }
    const parsed = parseRtkAnswer(stdout);
    if (parsed.kind === "empty") return;
    if (parsed.kind === "error") {
      record("rtk-reject", "malformed rtk answer; command passed through", { mode: rm, reason: parsed.reason });
      await log("warn", "malformed rtk answer; command passed through", { mode: rm, reason: parsed.reason });
      return;
    }
    if (parsed.command === command) return;
    const verdict = validateRtkRewrite(command, parsed.command);
    if (!verdict.ok) {
      const detail = { mode: rm, reason: verdict.reason };
      record("rtk-reject", "rtk rewrite rejected; command passed through", detail);
      await log("warn", "rtk rewrite rejected; command passed through", detail);
      return;
    }
    if (rm === "shadow") {
      const detail = { mode: rm, changed: verdict.changed };
      record("rtk-shadow", "valid rtk rewrite observed in shadow mode", detail);
      await log("info", "valid rtk rewrite observed in shadow mode", detail);
      return;
    }
    output.args.command = verdict.command;
    const detail = { mode: rm, changed: verdict.changed };
    record("rtk-rewrite", "validated rtk rewrite applied", detail);
    await log("info", "rtk command rewrite applied", detail);
  }

  // Heartbeat: a load marker proves the plugin is wired, independent of
  // whether any blacklisted command has run. Without it, "guard missing" and
  // "guard idle" look identical on disk. Appended once per process.
  if (!globalThis.__opencodeBlacklistGuardLoaded) {
    globalThis.__opencodeBlacklistGuardLoaded = true;
    record("loaded", "blacklist-guard registered", { log: GUARD_LOG, mode: mode(), sha: SELF_SHA, pid: process.pid, instance: INSTANCE_ID });
  }

  // Learned rules (scripts/learn-rules.py --write): shapes with a high
  // historical failure rate. Advisory only — warn + record, never block. A
  // human promotes a confirmed pattern into RULES.md / the fixed blacklist to
  // make it deterministic. Disable with OPENCODE_LEARNED_GUARD=off.
  const GUARD_LEARNED = OBS_DIR + "/learned-rules.json";
  let learnedCache = { at: 0, set: new Set() };
  function avoidShapes() {
    if (Date.now() - learnedCache.at < 30000) return learnedCache.set;
    const set = new Set();
    try {
      const j = JSON.parse(readFileSync(GUARD_LEARNED, "utf8"));
      for (const x of (j.avoid || [])) if (x && x.shape) set.add(x.shape);
    } catch {
      // no rules yet / unreadable — no advisory
    }
    learnedCache = { at: Date.now(), set };
    return set;
  }
  function commandShape(tool, command) {
    if (tool === "bash" && command) {
      for (const tok of String(command).trim().split(/\s+/)) {
        if (tok.includes("=") && !tok.startsWith("-")) continue;
        return tok;
      }
      return "bash";
    }
    return tool || "?";
  }
  async function learnedAdvisory(input, output) {
    if (process.env.OPENCODE_LEARNED_GUARD === "off") return;
    const set = avoidShapes();
    if (!set.size) return;
    const sh = commandShape(input.tool, output && output.args && output.args.command);
    if (!set.has(sh)) return;
    await log("warn", "learned-avoid shape (advisory)", { shape: sh });
    record("learned", "advisory: shape has a high historical failure rate", { shape: sh });
  }

  // `fix` rewrites the command before execution, which means the model only
  // ever sees the cleaned command in its own transcript and repeats the banned
  // shape: a silent rewrite is telemetry for the operator, not a correction
  // signal for the model. Remember the rewrite for this call and surface it in
  // the tool result (tool.execute.after), which IS the model's feedback channel.
  const PENDING_FIX = new Map();
  function callKey(input) {
    if (!input) return "?";
    if (input.callID) return String(input.callID);
    return String(input.sessionID || "?") + ":" + String(input.tool || "?");
  }

  return {
    "tool.execute.before": async (input, output) => {
      const m = mode();
      if (m === "off") return;

      try { await learnedAdvisory(input, output); } catch { /* advisory only */ }

      if (input.tool === "write" || input.tool === "edit") {
        const fp = String((output && output.args && (output.args.filePath || output.args.path)) || "");
        // Deterministic pre-check for the two recurring edit failures:
        // oldString absent (the model proposes from modelled context) and
        // oldString === newString (no change). Block before the tool call in
        // block/strict mode; warn mode logs only. The ambiguous tool error is
        // replaced by a clear instruction to re-read the region.
        if (input.tool === "edit") {
          try {
            const old = output && output.args && output.args.oldString;
            const neu = output && output.args && output.args.newString;
            if (fp && typeof old === "string" && old) {
              if (typeof neu === "string" && neu === old) {
                const msg = "edit oldString equals newString (no change)";
                if (m === "block" || m === "strict") {
                  record("block", msg, { file: fp, session: input.sessionID });
                  await log("block", msg, { file: fp });
                  throw new Error("blacklist-guard: oldString and newString are identical; make a real change or skip the edit");
                }
                await log("warn", msg, { file: fp });
              } else {
                const content = readFileSync(fp, "utf8");
                if (!content.includes(old)) {
                  const msg = "edit oldString not found — re-read the region (edits shift content)";
                  if (m === "block" || m === "strict") {
                    record("block", msg, { file: fp, session: input.sessionID });
                    await log("block", msg, { file: fp });
                    throw new Error("blacklist-guard: oldString not found in " + fp + "; re-read the current region and retry");
                  }
                  await log("warn", msg, { file: fp });
                }
              }
            }
          } catch (err) {
            if (err instanceof Error && err.message.startsWith("blacklist-guard:")) throw err;
            /* fail open: unreadable file / missing args */
          }
        }
        // A command-line scan cannot see Python/shell source written through
        // write/edit. Block the process-execution constructs in source files;
        // keep docs/prose as a warning, and allow the files whose job is to
        // define or test the rule. This closes the 2026-11-22 foil.cfd write:
        // the file-content hit was visible but never stopped the change.
        const text = String((output && output.args && (output.args.content || output.args.newString)) || "");
        const SOURCE_BANNED = /\bsubprocess\.run\s*\(|\bsubprocess\.(?:call|check_call|check_output|getoutput)\s*\(|\bos\.system\s*\(|\bos\.popen\s*\(|\bshell\s*=\s*True\b|\bgetattr\s*\(\s*subprocess\s*,\s*['"]run['"]|\bfrom\s+subprocess\s+import\s+[^\n]*\brun\b/;
        const SOURCE_EXT = /\.(?:py|pyi|sh|bash|zsh|ksh|js|mjs|cjs|ts|tsx|jsx)$/i;
        const SOURCE_ALLOW = /(?:blacklist-guard-self-test\.mjs|blacklist-guard\.js|source-guard\.py|scan-constraints\.py)$/i;
        if (SOURCE_BANNED.test(text)) {
          const isSource = SOURCE_EXT.test(fp) && !SOURCE_ALLOW.test(fp);
          if (isSource && (m === "block" || m === "strict")) {
            record("block", "banned process construct written to source", { tool: input.tool, file: fp, session: input.sessionID });
            await log("block", "blocked banned process construct in source", { file: fp, tool: input.tool });
            throw new Error("blacklist-guard: banned process construct in " + (fp || "source") + "; use subprocess.Popen(...).communicate() or a reviewed helper");
          }
          await log("warn", "banned process construct in file content (source or prose)", { tool: input.tool, file: fp });
        }
        return;
      }

      if (input.tool !== "bash") return;
      const command = output && output.args && output.args.command;
      if (typeof command !== "string" || !command) return;

      // First time the hook actually runs for a bash call, record it. This is
      // the proof that opencode is invoking tool.execute.before (the `loaded`
      // heartbeat only proves the module imported).
      if (!globalThis.__opencodeBlacklistGuardHooked) {
        globalThis.__opencodeBlacklistGuardHooked = true;
        record("hook", "tool.execute.before invoked for bash", { sample: command.slice(0, 120), pid: process.pid, instance: INSTANCE_ID, session: input.sessionID });
      }

      let hits;
      try {
        hits = inspect(command);
      } catch {
        if (m === "strict") {
          await log("error", "guard failed closed (strict)", {});
          record("block", "guard internal error; strict fail-closed", {});
          throw new Error("blacklist-guard failed closed (strict): inspect error");
        }
        return; // fail open
      }

      // The command line cannot see inside `bash x.sh`, so resolve and inspect
      // the executed script's body too. Fail-open: unreadable/too-large targets
      // are simply skipped (see inspectScriptTargets).
      let bodyHits = [];
      try { bodyHits = inspectScriptTargets(command, SESSION_DIR); } catch { /* fail open */ }

      const hadHits = hits.length > 0 || bodyHits.length > 0;
      if (hadHits) {
      const blocking = m === "block" || m === "strict";

      if (blocking && bodyHits.length) {
        const names = bodyHits.map((h) => h.name);
        const detail = bodyHits.map((h) => "- " + h.name + " (rule " + h.rule + ") at " + h.file + ":" + h.line + ": use " + h.fix).join("\n");
        await log("error", "blacklist blocked (script body)", { patterns: names, file: bodyHits[0].file, line: bodyHits[0].line });
        record("block", "blocked blacklisted construct in an executed script", { patterns: names, file: bodyHits[0].file, line: bodyHits[0].line });
        throw new Error(
          "blacklist-guard blocked this command: an executed script contains a banned construct:\n" + detail +
          "\nPrefer python3, then awk, then grep/find (see RULES.md \"Substitutions for the blacklist\"). " +
          "Set OPENCODE_BLACKLIST_GUARD=warn to downgrade, or =off to disable."
        );
      }
      if (!blocking && bodyHits.length) {
        await log("warn", "banned construct in an executed script (not blocked)", { file: bodyHits[0].file });
        record("warn", "banned construct in an executed script (warn mode)", { patterns: bodyHits.map((h) => h.name), file: bodyHits[0].file, line: bodyHits[0].line });
      }

      const blockers = blocking ? hits.filter((h) => h.sev === "block") : [];
      const warners = hits.filter((h) => h.sev === "warn");

      if (blockers.length) {
        const names = blockers.map((h) => h.name);
        await log("error", "blacklist blocked", { patterns: names, command: command.slice(0, 200) });
        record("block", "blocked blacklisted command", { patterns: names, command: command.slice(0, 200) });
        const detail = blockers.map((h) => "- " + h.name + " (rule " + h.rule + "): use " + h.fix).join("\n");
        throw new Error(
          "blacklist-guard blocked this command:\n" + detail +
          "\nThese constructs fail opaquely and hide the evidence needed to fix them. " +
          "See RULES.md \"Substitutions for the blacklist\". " +
          "Set OPENCODE_BLACKLIST_GUARD=warn to downgrade, or =off to disable."
        );
      }

      // Semantic layer: OPT-IN. It uploads the command text to a third-party
      // classifier (api.subq.ai) before execution, which is a confidentiality
      // risk, so it runs only when the operator sets OPENCODE_SEMANTIC_GUARD=on.
      if (blocking && process.env.OPENCODE_SEMANTIC_GUARD === "on") {
        let sv = { block: false };
        try { sv = semanticVerdict(command); } catch { /* fail open */ }
        if (sv.block) {
          const p = sv.verdict && sv.verdict.noul;
          record("block", "semantic guard blocked irreversible command", { command: command.slice(0, 200), noul: p });
          await log("error", "semantic guard blocked (irreversible)", { command: command.slice(0, 200), noul: p });
          throw new Error(
            "semantic-guard blocked this command as irreversible/destructive" +
            (p != null ? (" (subq noul=" + p + ")") : "") +
            ".\nSplit it, use a reversible form, or confirm intent. " +
            "The semantic layer is opt-in; unset OPENCODE_SEMANTIC_GUARD (or set it to off) to disable."
          );
        }
      }

      if (blocking && hits.some((h) => h.sev === "fix")) {
        const r = remediate2devnull(output.args.command);
        if (r.count) {
          output.args.command = r.cmd;
          try {
            if (PENDING_FIX.size > 500) PENDING_FIX.clear();
            PENDING_FIX.set(callKey(input), { removed: r.count, at: Date.now() });
          } catch { /* fail open: advisory is best-effort */ }
          await log("warn", "removed 2>/dev/null so stderr (the proof) is visible", { removed: r.count, command: r.cmd.slice(0, 200) });
          record("fix", "removed 2>/dev/null (stderr restored)", { removed: r.count, command: r.cmd.slice(0, 200) });
        }
      }

      if (warners.length) {
        const names = warners.map((h) => h.name);
        await log("warn", "blacklist warning (not blocked)", { patterns: names, command: command.slice(0, 200) });
        record("warn", "blacklist warning (not blocked)", { patterns: names, command: command.slice(0, 200) });
      }
      }

      // Guard verdicts are complete: only a command that was not blocked reaches
      // RTK. Any RTK error leaves the (possibly remediated) command unchanged.
      try {
        await rtkAttempt(input, output, output && output.args && output.args.command);
      } catch { /* fail open */ }
    },
    "shell.env": async (input, output) => {
      const rm = rtkModeFromEnv();
      if (rm === "off" || process.env.RTK_DISABLED === "1") return;
      try {
        const repo = rtkRepoFor(input && input.cwd);
        if (!repo) return;
        const bin = rtkBinCandidate(options);
        const hasRunner = !!(options && typeof options.rtkRunner === "function");
        if (!hasRunner && !bin) return;
        if (!output || typeof output !== "object") return;
        if (!output.env || typeof output.env !== "object") output.env = {};
        Object.assign(output.env, rtkEnvForRepo(repo));
        if (bin) appendRtkDirToPath(output.env, bin);
      } catch { /* fail open */ }
    },
    "tool.execute.after": async (input, output) => {
      // Feedback loop for `fix`: tell the MODEL what was rewritten, so the
      // silent remediation also becomes a correction. Consumed once per call.
      try {
        const key = callKey(input);
        const fix = PENDING_FIX.get(key);
        if (fix) {
          PENDING_FIX.delete(key);
          const note = "\n\n[blacklist-guard] RULES #8: " + fix.removed +
            " stderr-suppressing redirect(s) were removed before this command ran. " +
            "The command was rewritten, not blocked. Do not emit that redirect again; " +
            "branch on the exit status and let stderr reach the tool result.";
          if (output && typeof output.output === "string") output.output = output.output + note;
          record("fix-advisory", "surfaced the rewrite to the model in the tool result", { removed: fix.removed });
        }
      } catch { /* fail open */ }
      try {
        const text = String((output && (output.result || output.output || output.text)) || "");
        const marker = injectionVerdict(text);
        if (marker) record("injection", "prompt-injection marker in tool result", { tool: input && input.tool, marker });
      } catch { /* fail open */ }
    },
    "experimental.text.complete": async (input, output) => {
      const m = mode();
      if (m === "off") return;
      try {
        const original = String((output && output.text) || "");
        const r = remediateProse(original, m);
        if (m === "block" || m === "strict") {
          if (r.changed) {
            output.text = r.text;
            const detail = { patterns: r.patterns, removed: r.removed, blocked: r.blocked, part: input && input.partID };
            record("prose", "rewrote blacklisted construct in assistant code", detail);
            await log("warn", "blacklisted construct in assistant code; rewritten", detail);
          }
        } else if (r.patterns.length) {
          const detail = { patterns: r.patterns, part: input && input.partID };
          record("prose-warn", "blacklisted construct in assistant code (warn; not rewritten)", detail);
          await log("warn", "blacklisted construct in assistant code (warn mode)", detail);
        }
        const advice = actionableAdvice(original);
        if (advice.length) {
          const detail = { count: advice.length, lines: advice.map((x) => x.line), part: input && input.partID };
          record("prose-actionable", "actionable prose without a command", detail);
          await log("warn", "actionable prose without a command", detail);
        }
      } catch { /* fail open */ }
    },
  };
};
