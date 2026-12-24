// dashboard-http.mjs — response compression + ETag helpers for dashboard.mjs.
//
// Pure Node built-ins only (node:crypto, node:zlib). Imported by
// dashboard.mjs for JSON/text responses; run directly for the offline
// self-test: node scripts/dashboard-http.mjs --self-test

import { createHash } from "node:crypto";
import { brotliCompressSync, brotliDecompressSync, gzipSync, gunzipSync } from "node:zlib";
import { pathToFileURL } from "node:url";

export const COMPRESS_MIN_BYTES = 1024;

const compressCache = new Map();
const COMPRESS_CACHE_MAX = 24;

export function etagForBody(body) {
  const buf = Buffer.isBuffer(body) ? body : Buffer.from(String(body ?? ""), "utf8");
  return '"' + createHash("sha256").update(buf).digest("hex").slice(0, 32) + '"';
}

export function parseAcceptEncoding(header) {
  if (!header) return null;
  const tokens = new Map();
  for (const part of String(header).split(",")) {
    const [name, ...rest] = part.trim().split(";");
    const token = name.trim().toLowerCase();
    if (!token) continue;
    let q = 1;
    for (const p of rest) {
      const m = /^\s*q\s*=\s*([0-9.]+)\s*$/.exec(p);
      if (m) q = Number(m[1]);
    }
    tokens.set(token, q);
  }
  if ((tokens.get("br") ?? 0) > 0) return "br";
  if ((tokens.get("gzip") ?? 0) > 0) return "gzip";
  return null;
}

export function compressBuffer(body, encoding) {
  const key = encoding + ":" + etagForBody(body);
  const hit = compressCache.get(key);
  if (hit) return hit;
  const buf = Buffer.isBuffer(body) ? body : Buffer.from(String(body ?? ""), "utf8");
  const out = encoding === "br" ? brotliCompressSync(buf) : gzipSync(buf, { level: 6 });
  if (compressCache.size >= COMPRESS_CACHE_MAX) compressCache.clear();
  compressCache.set(key, out);
  return out;
}

export function isNotModified(ifNoneMatch, etag) {
  if (!ifNoneMatch || !etag) return false;
  const value = String(ifNoneMatch).trim();
  if (value === "*") return true;
  const norm = (t) => t.trim().replace(/^W\//, "");
  const wanted = norm(etag);
  return value.split(",").some((t) => norm(t) === wanted);
}

export function compressibleEncoding({ contentType, bodyLength, acceptEncoding }) {
  const type = String(contentType || "").toLowerCase();
  if (!type.startsWith("application/json") && !type.startsWith("text/")) return null;
  if (type.startsWith("text/event-stream")) return null;
  if (Number(bodyLength || 0) < COMPRESS_MIN_BYTES) return null;
  return parseAcceptEncoding(acceptEncoding);
}

function selfTest() {
  const big = JSON.stringify({ data: "x".repeat(4096), n: 728 });
  const etag = etagForBody(big);
  const asserts = [];
  const check = (name, ok) => asserts.push([name, Boolean(ok)]);
  check("etag stable", etagForBody(big) === etag && etag.startsWith('"'));
  check("etag differs", etagForBody(big + " ") !== etag);
  check("notModified exact", isNotModified(etag, etag));
  check("notModified weak", isNotModified("W/" + etag, etag));
  check("notModified list", isNotModified('"nope", ' + etag, etag));
  check("notModified star", isNotModified("*", etag));
  check("notModified miss", !isNotModified('"other"', etag));
  check("ae br preferred", parseAcceptEncoding("gzip, deflate, br") === "br");
  check("ae gzip", parseAcceptEncoding("gzip") === "gzip");
  check("ae br q0 falls back", parseAcceptEncoding("br;q=0, gzip;q=0.5") === "gzip");
  check("ae none", parseAcceptEncoding("identity") === null);
  check("gzip roundtrip", gunzipSync(compressBuffer(big, "gzip")).toString("utf8") === big);
  check("br roundtrip", brotliDecompressSync(compressBuffer(big, "br")).toString("utf8") === big);
  check("small not compressible", compressibleEncoding({ contentType: "application/json", bodyLength: 10, acceptEncoding: "gzip" }) === null);
  check("sse not compressible", compressibleEncoding({ contentType: "text/event-stream", bodyLength: 99999, acceptEncoding: "gzip" }) === null);
  check("json compressible", compressibleEncoding({ contentType: "application/json", bodyLength: 99999, acceptEncoding: "gzip" }) === "gzip");
  const failed = asserts.filter(([, ok]) => !ok);
  for (const [name, ok] of asserts) console.log((ok ? "ok" : "FAIL") + " " + name);
  console.log("result: " + (failed.length ? "FAIL (" + failed.map(([n]) => n).join(", ") + ")" : "PASS"));
  return failed.length ? 1 : 0;
}

const isMain = process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href;
if (isMain) {
  if (process.argv.includes("--self-test")) process.exit(selfTest());
  console.log("usage: node scripts/dashboard-http.mjs --self-test");
  process.exit(2);
}
