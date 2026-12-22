import { useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Divider,
  Stack,
  Typography,
} from "@mui/material";
import { useTheme } from "@mui/material/styles";
import { fetchJSON } from "../lib.js";

function ageLabel(iso) {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "";
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

function fmtTime(value) {
  if (!value) return "—";
  try {
    return new Date(String(value).replace(" ", "T")).toLocaleString(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    });
  } catch {
    return String(value);
  }
}

function fmtBytes(bytes) {
  if (typeof bytes !== "number" || !Number.isFinite(bytes)) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1048576).toFixed(2)} MB`;
}

function StatusBar({ success, error, waiting, running, other }) {
  const theme = useTheme();
  const total = Math.max(1, (success || 0) + (error || 0) + (waiting || 0) + (running || 0) + (other || 0));
  const parts = [
    ["success", success || 0, theme.palette.success.main],
    ["error", error || 0, theme.palette.error.main],
    ["waiting", waiting || 0, theme.palette.warning.main],
    ["running", running || 0, theme.palette.secondary.main],
    ["other", other || 0, theme.palette.text.secondary],
  ];
  return (
    <Box>
      <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap", mb: 0.75 }}>
        {parts.map(([label, value, color]) => (
          <Chip key={label} size="small" variant="outlined"
            label={`${label} ${value}`} sx={{ borderColor: color, color }} />
        ))}
      </Stack>
      <Box sx={{ display: "flex", height: 10, borderRadius: 1, overflow: "hidden", bgcolor: "action.hover" }}>
        {parts.map(([label, value, color]) => value > 0 ? (
          <Box key={label} title={`${label}: ${value}`}
            sx={{ width: `${(value / total) * 100}%`, bgcolor: color }} />
        ) : null)}
      </Box>
    </Box>
  );
}

export default function N8n() {
  const [doc, setDoc] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const next = await fetchJSON("/api/n8n", 9000);
        if (alive) {
          setDoc(next);
          setError("");
        }
      } catch (e) {
        if (alive) setError(e.message || "request failed");
      } finally {
        if (alive) setLoading(false);
      }
    };
    load();
    const timer = setInterval(load, 20000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  const workflows = doc?.workflows || {};
  const items = workflows.items || [];
  const executions = doc?.executions || {};
  const recent = executions.recent || [];
  const dbAgeMs = doc?.db_modified ? Date.now() - Date.parse(doc.db_modified) : null;
  const historical = Boolean(doc?.available && !doc?.running && dbAgeMs != null && dbAgeMs > 7 * 86400000);
  const snapshotAge = ageLabel(doc?.ts);
  const snapshotMs = Date.parse(doc?.ts || "");
  const snapshotStale = Number.isFinite(snapshotMs) && Date.now() - snapshotMs > 120000;
  const listenScope = doc?.listen_scope || "unknown";
  const hostRes = doc?.host_resources || null;
  const hostFlags = Array.isArray(hostRes?.flags) ? hostRes.flags : [];
  const hostSeverity = hostFlags.some((f) => f.severity === "critical") ? "error" : "warning";
  const latest = recent[0] || null;
  const successRate = executions.success_rate != null
    ? `${Number(executions.success_rate).toFixed(1)}%`
    : (executions.total ? `${((Number(executions.success || 0) / Number(executions.total)) * 100).toFixed(1)}%` : "—");

  return (
    <Box>
      <Stack direction={{ xs: "column", sm: "row" }} justifyContent="space-between"
        alignItems={{ xs: "flex-start", sm: "center" }} spacing={1} sx={{ mb: 2 }}>
        <Box>
          <Typography component="h1" variant="h4">n8n automation</Typography>
          <Typography variant="body2" color="text.secondary">
            Real workflows and executions read-only from <code>~/.n8n/database.sqlite</code>.
            No credentials, workflow parameters, or secrets are exposed.
          </Typography>
        </Box>
        <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }}>
          <Chip size="small" variant="outlined" label={`v${doc?.version || "?"}`} />
          <Chip size="small" color={doc?.running ? "success" : "default"}
            variant={doc?.running ? "filled" : "outlined"}
            label={doc?.running ? (listenScope === "loopback" ? "editor listening (loopback)" : "editor listening") : "editor stopped"} />
          <Chip size="small" variant="outlined" label={`${workflows.active || 0}/${workflows.total || 0} active`} />
          <Chip size="small" variant="outlined" label={`${executions.total || 0} executions`} />
        </Stack>
      </Stack>

      {error && <Alert severity="warning" sx={{ mb: 2 }}>n8n API error: {error}</Alert>}
      {!doc && loading && <Typography variant="body2" color="text.secondary">Loading n8n snapshot…</Typography>}
      {doc && !doc.available && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          n8n data unavailable: {doc.error || "snapshot missing"}. Run
          <code> python3 scripts/maintenance/observability-extras.py --once</code> on the host.
        </Alert>
      )}

      {doc?.available && snapshotStale && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          Snapshot is older than 2 minutes; observability-extras.timer may be inactive. Run
          <code> python3 scripts/maintenance/observability-extras.py --once</code> to refresh.
        </Alert>
      )}
      {doc?.available && historical && (
        <Alert severity="info" sx={{ mb: 2 }}>
          Historical snapshot: n8n is installed but not running, and its SQLite DB was last modified {doc.db_modified}. No new executions are being recorded until <code>~/.local/bin/n8n start</code> is started.
        </Alert>
      )}
      {hostFlags.length > 0 && (
        <Alert severity={hostSeverity} sx={{ mb: 2 }}>
          Host resource contention on {hostRes?.node || "ws24"} ({hostFlags.length} flag{hostFlags.length === 1 ? "" : "s"}): {hostFlags.slice(0, 2).map((f) => f.message).join(" · ")}. This can delay n8n and SQLite snapshot reads; see <a href="/app/#network">Network resource flags</a>.
        </Alert>
      )}
      {doc?.available && (
        <>
          <Card variant="outlined" sx={{ mb: 2 }}>
            <CardContent sx={{ p: 2 }}>
              <Stack direction={{ xs: "column", md: "row" }} spacing={2} justifyContent="space-between">
                <Box sx={{ minWidth: 0 }}>
                  <Typography component="h2" variant="h6">Execution health</Typography>
                  <Typography variant="caption" color="text.secondary" component="div">
                    Source: n8n SQLite · modified {doc.db_modified || "—"} · db {fmtBytes(doc.db_size_bytes)} · host resources {hostRes?.overall || "—"} · credentials {doc.credentials_count ?? "—"} · users {doc.users_count ?? "—"}
                  </Typography>
                  <Typography variant="caption" color="text.secondary" component="div">
                    snapshot {snapshotAge || "unknown"} · success rate {successRate} · latest run {latest ? fmtTime(latest.started) : "—"}
                  </Typography>
                  <Box sx={{ mt: 1.25 }}>
                    <StatusBar success={executions.success} error={executions.error}
                      waiting={executions.waiting} running={executions.running} other={executions.other} />
                  </Box>
                </Box>
                <Box sx={{ minWidth: 220 }}>
                  <Stack spacing={0.75}>
                    <Typography variant="body2"><strong>n8n {doc.version || "?"}</strong> · {doc.running ? `tcp/${doc.port} listening${listenScope === "loopback" ? " on loopback only" : ""}` : `not listening on tcp/${doc.port}`}</Typography>
                    {doc.running && (
                      <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
                        <Chip size="small" variant="outlined" color={doc.health?.ok ? "success" : "error"}
                          label={`health ${doc.health?.status ?? "?"}`} />
                        <Chip size="small" variant="outlined" color={doc.readiness?.ok ? "success" : "error"}
                          label={`readiness ${doc.readiness?.status ?? "?"}`} />
                      </Stack>
                    )}
                    {doc.running && doc.editor_url ? (
                      <Button size="small" variant="outlined" component="a" href={doc.editor_url} target="_blank" rel="noopener">
                        Open n8n editor
                      </Button>
                    ) : doc.running && listenScope === "loopback" ? (
                      <Typography variant="caption" color="text.secondary" component="div">
                        Loopback only (127.0.0.1:{doc.port}); tunnel with <code>ssh -L {doc.port}:127.0.0.1:{doc.port} owner@10.100.0.24</code>. Prometheus scrapes it internally.
                      </Typography>
                    ) : (
                      <Typography variant="caption" color="text.secondary" component="div">
                        Start locally with <code>~/.local/bin/n8n start</code>; no n8n process is exposed by the dashboard.
                      </Typography>
                    )}
                    <Typography variant="caption" color="text.secondary" component="div">
                      Queue endpoint: <code>/api/n8n</code> (read-only)
                    </Typography>
                  </Stack>
                </Box>
              </Stack>
            </CardContent>
          </Card>

          <Stack direction="row" justifyContent="space-between" alignItems="center" sx={{ mb: 1 }}>
            <Typography component="h2" variant="h6">Workflows</Typography>
            <Typography variant="caption" color="text.secondary">
              {items.length ? `${items.length} workflow${items.length === 1 ? "" : "s"} · ${items.filter((w) => w.error > 0).length} with errors` : "no workflows"}
            </Typography>
          </Stack>
          {items.length === 0 && <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>No workflows recorded in the n8n database.</Typography>}
          <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(2,minmax(0,1fr))", lg: "repeat(3,minmax(0,1fr))" }, gap: 1.5, mb: 2 }}>
            {items.map((wf) => {
              const wfSuccessPct = wf.executions ? ((wf.success || 0) / wf.executions) * 100 : null;
              return (
                <Card key={wf.id} variant="outlined" sx={{ borderColor: wf.error > 0 ? "warning.main" : "divider" }}>
                  <CardContent sx={{ p: 1.5, "&:last-child": { pb: 1.5 } }}>
                    <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1}>
                      <Typography variant="body2" sx={{ fontWeight: 700, wordBreak: "break-word" }}>{wf.name}</Typography>
                      <Chip size="small" color={wf.active ? "success" : "default"}
                        variant={wf.active ? "filled" : "outlined"}
                        label={wf.active ? "active" : "inactive"} />
                    </Stack>
                    <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
                      id {wf.id} · {wf.nodes} node{wf.nodes === 1 ? "" : "s"} · {wf.triggers} trigger{wf.triggers === 1 ? "" : "s"}
                    </Typography>
                    <Typography variant="caption" color="text.secondary" component="div">
                      updated {fmtTime(wf.updated)}
                    </Typography>
                    {wf.executions > 0 ? (
                      <Typography variant="caption" color={wf.error > 0 ? "warning.main" : "text.secondary"} component="div">
                        runs {wf.executions} · {wf.success || 0} success · {wf.error || 0} error{wfSuccessPct != null ? ` (${wfSuccessPct.toFixed(1)}% success)` : ""} · last {wf.last_status || "?"} {wf.last_started ? `(${fmtTime(wf.last_started)})` : ""}
                      </Typography>
                    ) : (
                      <Typography variant="caption" color="text.secondary" component="div">no executions recorded</Typography>
                    )}
                  </CardContent>
                </Card>
              );
            })}
          </Box>

          <Divider sx={{ my: 2 }} />
          <Typography component="h2" variant="h6" sx={{ mb: 1 }}>Recent executions</Typography>
          <Card variant="outlined">
            <CardContent sx={{ p: 0 }}>
              <Typography variant="caption" color="text.secondary" component="div"
                sx={{ display: { xs: "block", md: "none" }, px: 1.25, pt: 1 }}>
                Swipe horizontally to see mode, started time, and duration.
              </Typography>
              <Box sx={{ overflowX: "auto" }}>
                <Box component="table" sx={{ width: "100%", minWidth: 680, borderCollapse: "collapse", fontSize: 12 }}>
                  <Box component="thead">
                    <Box component="tr" sx={{ color: "text.secondary", textAlign: "left" }}>
                      {["id", "workflow", "status", "mode", "started", "duration"].map((h) => (
                        <Box component="th" key={h} sx={{ px: 1.25, py: 1 }}>{h}</Box>
                      ))}
                    </Box>
                  </Box>
                  <Box component="tbody">
                    {recent.map((ex) => (
                      <Box component="tr" key={`${ex.id}-${ex.started}`}
                        sx={{ borderTop: "1px solid", borderColor: "divider" }}>
                        <Box component="td" sx={{ px: 1.25, py: 0.75, fontFamily: "monospace", whiteSpace: "nowrap" }}>{ex.id}</Box>
                        <Box component="td" sx={{ px: 1.25, py: 0.75, whiteSpace: "nowrap" }}>{ex.workflow}</Box>
                        <Box component="td" sx={{ px: 1.25, py: 0.75, whiteSpace: "nowrap" }}>
                          <Chip size="small" label={ex.status}
                            color={ex.status === "success" ? "success" : ex.status === "error" ? "error" : "warning"}
                            variant="outlined" sx={{ height: 20, fontSize: 10 }} />
                        </Box>
                        <Box component="td" sx={{ px: 1.25, py: 0.75, whiteSpace: "nowrap" }}>{ex.mode}</Box>
                        <Box component="td" sx={{ px: 1.25, py: 0.75, whiteSpace: "nowrap" }}>{fmtTime(ex.started)}</Box>
                        <Box component="td" sx={{ px: 1.25, py: 0.75, whiteSpace: "nowrap" }}>{ex.duration_s != null ? `${ex.duration_s}s` : "—"}</Box>
                      </Box>
                    ))}
                    {recent.length === 0 && (
                      <Box component="tr"><Box component="td" colSpan={6} sx={{ px: 1.25, py: 1.5, color: "text.secondary" }}>No executions recorded.</Box></Box>
                    )}
                  </Box>
                </Box>
              </Box>
            </CardContent>
          </Card>
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1 }}>
            Provenance: <code>data/observability/n8n.json</code> · generated by <code>observability-extras.py</code> every 30 s · read-only snapshot.
          </Typography>
        </>
      )}
    </Box>
  );
}
