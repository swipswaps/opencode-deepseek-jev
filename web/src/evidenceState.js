// Pure Evidence URL/filter state. Kept dependency-free so the reducer can be
// unit-tested with plain Node and reused by the React views.

export const EVIDENCE_SORTS = ["count", "last_seen", "severity", "signature"];
export const EVIDENCE_SEVERITIES = ["all", "error", "warning"];

export const DEFAULT_EVIDENCE_STATE = {
  from: 0,
  to: 0,
  entity: "",
  cluster: "",
  incident: "",
  q: "",
  sev: "all",
  noise: false,
  sort: "count",
  dir: "desc",
  page: 0,
};

function intOr(value, fallback = 0, min = 0, max = Number.MAX_SAFE_INTEGER) {
  const n = Number(value);
  return Number.isFinite(n) ? Math.min(max, Math.max(min, Math.trunc(n))) : fallback;
}

function cleanText(value, max = 500) {
  return String(value == null ? "" : value).slice(0, max);
}

export function normalizeEvidenceState(input = {}) {
  let from = intOr(input.from, 0);
  let to = intOr(input.to, 0);
  if (from > 0 && to > 0 && to < from) [from, to] = [to, from];
  return {
    from,
    to,
    entity: cleanText(input.entity),
    cluster: cleanText(input.cluster, 80),
    incident: cleanText(input.incident, 120),
    q: cleanText(input.q),
    sev: EVIDENCE_SEVERITIES.includes(input.sev) ? input.sev : "all",
    noise: Boolean(input.noise || input.noise === "1" || input.noise === "true"),
    sort: EVIDENCE_SORTS.includes(input.sort) ? input.sort : "count",
    dir: input.dir === "asc" ? "asc" : "desc",
    page: intOr(input.page, 0),
  };
}

export function parseEvidenceHash(hash) {
  const raw = String(hash || "");
  const qIndex = raw.indexOf("?");
  const params = new URLSearchParams(qIndex >= 0 ? raw.slice(qIndex + 1) : "");
  return normalizeEvidenceState({
    from: params.get("from") || 0,
    to: params.get("to") || 0,
    entity: params.get("entity") || "",
    cluster: params.get("cluster") || "",
    incident: params.get("incident") || "",
    q: params.get("q") || "",
    sev: params.get("sev") || "all",
    noise: params.get("noise") === "1" || params.get("noise") === "true",
    sort: params.get("sort") || "count",
    dir: params.get("dir") || "desc",
    page: params.get("page") || 0,
  });
}

export function serializeEvidenceState(input) {
  const s = normalizeEvidenceState(input);
  const p = new URLSearchParams();
  if (s.from > 0) p.set("from", String(s.from));
  if (s.to > 0) p.set("to", String(s.to));
  if (s.entity) p.set("entity", s.entity);
  if (s.cluster) p.set("cluster", s.cluster);
  if (s.incident) p.set("incident", s.incident);
  if (s.q) p.set("q", s.q);
  if (s.sev !== "all") p.set("sev", s.sev);
  if (s.noise) p.set("noise", "1");
  if (s.sort !== "count" || s.dir !== "desc") {
    p.set("sort", s.sort);
    p.set("dir", s.dir);
  }
  if (s.page > 0) p.set("page", String(s.page));
  return p.toString();
}

export function clusterTimeRange(cluster) {
  const first = Date.parse(cluster?.first_seen || "");
  const last = Date.parse(cluster?.last_seen || "");
  return [Number.isFinite(first) ? first : 0, Number.isFinite(last) ? last : 0];
}

export function clusterOverlapsWindow(cluster, from = 0, to = 0) {
  if (!from && !to) return true;
  const [first, last] = clusterTimeRange(cluster);
  if (to > 0 && first > to) return false;
  if (from > 0 && last > 0 && last < from) return false;
  return true;
}

export function clusterMatches(cluster, state = {}) {
  const s = normalizeEvidenceState(state);
  if (cluster?.noise && !s.noise) return false;
  if (s.sev !== "all" && String(cluster?.severity || "").toLowerCase() !== s.sev) return false;
  if (s.entity && !(cluster?.entities || []).includes(s.entity)) return false;
  if (!clusterOverlapsWindow(cluster, s.from, s.to)) return false;
  const terms = s.q.toLowerCase().split(/\s+/).filter(Boolean);
  if (!terms.length) return true;
  const hay = [
    cluster?.signature || "",
    ...(cluster?.entities || []),
    ...(cluster?.sources || []),
    ...(cluster?.solutions || []).map((sol) => `${sol.title || ""} ${sol.root_cause || ""} ${sol.id || ""}`),
  ].join(" ").toLowerCase();
  return terms.every((t) => hay.includes(t));
}

function severityRank(cluster) {
  const sev = String(cluster?.severity || "").toLowerCase();
  if (sev === "error") return 0;
  if (sev === "warning") return 1;
  return 2;
}

export function compareClusters(a, b, sort = "count", dir = "desc") {
  const f = dir === "asc" ? 1 : -1;
  let cmp = 0;
  if (sort === "last_seen") {
    cmp = (Date.parse(a?.last_seen || "") || 0) - (Date.parse(b?.last_seen || "") || 0);
    cmp *= f;
  } else if (sort === "signature") {
    cmp = String(a?.signature || "").localeCompare(String(b?.signature || "")) * f;
  } else if (sort === "severity") {
    cmp = severityRank(a) - severityRank(b);
    if (dir !== "desc") cmp = -cmp;
  } else {
    cmp = ((Number(a?.count) || 0) - (Number(b?.count) || 0)) * f;
  }
  if (cmp) return cmp;
  return ((Number(b?.count) || 0) - (Number(a?.count) || 0));
}

export function sortClusters(rows, sort = "count", dir = "desc") {
  return [...(rows || [])].sort((a, b) => compareClusters(a, b, sort, dir));
}

function topEntries(map, n = 8) {
  return [...map.entries()].sort((a, b) => b[1] - a[1] || String(a[0]).localeCompare(String(b[0]))).slice(0, n);
}

export function facetCounts(rows = []) {
  const severity = new Map();
  const sources = new Map();
  const entities = new Map();
  let noise = 0;
  let withSolution = 0;
  let verifiedTop = 0;
  for (const c of rows || []) {
    const sev = String(c?.severity || "unknown").toLowerCase();
    severity.set(sev, (severity.get(sev) || 0) + 1);
    if (c?.noise) noise += 1;
    if ((c?.solutions || []).length) withSolution += 1;
    if (c?.solutions?.[0]?.verified) verifiedTop += 1;
    for (const s of c?.sources || []) sources.set(s, (sources.get(s) || 0) + 1);
    for (const e of c?.entities || []) entities.set(e, (entities.get(e) || 0) + 1);
  }
  return {
    severity: Object.fromEntries(severity),
    noise,
    withSolution,
    verifiedTop,
    sourcesTop: topEntries(sources),
    entitiesTop: topEntries(entities),
  };
}
