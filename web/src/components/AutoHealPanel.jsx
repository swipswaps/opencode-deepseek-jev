import { useState } from "react";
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
import { dateStr, timeStr } from "../lib.js";
import { useRemote } from "../useLive.js";

const CHECK_LABELS = {
  "nm-applet": "NetworkManager applet (nm-applet)",
  "net-live.service": "Live sampler (net-live.service)",
  "live.json": "live.json freshness",
  "syswatch.timer": "syswatch sampler timer",
  "NetworkManager.service": "NetworkManager service",
  "device-manager-recover.timer": "device-manager recovery timer",
};

export default function AutoHealPanel() {
  const remote = useRemote("/api/autoheal", 10000);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const data = remote.data;
  const checks = data?.checks || {};
  const names = Object.keys(checks);
  const failures = names.filter((name) => !checks[name]?.ok);

  const queueRepair = async () => {
    setBusy(true);
    setMessage("");
    try {
      const r = await fetch("/api/autoheal/run", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ action: "check_all" }),
      });
      const d = await r.json();
      if (!d.ok) throw new Error(d.error || "queue failed");
      setMessage("Repair queued; the host auto-heal timer will run it within ~30s.");
      setTimeout(() => remote.reload(), 3500);
    } catch (e) {
      setMessage("Repair queue failed: " + (e.message || String(e)));
    } finally {
      setBusy(false);
    }
  };

  const last = data?.ts_ms || (data?.ts ? Date.parse(data.ts) : null);

  return (
    <Card sx={{ mb: 2 }} variant="outlined">
      <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1}>
          <Box sx={{ minWidth: 0 }}>
            <Typography component="h2" variant="h6">Host auto-heal &amp; services</Typography>
            <Typography variant="caption" color="text.secondary" component="div">
              Unattended user timer (host-autoheal.timer) checks nm-applet, net-live.service, syswatch.timer, live.json freshness, NetworkManager.service, and device-manager-recover.timer. Restarts are rate-limited (3 per 10 min) with a 15-minute circuit breaker.
            </Typography>
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.25 }}>
              State: /mnt/nvme/syswatch/autoheal.json · host {data?.host || "—"} · last run {last ? `${dateStr(last)} (${timeStr(last)})` : "—"}
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Chip size="small" color={!data?.available ? "default" : failures.length ? "warning" : "success"}
              label={!data?.available ? "no state yet" : failures.length ? `${failures.length} need attention` : "healthy"} />
            {data?.queued && <Chip size="small" color="info" label="repair queued" />}
          </Stack>
        </Stack>

        {remote.error && <Alert severity="warning" sx={{ mt: 1.25 }}>Auto-heal state unavailable: {remote.error}</Alert>}
        {!data && !remote.error && <Typography variant="body2" color="text.secondary" sx={{ mt: 1.25 }}>Loading auto-heal state…</Typography>}
        {data && !data.available && (
          <Alert severity="info" sx={{ mt: 1.25 }}>
            No auto-heal state yet. Run <code>python3 scripts/maintenance/host-autoheal.py --install-service</code> on the host (or press Run repair now after installation).
          </Alert>
        )}

        {data?.available && (
          <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(2,minmax(0,1fr))" }, gap: 1, mt: 1.5 }}>
            {names.map((name) => {
              const check = checks[name] || {};
              return (
                <Box key={name} sx={{ p: 1.25, border: "1px solid", borderColor: "divider", borderRadius: 1.5, minWidth: 0 }}>
                  <Stack direction="row" spacing={0.75} alignItems="center" justifyContent="space-between">
                    <Typography variant="body2" sx={{ fontWeight: 700, overflowWrap: "anywhere" }}>{CHECK_LABELS[name] || name}</Typography>
                    <Chip size="small" color={check.ok ? "success" : "warning"} variant={check.ok ? "outlined" : "filled"}
                      label={check.ok ? "healthy" : "degraded"} sx={{ height: 20, fontSize: 10 }} />
                  </Stack>
                  <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.35, overflowWrap: "anywhere" }}>
                    {check.detail || "—"}{check.performed ? ` · action=${check.performed}` : ""}
                  </Typography>
                  {(check.recent_actions || 0) > 0 && (
                    <Typography variant="caption" color="text.secondary" component="div">
                      recent restarts {check.recent_actions}{check.circuit_until && check.circuit_until * 1000 > Date.now() ? ` · circuit open until ${timeStr(check.circuit_until * 1000)}` : ""}
                    </Typography>
                  )}
                </Box>
              );
            })}
          </Box>
        )}

        <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1.5, flexWrap: "wrap", alignItems: "center" }}>
          <Button size="small" variant="contained" onClick={queueRepair} disabled={busy} sx={{ minHeight: 44 }}>
            {busy ? "Queuing…" : "Run repair now"}
          </Button>
          <Button size="small" variant="outlined" onClick={() => remote.reload()} sx={{ minHeight: 44 }}>
            Refresh status
          </Button>
          {message && <Typography variant="caption" color="text.secondary">{message}</Typography>}
        </Stack>
      </CardContent>
    </Card>
  );
}
