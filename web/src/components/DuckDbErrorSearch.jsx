import { useEffect, useMemo, useState } from "react";
import {
  Alert,
  Box,
  Button,
  ButtonBase,
  Card,
  CardContent,
  Chip,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { copyText, dateStr, fmtInt } from "../lib.js";

function shortText(text, n = 120) {
  const s = String(text || "");
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

export default function DuckDbErrorSearch() {
  const [index, setIndex] = useState(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState("");

  useEffect(() => {
    let stop = false;
    const load = async () => {
      try {
        const res = await fetch("/api/incidents", { cache: "no-store" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = await res.json();
        if (!stop) { setIndex(json); setError(""); }
      } catch (e) {
        if (!stop) setError(String(e?.message || e));
      }
    };
    load();
    return () => { stop = true; };
  }, []);

  const actionable = useMemo(() => (Array.isArray(index?.clusters) ? index.clusters : []).filter((c) => !c.noise), [index]);
  const terms = useMemo(() => query.toLowerCase().split(/\s+/).filter(Boolean), [query]);
  const filtered = useMemo(() => actionable.filter((c) => {
    if (!terms.length) return true;
    const hay = [c.signature, ...(c.entities || []), ...(c.solutions || []).map((s) => `${s.title} ${s.root_cause} ${s.id}`)].join(" ").toLowerCase();
    return terms.every((t) => hay.includes(t));
  }), [actionable, terms]);
  const selected = filtered.find((c) => c.signature_hash === selectedId) || filtered[0] || null;
  const indexUnavailable = Boolean(index && (index.ok === false || index.available === false || !Array.isArray(index.clusters)));

  return (
    <Card variant="outlined" sx={{ mb: 2, borderColor: "primary.main" }} id="duckdb-error-search">
      <CardContent>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1} sx={{ mb: 0.75 }}>
          <Box>
            <Typography component="h2" variant="h6">Log error search &amp; fixes (DuckDB)</Typography>
            <Typography variant="body2" color="text.secondary">
              Deduplicated log/database errors matched to verified runbooks or proposed fixes; searches logs on this host, never executes commands.
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
            {indexUnavailable ? (
              <Chip size="small" color="warning" variant="outlined" label="index unavailable" />
            ) : (
              <>
                <Chip size="small" variant="outlined" label={`${fmtInt(index?.stats?.actionable_clusters || actionable.length)} error signatures`} />
                <Chip size="small" variant="outlined" label={`${fmtInt(index?.stats?.total_occurrences || 0)} occurrences`} />
                <Chip size="small" variant="outlined" label={`${index?.engine?.name || "DuckDB"} ${index?.engine?.version || ""}`} />
              </>
            )}
          </Stack>
        </Stack>
        {error && !index && <Alert severity="warning" sx={{ mt: 1 }}>Error index unavailable: {error}</Alert>}
        {!index && !error && <Typography variant="body2" color="text.secondary">Loading DuckDB log index…</Typography>}
        {indexUnavailable && (
          <Alert severity="warning" sx={{ mt: 1 }}>
            Incident evidence index is unavailable: <code>data/observability/error-index.json</code> is missing or unreadable.
            Rebuild it with <code>python3 scripts/maintenance/collect-error-evidence.py --build</code> and
            {" "}<code>node scripts/maintenance/duckdb-error-index.mjs --build</code>.
          </Alert>
        )}
        {index && !indexUnavailable && (
          <>
            <TextField
              size="small"
              type="search"
              fullWidth
              label="Search logs database errors and fixes"
              placeholder="Try: duckdns, btrfs, sbdc, docker, wifi, remount, earlyoom"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              sx={{ mt: 0.5 }}
            />
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5, mb: 1 }}>
              {fmtInt(filtered.length)} of {fmtInt(actionable.length)} actionable signatures match
              {" "}· provenance: DuckDB-WASM ETL over journal, kernel capture, syswatch.db, lifecycle.db, system.json and solutions.json
            </Typography>
            <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", lg: "minmax(0, 0.95fr) minmax(0, 1.05fr)" }, gap: 1.5 }}>
              <Box sx={{ maxHeight: 300, overflow: "auto", pr: 0.5 }}>
                {filtered.length === 0 && (
                  query.trim()
                    ? <Alert severity="info">No log/database errors match “{query}”. Try a broader token.</Alert>
                    : <Alert severity="info">No log/database errors in the current index.</Alert>
                )}
                {filtered.slice(0, 20).map((c) => {
                  const isSel = selected?.signature_hash === c.signature_hash;
                  return (
                    <ButtonBase
                      key={c.signature_hash}
                      onClick={() => setSelectedId(c.signature_hash)}
                      sx={{
                        display: "block", width: "100%", textAlign: "left", p: 1, mb: 0.75, borderRadius: 1,
                        border: "1px solid", borderColor: isSel ? "primary.main" : "divider",
                        bgcolor: isSel ? "action.selected" : "transparent",
                      }}
                    >
                      <Stack direction="row" spacing={0.75} alignItems="center" sx={{ flexWrap: "wrap", mb: 0.25 }}>
                        <Chip size="small" color={c.severity === "error" ? "error" : "warning"} variant="outlined"
                          label={`${fmtInt(c.count)}×`} sx={{ height: 20, fontSize: 11 }} />
                        <Typography variant="caption" color="text.secondary">
                          {dateStr(Date.parse(c.last_seen))} · {c.entities?.join(", ") || "unmapped"}
                        </Typography>
                        {c.solutions?.[0] && (
                          <Chip size="small" color={c.solutions[0].verified ? "success" : "warning"} variant="outlined"
                            label={c.solutions[0].verified ? "verified fix" : "proposed fix"} sx={{ height: 20, fontSize: 11 }} />
                        )}
                      </Stack>
                      <Typography variant="body2" sx={{ fontFamily: "monospace", wordBreak: "break-word" }}>
                        {shortText(c.signature, 150)}
                      </Typography>
                    </ButtonBase>
                  );
                })}
              </Box>
              <Box sx={{ minWidth: 0 }}>
                {!selected && <Typography variant="body2" color="text.secondary">Select a signature to inspect matched fixes.</Typography>}
                {selected && (
                  <>
                    <Typography variant="caption" color="text.secondary" component="div" sx={{ fontFamily: "monospace", wordBreak: "break-word" }}>
                      {shortText(selected.signature, 220)}
                    </Typography>
                    {(selected.solutions || []).length === 0 && (
                      <Alert severity="info" sx={{ mt: 0.75 }}>
                        No matched solution above threshold. Use the full Incident Evidence view to trace entities and timeline.
                      </Alert>
                    )}
                    {(selected.solutions || []).slice(0, 2).map((s) => (
                      <Box key={s.id} sx={{ mt: 0.75, p: 1, borderRadius: 1, border: "1px solid", borderColor: "divider" }}>
                        <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center", mb: 0.25 }}>
                          <Chip size="small" color={s.verified ? "success" : "warning"} variant="outlined"
                            label={s.verified ? "verified runbook" : "proposed"} sx={{ height: 20, fontSize: 11 }} />
                          <Typography variant="body2" sx={{ fontWeight: 700 }}>{s.title}</Typography>
                          <Chip size="small" variant="outlined" label={`score ${s.score}`} sx={{ height: 20, fontSize: 11 }} />
                        </Stack>
                        <Typography variant="caption" color="text.secondary" component="div">{s.root_cause}</Typography>
                        {(s.steps || []).length > 0 && (
                          <>
                            <Box component="pre" sx={{ m: 0, mt: 0.5, p: 0.75, borderRadius: 1, bgcolor: "action.hover", fontFamily: "monospace", fontSize: 11, whiteSpace: "pre-wrap", wordBreak: "break-word", maxHeight: 110, overflow: "auto" }}>
                              {(s.steps || []).join("\n")}
                            </Box>
                            <Stack direction="row" spacing={0.75} sx={{ mt: 0.5, alignItems: "center", flexWrap: "wrap" }}>
                              <Button size="small" variant="outlined" onClick={() => copyText((s.steps || []).join("\n"))}>Copy steps</Button>
                              <Typography variant="caption" color="text.secondary">source: {s.source}</Typography>
                            </Stack>
                          </>
                        )}
                      </Box>
                    ))}
                  </>
                )}
              </Box>
            </Box>
            <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1, flexWrap: "wrap" }}>
              <Button size="small" variant="outlined" component="a" href="/app/#evidence">Open full Incident Evidence graph &amp; timeline</Button>
              <Typography variant="caption" color="text.secondary" sx={{ alignSelf: "center" }}>
                Verified vs proposed labels are intentionally explicit; review before running any command.
              </Typography>
            </Stack>
          </>
        )}
      </CardContent>
    </Card>
  );
}
