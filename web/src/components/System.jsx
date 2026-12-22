import { useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { copyText } from "../lib.js";
import DuckDbErrorSearch from "./DuckDbErrorSearch.jsx";
import RemediationPanel from "./RemediationPanel.jsx";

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
  const [f45, setF45] = useState(null);
  const [f45Error, setF45Error] = useState("");
  const [f45Notice, setF45Notice] = useState("");
  const [dialogMode, setDialogMode] = useState(null);
  const [rootPassword, setRootPassword] = useState("");
  const [authError, setAuthError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let stop = false;
    const loadF45 = async () => {
      try {
        const res = await fetch("/api/f45/status", { cache: "no-store" });
        const json = await res.json();
        if (stop) return;
        setF45(json);
        setF45Error(json?.ok ? "" : (json?.error || `HTTP ${res.status}`));
      } catch (e) {
        if (!stop) setF45Error(String(e?.message || e));
      }
    };
    loadF45();
    const timer = setInterval(loadF45, 30000);
    return () => { stop = true; clearInterval(timer); };
  }, []);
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
  const usb = doc.usb_storage || {};
  const bootCapture = doc.boot_capture || {};
  const captureRaw = bootCapture.raw || {};
  const captureErrors = bootCapture.errors || {};
  const captureTail = Array.isArray(bootCapture.errors_tail) ? bootCapture.errors_tail : [];
  const storageFiles = Array.isArray(storage.files) ? storage.files : [];
  const resourceIssues = Array.isArray(resources.flags) ? resources.flags : [];
  const current = resources.current || {};
  const snapAge = ageLabel(doc.ts);
  const f45Targets = f45?.targets || {};
  const f45Ready = Boolean(f45?.ok && f45?.available);
  const f45Mounted = Object.values(f45Targets).some((t) => t?.mounted);
  const f45AllReadonly = Object.values(f45Targets).length > 0 && Object.values(f45Targets).every((t) => t?.mounted && t?.read_only);
  const f45Writable = Object.values(f45Targets).some((t) => t?.mounted && !t?.read_only);
  const autoConfigured = Object.values(f45?.automount_configured || {}).filter(Boolean).length;
  const openF45 = (mode) => {
    setF45Notice("");
    setAuthError("");
    setRootPassword("");
    setDialogMode(mode);
  };
  const closeF45 = () => {
    if (busy) return;
    setDialogMode(null);
    setRootPassword("");
    setAuthError("");
  };
  const submitF45 = async () => {
    if (!rootPassword) {
      setAuthError("Root password is required");
      return;
    }
    setBusy(true);
    setAuthError("");
    setF45Notice("");
    try {
      const res = await fetch(`/api/f45/${dialogMode}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: rootPassword }),
      });
      const json = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
      if (!res.ok || !json.ok) {
        setAuthError(json.error || `HTTP ${res.status}`);
        return;
      }
      if (json.status) setF45(json.status);
      setF45Error("");
      setF45Notice(dialogMode === "mount"
        ? "Mounted Fedora 45 read-only. Open /mnt/f45-home/owner/Documents in Dolphin."
        : "Unmounted Fedora 45 read-only mounts.");
      setDialogMode(null);
      setRootPassword("");
    } catch (e) {
      setAuthError(String(e?.message || e));
    } finally {
      setBusy(false);
    }
  };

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

      <DuckDbErrorSearch />
      <RemediationPanel />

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
            {usb.device && (
              <Typography variant="caption" component="div" sx={{ mt: 0.75 }}
                color={usb.risk ? "warning.main" : "text.secondary"}>
                USB root disk {usb.device} via {usb.driver || "?"} · quirk {usb.quirk_present ? "present" : "missing"}{usb.wl_loaded ? ` · wl loaded${usb.wl_blacklisted ? " (blacklisted)" : ""}` : ""}{usb.radeon_loaded && !usb.radeon_blacklisted ? " · radeon loaded without blacklist" : ""}
              </Typography>
            )}
            {bootCapture.active && (
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
                Kernel capture: {captureRaw.bytes || 0} bytes on NVMe · updated {captureRaw.mtime || "—"}
                {" "}· critical {captureErrors.bytes || 0} bytes · EFI pstore {bootCapture.pstore_disable === "N" ? "enabled" : `disabled (pstore_disable=${bootCapture.pstore_disable || "?"})`}
              </Typography>
            )}
            {captureTail.length > 0 && (
              <Alert severity="error" sx={{ mt: 1, py: 0.5 }}>
                Captured kernel errors: {captureTail.slice(-3).map((line) => line.slice(0, 180)).join(" · ")}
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

      <Card variant="outlined" sx={{ mb: 2 }}>
        <CardContent>
          <Stack direction={{ xs: "column", sm: "row" }} spacing={1} justifyContent="space-between" alignItems={{ xs: "flex-start", sm: "center" }} sx={{ mb: 0.75 }}>
            <Typography component="h2" variant="h6">Fedora 45 internal SSD (sda3)</Typography>
            <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
              <Chip size="small" variant="outlined"
                color={f45Ready ? (f45AllReadonly ? "success" : f45Mounted ? "warning" : "default") : "warning"}
                label={f45Ready ? (f45AllReadonly ? "mounted read-only" : f45Writable ? "mounted writable" : "not mounted") : "helper unavailable"} />
              <Chip size="small" variant="outlined"
                color={autoConfigured === 2 ? "success" : "default"}
                label={`auto-mount ${autoConfigured}/2`} />
            </Stack>
          </Stack>
          <Typography variant="body2" color="text.secondary">
            Complete Fedora Linux 45 (Xfce) on the internal SSD: fixed read-only mounts protect the inactive OS and appear in Dolphin as Fedora45-Root / Fedora45-Home. Mount/unmount requires the host root password; it is sent only for this request and is never stored or logged.
          </Typography>
          <Stack direction={{ xs: "column", md: "row" }} spacing={1} sx={{ mt: 1 }}>
            {["root", "home"].map((name) => {
              const t = f45Targets[name] || {};
              return (
                <Box key={name} sx={{ flex: 1, minWidth: 0, p: 1, borderRadius: 1, border: "1px solid", borderColor: "divider" }}>
                  <Stack direction="row" spacing={0.75} alignItems="center" sx={{ flexWrap: "wrap" }}>
                    <Typography variant="body2" sx={{ fontWeight: 700 }}>{t.label || `Fedora 45 ${name}`}</Typography>
                    <Chip size="small" variant="outlined" color={t.mounted ? "success" : "default"}
                      label={t.mounted ? (t.read_only ? "ro" : "rw!") : "unmounted"} sx={{ height: 20, fontSize: 11 }} />
                  </Stack>
                  <Typography variant="caption" color="text.secondary" component="div" sx={{ fontFamily: "monospace", wordBreak: "break-all" }}>
                    {t.path || `/mnt/f45-${name}`} · subvol={t.subvol || name}
                  </Typography>
                  {t.documents && (
                    <Typography variant="caption" color="text.secondary" component="div" sx={{ fontFamily: "monospace", wordBreak: "break-all" }}>
                      {t.documents}{t.mounted && t.documents_present === false ? " (missing)" : ""}
                    </Typography>
                  )}
                </Box>
              );
            })}
          </Stack>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 1.25, flexWrap: "wrap" }}>
            <Button size="small" variant="contained" onClick={() => openF45("mount")}
              disabled={!f45Ready || busy || f45AllReadonly}>
              Mount Fedora 45 (read-only)
            </Button>
            <Button size="small" variant="outlined" color="warning" onClick={() => openF45("unmount")}
              disabled={!f45Ready || busy || !f45Mounted}>
              Unmount
            </Button>
            <Button size="small" variant="outlined"
              onClick={() => copyText("dolphin /mnt/f45-home/owner/Documents")}>
              Copy Dolphin path
            </Button>
          </Stack>
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.75, wordBreak: "break-word" }}>
            Dolphin: <code>dolphin /mnt/f45-home/owner/Documents</code> · <code>dolphin /mnt/f45-root</code>
          </Typography>
          {f45Writable && (
            <Alert severity="warning" sx={{ mt: 1 }}>
              One or more Fedora 45 mounts are writable (Btrfs ignores ro on sibling subvolumes when the filesystem is already rw). Click Mount Fedora 45 (read-only) or rerun install-automount to enforce per-mount read-only.
            </Alert>
          )}
          {f45Error && <Alert severity="warning" sx={{ mt: 1 }}>{f45Error}</Alert>}
          {f45Notice && <Alert severity="success" sx={{ mt: 1 }}>{f45Notice}</Alert>}
        </CardContent>
      </Card>

      {resources.overall && resources.overall !== "ok" && (
        <Alert severity={resources.overall === "critical" ? "error" : "warning"} sx={{ mb: 2 }}>
          Host resource flags on ws24 ({resourceIssues.length}): {resourceIssues.slice(0, 3).map((f) => f.message).join(" · ")}
        </Alert>
      )}

      <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", lg: "repeat(3, minmax(0, 1fr))" }, gap: 2, mb: 2, alignItems: "start" }}>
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

      <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", lg: "repeat(2, minmax(0, 1fr))" }, gap: 2, mb: 2, alignItems: "start" }}>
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
              <Button size="small" variant="outlined" component="a" href="/app/#evidence">Incident evidence</Button>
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
                    <Chip size="small" color={e.severity === "error" ? "error" : "warning"} variant="outlined" label={e.severity || "event"} sx={{ height: 20, fontSize: 11 }} />
                    <Typography variant="caption" color="text.secondary">{e.ts} · {e.source}{e.unit ? ` · ${e.unit}` : ""}{e.count > 1 ? ` ×${e.count}` : ""}</Typography>
                  </Stack>
                  <Typography variant="caption" component="div" sx={{ wordBreak: "break-word" }}>{e.message}</Typography>
                </Box>
              ))}
            </Box>
          </CardContent>
        </Card>
      </Box>

      <Dialog open={Boolean(dialogMode)} onClose={closeF45} maxWidth="xs" fullWidth>
        <DialogTitle>{dialogMode === "mount" ? "Mount Fedora 45 read-only" : "Unmount Fedora 45 read-only"}</DialogTitle>
        <DialogContent>
          <DialogContentText>
            {dialogMode === "mount"
              ? "Enter the host root/admin password to authorize fixed read-only mounts of root00 (/mnt/f45-root) and home00 (/mnt/f45-home)."
              : "Enter the host root/admin password to unmount the two read-only Fedora 45 mounts."}
          </DialogContentText>
          <TextField
            autoFocus
            margin="dense"
            fullWidth
            label="Root password"
            type="password"
            value={rootPassword}
            onChange={(e) => setRootPassword(e.target.value)}
            disabled={busy}
            autoComplete="off"
            error={Boolean(authError)}
            helperText="Authorized locally by sudo/PAM; never stored or logged."
          />
          {authError && <Alert severity="error" sx={{ mt: 1 }}>{authError}</Alert>}
        </DialogContent>
        <DialogActions>
          <Button onClick={closeF45} disabled={busy}>Cancel</Button>
          <Button variant="contained" onClick={submitF45} disabled={busy || !rootPassword}>
            {busy ? "Authorizing…" : dialogMode === "mount" ? "Authorize mount" : "Authorize unmount"}
          </Button>
        </DialogActions>
      </Dialog>

      <Typography variant="caption" color="text.secondary" component="div">
        Provenance: read-only <code>data/observability/system.json</code> · collector {doc.source || "observability-extras.py"} · loopback links open local services only.
      </Typography>
    </Box>
  );
}
