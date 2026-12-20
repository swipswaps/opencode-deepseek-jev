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
import { copyText, fmtInt } from "../lib.js";

function evidenceSummary(issue) {
  const ev = issue?.evidence || {};
  if (ev.stale_containers) return `stale: ${ev.stale_containers.join(", ")}`;
  if (ev.covering_windows) return `covering: ${ev.covering_windows.map((w) => w.title || w.id).join(" | ")}`;
  if (ev.ports) return `ports: ${Object.entries(ev.ports).map(([k, v]) => `${k}=${v ? "up" : "down"}`).join(" ")}`;
  if (ev.path) return ev.path;
  if (ev.panel_process_count != null) return `panel processes: ${ev.panel_process_count}`;
  return "";
}

export default function RemediationPanel() {
  const [doc, setDoc] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let stop = false;
    const load = async () => {
      try {
        const res = await fetch("/api/remediation", { cache: "no-store" });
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

  if (error && !doc) return <Alert severity="warning" sx={{ mb: 2 }}>Auto-recovery ledger unavailable: {error}</Alert>;
  if (!doc) return null;
  const storage = doc.storage || {};
  const active = Array.isArray(doc.active_issues) ? doc.active_issues : [];
  const recurring = Array.isArray(doc.recurring_issues) ? doc.recurring_issues : [];
  const recent = Array.isArray(doc.recent_actions) ? doc.recent_actions : [];
  const methods = Array.isArray(doc.solution_methods) ? doc.solution_methods : [];
  const dbPath = doc.db || "/mnt/nvme/syswatch/remediation.db";

  return (
    <Card variant="outlined" sx={{ mb: 2 }} id="remediation-panel">
      <CardContent>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1} sx={{ mb: 0.75 }}>
          <Box>
            <Typography component="h2" variant="h6">Automated recovery &amp; recurring flags</Typography>
            <Typography variant="body2" color="text.secondary">
              Bounded 30s user-space recovery; solution methods and every attempt are stored in SQLite. Root actions are flagged, never auto-sudo.
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Chip size="small" variant="outlined" label={`${fmtInt(storage.solution_methods || methods.length)} methods saved`} />
            <Chip size="small" variant="outlined" color="success" label={`${fmtInt(storage.auto_safe_methods || 0)} auto-safe`} />
            <Chip size="small" variant="outlined" color={active.length ? "warning" : "success"} label={`${active.length} active issue${active.length === 1 ? "" : "s"}`} />
            <Chip size="small" variant="outlined" color={recurring.length ? "error" : "default"} label={`${recurring.length} recurring`} />
          </Stack>
        </Stack>
        {error && <Alert severity="warning" sx={{ mb: 1 }}>Refresh issue: {error}</Alert>}
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 1, wordBreak: "break-word" }}>
          last run {doc.generated_at || "—"} · DB <code>{dbPath}</code>
          {" "}· action log <code>{doc.action_log || "/mnt/nvme/ws24-logs/remediation-actions.jsonl"}</code>
        </Typography>
        {active.length === 0 ? (
          <Alert severity="success" sx={{ py: 0.5 }}>
            No active recoverable or operator-flagged issues on this run. Safe checks run every 30s; recurring flags appear when an issue reactivates or auto-recovery repeats.
          </Alert>
        ) : (
          <Stack spacing={0.75} sx={{ maxHeight: 260, overflow: "auto", pr: 0.5 }}>
            {active.map((i) => (
              <Box key={i.issue_code} sx={{ p: 1, borderRadius: 1, border: "1px solid", borderColor: "divider" }}>
                <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center" }}>
                  <Chip size="small" color={i.severity === "error" ? "error" : "warning"} variant="outlined"
                    label={i.severity} sx={{ height: 20, fontSize: 11 }} />
                  <Typography variant="body2" sx={{ fontWeight: 700 }}>{i.title}</Typography>
                  <Chip size="small" variant="outlined" color={i.auto_safe ? "success" : "warning"}
                    label={i.auto_safe ? "auto-safe" : "operator/root"} sx={{ height: 20, fontSize: 11 }} />
                  {i.recurring && <Chip size="small" color="error" variant="outlined" label="recurring" sx={{ height: 20, fontSize: 11 }} />}
                  <Chip size="small" variant="outlined" label={i.last_result || "pending"} sx={{ height: 20, fontSize: 11 }} />
                </Stack>
                <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.4, wordBreak: "break-word" }}>
                  {i.issue_code} → solution {i.solution_id} ({i.action}){i.target ? ` · target ${i.target}` : ""}
                  {i.recurring_reason ? ` · reason: ${i.recurring_reason}` : ""}
                </Typography>
                {i.detail && <Typography variant="caption" color="text.secondary" component="div" sx={{ wordBreak: "break-word" }}>{i.detail}</Typography>}
                {evidenceSummary(i) && <Typography variant="caption" color="text.secondary" component="div" sx={{ wordBreak: "break-word" }}>{evidenceSummary(i)}</Typography>}
              </Box>
            ))}
          </Stack>
        )}
        {recurring.length > 0 && (
          <Box sx={{ mt: 1 }}>
            <Typography variant="body2" sx={{ fontWeight: 600, mb: 0.4 }}>Recurring flags</Typography>
            <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
              {recurring.map((r) => (
                <Chip key={r.issue_code} size="small" color="error" variant="outlined"
                  label={`${r.issue_code}${r.recurring_reason ? ` · ${r.recurring_reason}` : ""}`}
                  onClick={() => copyText(`${r.issue_code}: ${r.recurring_reason || "recurring"}`)} />
              ))}
            </Stack>
          </Box>
        )}
        {recent.length > 0 && (
          <Box sx={{ mt: 1 }}>
            <Typography variant="body2" sx={{ fontWeight: 600, mb: 0.4 }}>Recent recovery actions</Typography>
            <Stack spacing={0.35} sx={{ fontFamily: "monospace", fontSize: 11 }}>
              {recent.slice(0, 5).map((a, idx) => (
                <Typography key={`${a.ts}-${idx}`} variant="caption" color="text.secondary" component="div" sx={{ fontFamily: "monospace", wordBreak: "break-word" }}>
                  {a.ts} · {a.issue_code} → {a.result} · {(a.detail || "").slice(0, 180)}
                  {a.recurring ? " · recurring" : ""}
                </Typography>
              ))}
            </Stack>
          </Box>
        )}
        <Box component="details" sx={{ mt: 1 }}>
          <Box component="summary" sx={{ cursor: "pointer", color: "text.secondary", fontSize: 12, fontWeight: 600 }}>
            Stored solution methods ({methods.length}) — DB-backed runbook ledger
          </Box>
          <Stack spacing={0.5} sx={{ mt: 0.75, maxHeight: 220, overflow: "auto", pr: 0.5 }}>
            {methods.map((m) => (
              <Box key={m.id} sx={{ p: 0.75, borderRadius: 1, border: "1px solid", borderColor: "divider" }}>
                <Stack direction="row" spacing={0.5} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center" }}>
                  <Typography variant="caption" sx={{ fontWeight: 700 }}>{m.title}</Typography>
                  <Chip size="small" variant="outlined" label={m.id} sx={{ height: 18, fontSize: 10 }} />
                  {m.auto_safe ? <Chip size="small" color="success" variant="outlined" label="auto-safe" sx={{ height: 18, fontSize: 10 }} /> : null}
                  {m.verified ? <Chip size="small" color="success" variant="outlined" label="verified" sx={{ height: 18, fontSize: 10 }} /> : <Chip size="small" color="warning" variant="outlined" label="proposed" sx={{ height: 18, fontSize: 10 }} />}
                </Stack>
                {m.source && <Typography variant="caption" color="text.secondary" component="div">source: {m.source}</Typography>}
                {(m.steps || []).length > 0 && (
                  <Box component="pre" sx={{ m: 0, mt: 0.4, p: 0.5, borderRadius: 1, bgcolor: "action.hover", fontFamily: "monospace", fontSize: 10, whiteSpace: "pre-wrap", wordBreak: "break-word", maxHeight: 90, overflow: "auto" }}>
                    {m.steps.join("\n")}
                  </Box>
                )}
              </Box>
            ))}
          </Stack>
        </Box>
        <Stack direction="row" spacing={0.75} sx={{ mt: 1, flexWrap: "wrap" }}>
          <Button size="small" variant="outlined" component="a" href="/app/#evidence">Open Incident Evidence</Button>
          <Button size="small" variant="outlined" onClick={() => copyText(dbPath)}>Copy DB path</Button>
        </Stack>
      </CardContent>
    </Card>
  );
}
