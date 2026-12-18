import { useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Stack,
  Typography,
} from "@mui/material";

function ageLabel(ts) {
  const t = Date.parse(ts || "");
  if (!Number.isFinite(t)) return "time unknown";
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

function fmtGB(kb) {
  return typeof kb === "number" && Number.isFinite(kb) ? `${(kb / 1048576).toFixed(2)} GB` : "—";
}

function stateColor(state) {
  if (state === "ok") return "success";
  if (state === "error") return "error";
  if (state === "warning") return "warning";
  return "default";
}

function StatusRow({ name, sub, state, detail }) {
  return (
    <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1}
      sx={{ py: 0.6, borderBottom: "1px solid", borderColor: "divider" }}>
      <Box sx={{ minWidth: 0 }}>
        <Typography variant="body2" sx={{ fontWeight: 600, wordBreak: "break-word" }}>{name}</Typography>
        <Typography variant="caption" color="text.secondary" component="div" sx={{ wordBreak: "break-word" }}>
          {[sub, detail].filter(Boolean).join(" · ")}
        </Typography>
      </Box>
      <Chip size="small" color={stateColor(state)} variant="outlined" label={state || "?"} />
    </Stack>
  );
}

export default function System() {
  const [doc, setDoc] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let stop = false;
    const load = async () => {
      try {
        const res = await fetch("/api/system", { cache: "no-store" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = await res.json();
        if (!stop) { setDoc(json); setError(""); }
      } catch (e) {
        if (!stop) setError(String(e?.message || e));
      }
    };
    load();
    const timer = setInterval(load, 30000);
    return () => { stop = true; clearInterval(timer); };
  }, []);

  if (error && !doc) return <Alert severity="error">Unable to load system snapshot: {error}</Alert>;
  if (!doc) return <Typography color="text.secondary">Loading system snapshot…</Typography>;
  if (doc.available === false) {
    return <Alert severity="warning">system.json is not available yet; run <code>observability-extras.py --once</code>.</Alert>;
  }

  const summary = doc.summary || {};
  const apps = Array.isArray(doc.apps) ? doc.apps : [];
  const services = Array.isArray(doc.services) ? doc.services : [];
  const containers = Array.isArray(doc.containers) ? doc.containers : [];
  const events = Array.isArray(doc.events) ? doc.events : [];
  const resources = doc.resources || {};
  const storage = doc.storage || {};
  const prev = doc.previous_boot || {};
  const lastSample = prev.last_syswatch_sample || {};
  const topMemory = Array.isArray(doc.top_memory) ? doc.top_memory : [];
  const gate = doc.resource_gate || null;
  const backoff = doc.cycle_pressure_backoff || null;
  const storageFiles = Array.isArray(storage.files) ? storage.files : [];
  const resourceIssues = Array.isArray(resources.flags) ? resources.flags : [];
  const current = resources.current || {};
  const snapAge = ageLabel(doc.ts);

  return (
    <Box>
      <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1} sx={{ mb: 2 }}>
        <Box>
          <Typography component="h1" variant="h5" sx={{ fontWeight: 800 }}>System & applications</Typography>
          <Typography variant="body2" color="text.secondary">
            Read-only host, service, timer, container, resource/storage, and recent error/event evidence.
          </Typography>
        </Box>
        <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
          <Chip size="small" variant="outlined" label={`snapshot ${snapAge}`} />
          <Chip size="small" color={summary.errors ? "error" : "success"} variant="outlined" label={`${summary.errors || 0} errors`} />
          <Chip size="small" color={summary.warnings ? "warning" : "success"} variant="outlined" label={`${summary.warnings || 0} warnings`} />
        </Stack>
      </Stack>

      {error && <Alert severity="warning" sx={{ mb: 2 }}>Refresh issue: {error}</Alert>}

      {prev.checked && (
        <Card variant="outlined" sx={{ mb: 2, borderColor: prev.unclean ? "warning.main" : "divider" }}>
          <CardContent>
            <Stack direction="row" spacing={0.75} useFlexGap alignItems="center" sx={{ flexWrap: "wrap", mb: 0.75 }}>
              <Typography component="h2" variant="h6">Boot integrity & previous boot</Typography>
              <Chip size="small" color={prev.unclean ? "warning" : "success"} variant="outlined"
                label={prev.unclean ? "unclean shutdown" : "no unclean marker"} />
            </Stack>
            <Typography variant="body2" color="text.secondary" component="div">{prev.summary}</Typography>
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
              current boot {prev.current_boot_start || "—"} · up {prev.uptime_s != null ? `${Math.round(prev.uptime_s / 60)}m` : "—"}
              {" "}· previous journal last {prev.previous_journal_last || "—"}
              {" "}· last syswatch {lastSample.ts || "—"} · sample gap {prev.sample_gap_s != null ? `${prev.sample_gap_s}s` : "—"}
            </Typography>
            {lastSample.ts && (
              <Typography variant="caption" color="text.secondary" component="div">
                last sample before boot: load1 {lastSample.load1 ?? "—"} · IO full {lastSample.io_full ?? "—"}% · free mem {fmtGB(lastSample.mem_avail_kb)} · swap used {fmtGB(lastSample.swap_used_kb)} · D-state {lastSample.dstate ?? "—"} · wifi {lastSample.wifi || "—"}
              </Typography>
            )}
            {prev.unclean && (
              <Alert severity="warning" sx={{ mt: 1.25 }}>
                Previous boot ended without a clean shutdown; persisted logs stopped before the freeze/reset. Last evidence is shown above; use <code>journalctl -b -1</code> and <code>syswatch.db</code> for deeper forensics. This panel is read-only.
              </Alert>
            )}
            {(gate?.ts || backoff) && (
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.75 }}>
                heavy-job gate: {gate?.ts ? (gate.allowed ? "allowed" : `blocked (${(gate.reasons || []).join("; ")})`) : "no runs logged"}
                {" "}· cycle pressure backoff: {backoff?.active ? `active (${(backoff.reasons || []).join("; ")})` : "off"}
              </Typography>
            )}
          </CardContent>
        </Card>
      )}

      {resources.overall && resources.overall !== "ok" && (
        <Alert severity={resources.overall === "critical" ? "error" : "warning"} sx={{ mb: 2 }}>
          Host resource flags on ws24 ({resourceIssues.length}): {resourceIssues.slice(0, 3).map((f) => f.message).join(" · ")}
        </Alert>
      )}

      <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", lg: "repeat(3, minmax(0, 1fr))" }, gap: 2, mb: 2 }}>
        <Card variant="outlined">
          <CardContent>
            <Typography component="h2" variant="h6" sx={{ mb: 1 }}>Applications & processes</Typography>
            {apps.map((a) => (
              <StatusRow key={a.key || a.name} name={a.name} sub={a.kind} state={a.state} detail={a.detail} />
            ))}
          </CardContent>
        </Card>
        <Card variant="outlined">
          <CardContent>
            <Typography component="h2" variant="h6" sx={{ mb: 1 }}>Services & timers</Typography>
            {services.map((s) => (
              <StatusRow key={`${s.scope}:${s.name}`} name={s.name} sub={`${s.scope} ${s.kind}`} state={s.state} detail={s.detail} />
            ))}
          </CardContent>
        </Card>
        <Card variant="outlined">
          <CardContent>
            <Typography component="h2" variant="h6" sx={{ mb: 1 }}>Containers</Typography>
            {containers.map((c) => (
              <StatusRow key={c.name} name={c.name} sub={c.kind} state={c.state} detail={c.detail} />
            ))}
          </CardContent>
        </Card>
      </Box>

      <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", lg: "repeat(2, minmax(0, 1fr))" }, gap: 2, mb: 2 }}>
        <Card variant="outlined">
          <CardContent>
            <Typography component="h2" variant="h6" sx={{ mb: 1 }}>Resources & storage</Typography>
            <Typography variant="body2" color="text.secondary">
              load {current.load1 ?? "—"}{current.cpu_count ? ` / ${current.cpu_count} CPU` : ""} · IO {current.io_full ?? "—"}% · mem available {fmtGB(current.mem_avail_kb)} · swap {fmtGB(current.swap_used_kb)} · D-state {current.dstate ?? "—"}
            </Typography>
            {topMemory.length > 0 && (
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.4 }}>
                top memory: {topMemory.slice(0, 5).map((p) => `${p.comm} ${fmtGB(p.rss_kb ? p.rss_kb / 1024 : null)}`).join(" · ")}
              </Typography>
            )}
            {storageFiles.filter((f) => f.name.endsWith(".db")).map((f) => (
              <Typography key={f.name} variant="caption" color="text.secondary" component="div" sx={{ fontFamily: "monospace", mt: 0.4 }}>
                {f.name} → {f.resolved} · {f.mount || "?"} ({f.source || "?"}) · {f.size_bytes != null ? `${(f.size_bytes / 1048576).toFixed(1)} MB` : "?"}
              </Typography>
            ))}
            <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 1.25, flexWrap: "wrap" }}>
              <Button size="small" variant="outlined" component="a" href="/app/#network">Network details</Button>
              <Button size="small" variant="outlined" component="a" href="/n8n/" target="_blank" rel="noopener">Open n8n editor</Button>
            </Stack>
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.75, wordBreak: "break-word" }}>
              Grafana/Prometheus stay loopback-only; tunnel with <code>ssh -L 3001:127.0.0.1:3001 -L 19090:127.0.0.1:19090 owner@10.100.0.24</code>.
            </Typography>
          </CardContent>
        </Card>
        <Card variant="outlined">
          <CardContent>
            <Typography component="h2" variant="h6" sx={{ mb: 1 }}>Recent errors & events</Typography>
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 1 }}>
              Journal warnings/errors, lifecycle flags, autoheal/resource/storage issues; secrets redacted. Newest/errors first.
            </Typography>
            <Box sx={{ maxHeight: 380, overflow: "auto", pr: 0.5 }}>
              {events.length === 0 && <Typography variant="body2" color="text.secondary">No recent error/warning events.</Typography>}
              {events.map((e, i) => (
                <Box key={`${e.ts}-${e.source}-${i}`} sx={{ py: 0.7, borderBottom: "1px solid", borderColor: "divider" }}>
                  <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center" }}>
                    <Chip size="small" color={e.severity === "error" ? "error" : "warning"} variant="outlined" label={e.severity || "event"} sx={{ height: 18, fontSize: 9 }} />
                    <Typography variant="caption" color="text.secondary">{e.ts} · {e.source}{e.unit ? ` · ${e.unit}` : ""}{e.count > 1 ? ` ×${e.count}` : ""}</Typography>
                  </Stack>
                  <Typography variant="caption" component="div" sx={{ wordBreak: "break-word" }}>{e.message}</Typography>
                </Box>
              ))}
            </Box>
          </CardContent>
        </Card>
      </Box>

      <Typography variant="caption" color="text.secondary" component="div">
        Provenance: read-only <code>data/observability/system.json</code> · collector {doc.source || "observability-extras.py"} · loopback links open local services only.
      </Typography>
    </Box>
  );
}
