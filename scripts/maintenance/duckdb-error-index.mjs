#!/usr/bin/env node
// duckdb-error-index.mjs — offline DuckDB-WASM error dedup + solution similarity index.
// Native DuckDB wheels crash with SIGILL on this older CPU (no required SIMD), so
// this uses DuckDB-WASM's Node blocking build (WebAssembly) as an offline ETL engine.
// Usage: node scripts/maintenance/duckdb-error-index.mjs --build
//        node scripts/maintenance/duckdb-error-index.mjs --search "btrfs sdb error"
import { createRequire } from 'node:module';
import { readFileSync, writeFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(__dirname, '../..');
const OBS = resolve(REPO, 'data/observability');
const KNOWLEDGE = resolve(REPO, 'scripts/maintenance/incident-knowledge.json');
const RAW_PATH = resolve(OBS, 'error-raw.json');
const INDEX_PATH = resolve(OBS, 'error-index.json');
const SOLUTIONS_PATH = resolve(OBS, 'solutions.json');
const DUCKDB_DIST = process.env.WS24_DUCKDB_DIST || '/mnt/nvme/ws24-tools/duckdb-wasm/node_modules/@duckdb/duckdb-wasm/dist';

function readJson(path, fallback) {
  try { return JSON.parse(readFileSync(path, 'utf8')); } catch { return fallback; }
}

function plain(v) {
  if (typeof v === 'bigint') return Number(v);
  if (Array.isArray(v)) return v.map(plain);
  if (v && typeof v === 'object') {
    const out = {};
    for (const [k, x] of Object.entries(v)) out[k] = plain(x);
    return out;
  }
  return v;
}

function rows(conn, sql) {
  const table = conn.query(sql);
  return plain(table.toArray().map((r) => r.toJSON()));
}

async function openDuckDB() {
  const require = createRequire(import.meta.url);
  const duckdb = require(resolve(DUCKDB_DIST, 'duckdb-node-blocking.cjs'));
  const bundles = {
    mvp: { mainModule: resolve(DUCKDB_DIST, 'duckdb-mvp.wasm'), mainWorker: resolve(DUCKDB_DIST, 'duckdb-node-mvp.worker.cjs') },
    eh: { mainModule: resolve(DUCKDB_DIST, 'duckdb-eh.wasm'), mainWorker: resolve(DUCKDB_DIST, 'duckdb-node-eh.worker.cjs') },
  };
  const db = await duckdb.createDuckDB(bundles, new duckdb.ConsoleLogger(), duckdb.NODE_RUNTIME);
  await db.instantiate();
  const conn = await db.connect();
  return { db, conn, duckdb };
}

function entityFor(text, entities) {
  const low = String(text || '').toLowerCase();
  let best = 'unmapped';
  for (const ent of entities) {
    const words = [ent.id, ent.label, ...(ent.detail || '').split(/[^A-Za-z0-9_@./-]+/)].filter((w) => w && w.length > 2);
    const hit = words.filter((w) => low.includes(String(w).toLowerCase())).length;
    if (hit > 0 && (best === 'unmapped' || hit > best.hit)) best = { id: ent.id, hit };
  }
  return typeof best === 'string' ? best : best.id;
}

function tokenSet(text) {
  return new Set(String(text || '').toLowerCase().split(/[^a-z0-9_@./-]+/).filter((x) => x.length > 2));
}

function tokenOverlap(a, b) {
  const A = tokenSet(a), B = tokenSet(b);
  if (!A.size || !B.size) return 0;
  let hit = 0;
  for (const x of A) if (B.has(x)) hit++;
  return hit / Math.max(A.size, B.size);
}

async function build() {
  const raw = readJson(RAW_PATH, []);
  const knowledge = readJson(KNOWLEDGE, { entities: [], edges: [], solutions: [], incidents: [] });
  const sessionSolutions = readJson(SOLUTIONS_PATH, { issues: [] });
  const { db, conn, duckdb } = await openDuckDB();
  const version = db.getVersion();
  db.registerFileText('raw_errors.json', JSON.stringify(raw));
  conn.query("CREATE TABLE raw AS SELECT * FROM read_json_auto('raw_errors.json')");
  conn.query(`CREATE TABLE clusters AS
    SELECT signature_hash, signature,
      CAST(SUM(count) AS BIGINT) AS count,
      MIN(first_seen) AS first_seen, MAX(last_seen) AS last_seen,
      CASE WHEN BOOL_OR(severity = 'error') THEN 'error' ELSE ANY_VALUE(severity) END AS severity,
      STRING_AGG(DISTINCT source, ', ') AS sources,
      STRING_AGG(DISTINCT entity, ', ') AS entities,
      ANY_VALUE(example) AS example
    FROM raw GROUP BY signature_hash, signature ORDER BY count DESC`);
  conn.query(`CREATE TABLE similar_pairs AS
    SELECT a.signature_hash AS a, b.signature_hash AS b,
      jaro_winkler_similarity(lower(a.signature), lower(b.signature)) AS score
    FROM clusters a JOIN clusters b ON a.signature_hash < b.signature_hash
    WHERE jaro_winkler_similarity(lower(a.signature), lower(b.signature)) >= 0.66
    ORDER BY score DESC LIMIT 4000`);

  const solutions = knowledge.solutions.map((s) => ({ ...s, legacy: false }));
  (sessionSolutions.issues || []).forEach((issue, i) => {
    const steps = [...new Set((issue.fixes || []).map((f) => [f.tool, f.command].filter(Boolean).join(' ')).filter(Boolean))].slice(0, 4);
    solutions.push({
      id: `legacy-session-${i + 1}`,
      title: `Session error pattern: ${issue.signature}`,
      entities: [],
      keywords: String(issue.signature || '').split(/\s+/),
      root_cause: 'Observed in past session error/solution corpus; verify before applying.',
      verified: false,
      legacy: true,
      source: 'data/observability/solutions.json',
      steps,
    });
  });
  const solDuck = solutions.map((s) => ({
    id: s.id, title: s.title, verified: Boolean(s.verified), source: s.source,
    root_cause: s.root_cause || '', steps: (s.steps || []).join(' ; '),
    entities: (s.entities || []).join(','),
    search_text: [s.title, (s.keywords || []).join(' '), s.root_cause || '', (s.entities || []).join(' ')].join(' '),
  }));
  db.registerFileText('solutions.json', JSON.stringify(solDuck));
  conn.query("CREATE TABLE sols AS SELECT * FROM read_json_auto('solutions.json')");
  conn.query(`CREATE TABLE sol_matches AS
    WITH scored AS (
      SELECT c.signature_hash, c.signature, s.id AS solution_id,
             jaro_winkler_similarity(lower(c.signature), lower(s.search_text)) AS jw
      FROM clusters c CROSS JOIN sols s
    )
    SELECT * FROM (
      SELECT *, ROW_NUMBER() OVER (PARTITION BY signature_hash ORDER BY jw DESC) AS rn
      FROM scored
    ) WHERE rn <= 100`);

  const clusters = rows(conn, "SELECT * FROM clusters ORDER BY count DESC, signature ASC");
  const noiseRe = /existing logind session|pam_systemd\(sudo:session\)|clipboard_daemon|filter_IN_|martian source|ll header|kauditd_printk_skb|net_ratelimit|failed to check if \/run\/user/i;
  for (const cl of clusters) cl.noise = noiseRe.test(cl.signature || '');
  const pairRows = rows(conn, "SELECT a, b, score FROM similar_pairs ORDER BY a, score DESC");
  const matchRows = rows(conn, "SELECT signature_hash, solution_id, jw FROM sol_matches ORDER BY signature_hash, jw DESC");
  const clusterIds = new Set(clusters.map((c) => c.signature_hash));
  const similar = {};
  for (const p of pairRows) {
    if (!similar[p.a]) similar[p.a] = [];
    if (!similar[p.b]) similar[p.b] = [];
    if (similar[p.a].length < 5) similar[p.a].push({ id: p.b, score: Number(p.score.toFixed(3)) });
    if (similar[p.b].length < 4) similar[p.b].push({ id: p.a, score: Number(p.score.toFixed(3)) });
  }
  const solById = new Map(solutions.map((s) => [s.id, s]));
  const matchByHash = {};
  for (const m of matchRows) {
    if (!clusterIds.has(m.signature_hash)) continue;
    (matchByHash[m.signature_hash] ||= []).push(m);
  }
  for (const cl of clusters) {
    const candidates = cl.noise ? [] : (matchByHash[cl.signature_hash] || []).map((m) => {
      const sol = solById.get(m.solution_id);
      if (!sol) return null;
      const clEnts = String(cl.entities || '');
      const strong = (sol.entities || []).filter((e) => !String(e).startsWith('symptom-'));
      const symptom = (sol.entities || []).filter((e) => String(e).startsWith('symptom-'));
      const entScore = strong.some((e) => clEnts.includes(e)) ? 0.50 : (symptom.some((e) => clEnts.includes(e)) ? 0.05 : 0);
      const kwScore = tokenOverlap(cl.signature, (sol.keywords || []).join(' '));
      const text = [sol.title, (sol.keywords || []).join(' '), sol.root_cause || ''].join(' ').toLowerCase();
      let subScore = 0;
      for (const w of tokenSet(cl.signature)) if (w.length > 4 && text.includes(w)) subScore += 1;
      subScore = Math.min(1, subScore / 4);
      const score = Math.min(1, Number(m.jw || 0) * 0.12 + kwScore * 0.38 + entScore + subScore * 0.18);
      return { id: sol.id, title: sol.title, score: Number(score.toFixed(3)), verified: Boolean(sol.verified),
        legacy: Boolean(sol.legacy), source: sol.source, root_cause: sol.root_cause || '',
        steps: sol.steps || [], entities: sol.entities || [] };
    }).filter(Boolean).filter((x) => x.verified || !x.legacy ? x.score >= 0.38 : (x.legacy && x.score >= 0.70 && Number((matchByHash[cl.signature_hash] || []).find((m) => m.solution_id === x.id)?.jw || 0) >= 0.80))
      .sort((a, b) => b.score - a.score).slice(0, 3);
    cl.similar = similar[cl.signature_hash] || [];
    cl.solutions = candidates;
    cl.sources = String(cl.sources || '').split(',').map((x) => x.trim()).filter(Boolean);
    cl.entities = String(cl.entities || '').split(',').map((x) => x.trim()).filter(Boolean);
  }
  const countByEntity = {};
  for (const ent of knowledge.entities || []) {
    let total = 0, hits = [];
    for (const cl of clusters) {
      if (cl.entities.includes(ent.id)) { total += Number(cl.count); hits.push(cl.signature_hash); }
    }
    countByEntity[ent.id] = { clusters: hits.length, occurrences: total, top_cluster: hits[0] || null };
  }
  const graph = {
    nodes: (knowledge.entities || []).map((e) => ({ ...e, ...(countByEntity[e.id] || {}) })),
    edges: knowledge.edges || [],
  };
  const sources = {};
  for (const c of clusters) for (const s of c.sources) sources[s] = (sources[s] || 0) + 1;
  const index = {
    ok: true,
    generated_at: new Date().toISOString(),
    engine: { name: 'DuckDB-WASM', version, role: 'offline ETL/similarity index', native_note: 'native DuckDB wheels SIGILL on this CPU; WASM used' },
    stats: { raw_records: raw.length, total_occurrences: raw.reduce((a, r) => a + Number(r.count || 0), 0),
      clusters: clusters.length, actionable_clusters: clusters.filter((c) => !c.noise).length,
      noise_clusters: clusters.filter((c) => c.noise).length,
      solutions: solutions.length, sources, similar_pairs: pairRows.length },
    clusters, solutions, graph, incidents: knowledge.incidents || [],
  };
  writeFileSync(INDEX_PATH, JSON.stringify(index, null, 1));
  await conn.close();
  console.log(JSON.stringify({ ok: true, engine: index.engine, stats: index.stats, path: INDEX_PATH }, null, 2));
}

async function search(query) {
  const idx = readJson(INDEX_PATH, null);
  if (!idx) { console.error('error-index.json missing; run --build first'); process.exitCode = 2; return; }
  const { db, conn } = await openDuckDB();
  db.registerFileText('clusters.json', JSON.stringify(idx.clusters.map((c) => ({ signature: c.signature, signature_hash: c.signature_hash, count: c.count, entities: (c.entities || []).join(','), solutions: (c.solutions || []).map((s) => s.title).join(' | ') }))));
  db.registerFileText('solutions.json', JSON.stringify(idx.solutions));
  conn.query("CREATE TABLE c AS SELECT * FROM read_json_auto('clusters.json')");
  conn.query("CREATE TABLE s AS SELECT * FROM read_json_auto('solutions.json')");
  const q = String(query || '').replace(/'/g, "''");
  const cr = rows(conn, `SELECT signature_hash, signature, count, entities, solutions, jaro_winkler_similarity(lower(signature), lower('${q}')) AS score
    FROM c ORDER BY score DESC LIMIT 12`);
  const sr = rows(conn, `SELECT id, title, verified, legacy, source, steps, jaro_winkler_similarity(lower(title || ' ' || root_cause), lower('${q}')) AS score
    FROM s ORDER BY score DESC LIMIT 8`);
  console.log(JSON.stringify({ query, clusters: cr, solutions: sr }, null, 2));
  await conn.close();
}

const action = process.argv[2] || '';
if (action === '--build') await build();
else if (action === '--search') await search(process.argv.slice(3).join(' '));
else { console.error('usage: duckdb-error-index.mjs --build | --search "text"'); process.exitCode = 2; }
