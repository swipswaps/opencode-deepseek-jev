import assert from "node:assert/strict";
import test from "node:test";
import {
  clusterMatches,
  clusterOverlapsWindow,
  facetCounts,
  normalizeEvidenceState,
  parseEvidenceHash,
  serializeEvidenceState,
  sortClusters,
} from "./evidenceState.js";

const sample = {
  signature_hash: "abc",
  signature: "btrfs remount failed on sdb",
  count: 12,
  severity: "error",
  noise: false,
  first_seen: "2026-12-24T10:00:00Z",
  last_seen: "2026-12-24T12:00:00Z",
  entities: ["sdb", "btrfs"],
  sources: ["journal.boot0"],
  solutions: [{ id: "fix-1", title: "Remount readonly", root_cause: "device gone", verified: true }],
};

test("parse + serialize round-trips and omits defaults", () => {
  const parsed = parseEvidenceHash("#evidence?from=100&to=200&entity=sdb&cluster=abc&q=btrfs&sev=error&noise=1&sort=last_seen&dir=asc&page=2");
  assert.deepEqual(parsed, {
    from: 100,
    to: 200,
    entity: "sdb",
    cluster: "abc",
    incident: "",
    q: "btrfs",
    sev: "error",
    noise: true,
    sort: "last_seen",
    dir: "asc",
    page: 2,
  });
  assert.equal(serializeEvidenceState(parsed), "from=100&to=200&entity=sdb&cluster=abc&q=btrfs&sev=error&noise=1&sort=last_seen&dir=asc&page=2");
  assert.equal(serializeEvidenceState(normalizeEvidenceState({})), "");
});

test("normalize clamps bad values and swaps inverted windows", () => {
  const s = normalizeEvidenceState({ from: 500, to: 100, sev: "nope", sort: "nope", page: -2 });
  assert.equal(s.from, 100);
  assert.equal(s.to, 500);
  assert.equal(s.sev, "all");
  assert.equal(s.sort, "count");
  assert.equal(s.page, 0);
});

test("cluster matching covers noise, severity, entity, text, and window", () => {
  assert.equal(clusterMatches(sample, {}), true);
  assert.equal(clusterMatches({ ...sample, noise: true }, {}), false);
  assert.equal(clusterMatches(sample, { sev: "warning" }), false);
  assert.equal(clusterMatches(sample, { entity: "sdb" }), true);
  assert.equal(clusterMatches(sample, { entity: "wifi" }), false);
  assert.equal(clusterMatches(sample, { q: "btrfs remount" }), true);
  assert.equal(clusterMatches(sample, { q: "btrfs missing" }), false);
  const noon = Date.parse("2026-12-24T13:00:00Z");
  assert.equal(clusterOverlapsWindow(sample, noon, noon + 1000), false);
  assert.equal(clusterMatches(sample, { from: noon, to: noon + 1000 }), false);
});

test("sorting and facets are deterministic", () => {
  const rows = [
    { ...sample, signature_hash: "b", count: 2, severity: "warning" },
    { ...sample, signature_hash: "a", count: 20, severity: "error" },
  ];
  assert.deepEqual(sortClusters(rows, "count", "desc").map((r) => r.signature_hash), ["a", "b"]);
  assert.deepEqual(sortClusters(rows, "severity", "desc").map((r) => r.signature_hash), ["a", "b"]);
  const facets = facetCounts(rows);
  assert.equal(facets.severity.error, 1);
  assert.equal(facets.verifiedTop, 2);
  assert.deepEqual(facets.entitiesTop[0], ["btrfs", 2]);
});
