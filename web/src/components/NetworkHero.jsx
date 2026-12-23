import { useMemo, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Divider,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { useNetworkLive } from "../useNetworkLive.js";
import { useRemote } from "../useLive.js";
import { LEVEL_COLOR, heroVerdict, linkSymptoms, messageRows as buildMessageRows, summarizeLinks } from "../networkDiagnosis.js";

function fmtNum(value, digits = 1) {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return value.toFixed(digits);
}

function ageText(iso) {
  if (!iso) return "";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "";
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

function Tile({ label, value, hint, color = "text.primary" }) {
  return (
    <Box sx={{ p: 1.5, border: "1px solid", borderColor: "divider", borderRadius: 1.5, minWidth: 0 }}>
      <Typography variant="overline" color="text.secondary" sx={{ letterSpacing: ".08em" }}>{label}</Typography>
      <Typography component="div" variant="h6" sx={{ color, lineHeight: 1.2, overflowWrap: "anywhere" }}>{value}</Typography>
      {hint && <Typography variant="caption" color="text.secondary" component="div">{hint}</Typography>}
    </Box>
  );
}

export default function NetworkHero({ data, backchannel }) {
  const { live } = useNetworkLive();
  const ctrl = useRemote("/api/network/request", 15000);
  const [actionId, setActionId] = useState("");
  const [argValues, setArgValues] = useState({});
  const [confirmText, setConfirmText] = useState("");
  const [busy, setBusy] = useState(false);
  const [postMsg, setPostMsg] = useState("");

  const links = Array.isArray(backchannel?.links) ? backchannel.links : [];
  const messages = backchannel?.link_messages || {};
  const routes = backchannel?.routes || {};
  const recovery = backchannel?.recovery || {};
  const agent = backchannel?.agent || {};
  const latestRun = backchannel?.latest_run || {};
  const resourceIssues = Array.isArray(backchannel?.resource_issues) ? backchannel.resource_issues : [];
  const ledgerTail = Array.isArray(recovery.ledger_tail) ? recovery.ledger_tail : [];
  const liveIfaces = live?.ifaces || {};
  const actions = Array.isArray(ctrl.data?.actions) ? ctrl.data.actions : [];
  const request = ctrl.data?.request || null;
  const result = ctrl.data?.result || null;
  const pending = Boolean(ctrl.data?.pending);
  const action = actions.find((item) => item.id === actionId) || null;
  const knownIfaces = [...new Set(links.map((link) => link.iface).filter(Boolean))].sort();

  const { counts, upLinks } = useMemo(() => summarizeLinks(links), [links]);
  const messageRows = useMemo(() => buildMessageRows(messages), [messages]);
  const messageErrors = messageRows.reduce((sum, row) => sum + row.items.filter((item) => item.severity === "error").length, 0);
  const proofState = latestRun.failover_recovered ? "recovered" : latestRun.failover_proof ? "failed" : "none";
  const agentRc = agent?.last_result?.rc;
  const snapshotAge = ageText(backchannel?.ts);
  const snapshotMs = Date.parse(backchannel?.ts || "");
  const snapshotStale = Number.isFinite(snapshotMs) && Date.now() - snapshotMs > 120000;
  const primaryLink = links.find((link) => link.primary) || links[0] || null;
  const primaryLive = primaryLink ? liveIfaces[primaryLink.iface] || null : null;
  const verdict = heroVerdict({ counts, messageErrors, resourceIssues: resourceIssues.length,
    proofState, agentRc, snapshotStale });

  const nodes = useMemo(() => {
    const byNode = new Map();
    for (const link of links) {
      const name = link.node || "node";
      if (!byNode.has(name)) byNode.set(name, { name, role: link.role || "", links: [] });
      byNode.get(name).links.push(link);
    }
    return [...byNode.values()];
  }, [links]);

  const chooseAction = (id) => {
    setActionId(id);
    setArgValues({});
    setConfirmText("");
    setPostMsg("");
  };

  const queue = async () => {
    if (!action || confirmText !== action.id) return;
    setBusy(true);
    setPostMsg("");
    try {
      const response = await fetch("/api/network/request", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ action: action.id, args: argValues, confirm: confirmText }),
      });
      const doc = await response.json();
      if (!response.ok || !doc.ok) throw new Error(doc.error || `HTTP ${response.status}`);
      setPostMsg(`Queued ${action.id} (${doc.request?.id || "?"}). The host applier forwards it to ws24-priv-agent and the result appears here.`);
      setConfirmText("");
      ctrl.reload();
    } catch (e) {
      setPostMsg("Queue failed: " + (e.message || String(e)));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card id="network-hero" variant="outlined"
      sx={{ mb: 2, borderColor: verdict.color === "success" ? "divider" : `${verdict.color}.main` }}>
      <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1}>
          <Box sx={{ minWidth: 0 }}>
            <Typography component="h2" variant="h5">Link diagnosis &amp; controls</Typography>
            <Typography variant="body2" color="text.secondary">
              Hardware, driver, DHCP/gateway, error, message and recovery evidence from the backchannel snapshot; controls are allowlisted and ledgered.
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Chip size="small" color={verdict.color} label={`verdict ${verdict.label}`} />
            <Chip size="small" color={counts.blocker ? "error" : "default"} variant="outlined"
              label={`${counts.blocker} blockers · ${counts.bottleneck} bottlenecks`} />
            <Chip size="small" variant="outlined"
              label={snapshotAge ? `snapshot ${snapshotAge}` : "snapshot unknown"} color={snapshotStale ? "warning" : "default"} />
            <Chip size="small" variant="outlined" color={agent.unit_active === "active" ? "success" : "default"}
              label={`agent ${agent.unit_active || "unknown"}`} />
            <Chip size="small" variant="outlined"
              color={proofState === "recovered" ? "success" : proofState === "failed" ? "error" : "default"}
              label={proofState === "none" ? "no failover proof" : `failover proof ${proofState}`} />
          </Stack>
        </Stack>

        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "repeat(2,minmax(0,1fr))", lg: "repeat(4,minmax(0,1fr))" }, gap: 1.5, mt: 1.5 }}>
          <Tile label="Primary link"
            value={primaryLink ? primaryLink.iface : "none"}
            hint={primaryLink
              ? `${primaryLink.driver || "driver ?"} · ${primaryLink.signal_dbm != null ? primaryLink.signal_dbm + " dBm" : "signal ?"} · metric ${primaryLink.route_metric ?? "?"}${primaryLive?.rtt_ms != null ? ` · RTT ${fmtNum(primaryLive.rtt_ms)} ms` : ""}`
              : "no radio link collected"}
            color={primaryLink && (primaryLink.carrier === 1 || primaryLink.operstate === "up") ? "success.main" : "warning.main"} />
          <Tile label="Radios up" value={`${upLinks}/${links.length}`}
            hint={`${nodes.length} node${nodes.length === 1 ? "" : "s"} · ${knownIfaces.join(", ") || "no interfaces"}`}
            color={upLinks ? "success.main" : "warning.main"} />
          <Tile label="Recovery"
            value={agent.unit_active || "unknown"}
            hint={`last ${agent?.last_result?.action || "none"} rc ${agentRc ?? "?"} · ledger ${recovery.ledger_rows ?? 0} rows`}
            color={agentRc != null && agentRc !== 0 ? "error.main" : "text.primary"} />
          <Tile label="Pressure & messages"
            value={`${resourceIssues.length} resource flag${resourceIssues.length === 1 ? "" : "s"}`}
            hint={`kernel/supplicant messages: ${messageRows.reduce((n, row) => n + row.items.length, 0)} (${messageErrors} error)`}
            color={resourceIssues.length || messageErrors ? "warning.main" : "success.main"} />
        </Box>

        {!backchannel && (
          <Alert severity="info" sx={{ mt: 1.5 }}>
            Backchannel snapshot not loaded yet; link evidence and controls appear when <code>/api/backchannel</code> answers.
          </Alert>
        )}
        {backchannel && !links.length && (
          <Alert severity="info" sx={{ mt: 1.5 }}>
            No link records in the snapshot. Run <code>python3 scripts/maintenance/observability-extras.py --once</code> on the host to collect them.
          </Alert>
        )}

        {nodes.length > 0 && (
          <Box sx={{ mt: 1.75 }}>
            <Typography component="h3" variant="h6">Connection symptoms</Typography>
            {nodes.map((node) => (
              <Box key={node.name} sx={{ mt: 1 }}>
                <Stack direction="row" spacing={0.75} alignItems="center" useFlexGap sx={{ flexWrap: "wrap" }}>
                  <Typography variant="body2" sx={{ fontWeight: 700 }}>{node.name}</Typography>
                  <Chip size="small" variant="outlined" label={node.role || "node"} sx={{ height: 20, fontSize: 10 }} />
                  {routes[node.name]?.[0] && (
                    <>
                      <Chip size="small" variant="outlined" sx={{ height: 20, fontSize: 10 }}
                        label={`default ${routes[node.name][0].iface || "?"}`} />
                      <Chip size="small" variant="outlined" sx={{ height: 20, fontSize: 10 }}
                        label={`via ${routes[node.name][0].gateway || "?"} · m${routes[node.name][0].metric ?? "?"}`} />
                    </>
                  )}
                </Stack>
                {node.links.map((link) => {
                  const liveItem = liveIfaces[link.iface] || null;
                  const symptoms = linkSymptoms(link);
                  return (
                    <Box key={`${node.name}:${link.iface}`} sx={{ mt: 0.75, p: 1.25, border: "1px solid", borderColor: "divider", borderRadius: 1.5, minWidth: 0 }}>
                      <Stack direction="row" spacing={0.75} useFlexGap alignItems="center" sx={{ flexWrap: "wrap" }}>
                        <Typography variant="body2" sx={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", fontWeight: 700 }}>{link.iface}</Typography>
                        {link.primary && <Chip size="small" color="primary" variant="outlined" label="primary" sx={{ height: 20, fontSize: 10 }} />}
                        {link.driver && <Chip size="small" variant="outlined" label={`driver ${link.driver}`} sx={{ height: 20, fontSize: 10 }} />}
                        {link.firmware && link.firmware !== "N/A" && <Chip size="small" variant="outlined" label={`fw ${link.firmware}`} sx={{ height: 20, fontSize: 10 }} />}
                        {link.usb_id && link.usb_id !== ":" && <Chip size="small" variant="outlined" label={`usb ${link.usb_id}`} sx={{ height: 20, fontSize: 10 }} />}
                        {link.usb_authorized === 0 && <Chip size="small" color="error" label="usb unauthorized" sx={{ height: 20, fontSize: 10 }} />}
                        <Chip size="small" variant="outlined" sx={{ height: 20, fontSize: 10 }}
                          label={link.nm_state || link.operstate || "state ?"} />
                      </Stack>
                      <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5, overflowWrap: "anywhere" }}>
                        {link.ssid || "no SSID"} · {link.addr || "no IPv4"} · gw {link.gateway || "—"} · metric {link.route_metric ?? "—"}
                        {link.signal_dbm != null ? ` · signal ${link.signal_dbm} dBm` : ""}
                        {liveItem?.rtt_ms != null ? ` · RTT ${fmtNum(liveItem.rtt_ms)} ms` : ""}
                        {link.tx_retries != null ? ` · retries ${link.tx_retries}${link.retry_ratio != null ? ` (${(link.retry_ratio * 100).toFixed(1)}%)` : ""}` : ""}
                        {` · errors tx ${link.tx_errors ?? "—"} / rx ${link.rx_errors ?? "—"}`}
                        {link.tx_dropped != null ? ` · dropped tx ${link.tx_dropped} / rx ${link.rx_dropped ?? "—"}` : ""}
                      </Typography>
                      <Stack direction="row" spacing={0.5} useFlexGap sx={{ mt: 0.5, flexWrap: "wrap" }}>
                        {symptoms.map(([level, text]) => (
                          <Chip key={`${level}:${text}`} size="small" color={LEVEL_COLOR[level] || "default"}
                            variant={level === "ok" ? "outlined" : "filled"} label={text} sx={{ height: 20, fontSize: 10 }} />
                        ))}
                      </Stack>
                    </Box>
                  );
                })}
              </Box>
            ))}
          </Box>
        )}

        {messageRows.length > 0 && (
          <Box sx={{ mt: 1.75 }}>
            <Typography component="h3" variant="h6">Radio messages</Typography>
            {messageRows.map((row) => (
              <Box key={`${row.node}:${row.kind}`} sx={{ mt: 0.75 }}>
                <Typography variant="caption" color="text.secondary" component="div">
                  {row.node} · {row.kind}{row.available === false ? ` (journal unavailable${row.unavailable ? `: ${row.unavailable}` : ""})` : ` · ${row.items.length} message${row.items.length === 1 ? "" : "s"}`}
                </Typography>
                {row.items.map((item, index) => (
                  <Typography key={index} variant="caption" component="div"
                    color={item.severity === "error" ? "error.main" : "warning.main"} sx={{ fontFamily: "ui-monospace, monospace", fontSize: 10.5, overflowWrap: "anywhere" }}>
                    {item.count > 1 ? `×${item.count} ` : ""}{item.message}
                  </Typography>
                ))}
              </Box>
            ))}
          </Box>
        )}

        <Divider sx={{ my: 1.75 }} />

        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" spacing={1} alignItems={{ xs: "flex-start", md: "center" }}>
          <Box>
            <Typography component="h3" variant="h6">Recovery ledger</Typography>
            <Typography variant="caption" color="text.secondary" component="div">
              ws24-priv-agent rows from <code>{recovery.ledger_path || "/var/lib/ws24/ledger.jsonl"}</code>
              {recovery.last_result?.finished ? ` · last result ${recovery.last_result.finished}` : ""}
            </Typography>
          </Box>
          <Chip size="small" variant="outlined" label={`${recovery.ledger_rows ?? 0} rows`} />
        </Stack>
        {ledgerTail.length === 0 && (
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>No ledger rows collected yet.</Typography>
        )}
        {ledgerTail.slice(-5).reverse().map((row, index) => (
          <Typography key={`${row.id || index}`} variant="caption" component="div" sx={{ fontFamily: "ui-monospace, monospace", fontSize: 10.5, overflowWrap: "anywhere" }}>
            {row.ts || "?"} · {row.action || "?"} · rc {row.rc ?? "?"}{row.duration_s != null ? ` · ${row.duration_s}s` : ""}{row.requested_by ? ` · ${row.requested_by}` : ""}
          </Typography>
        ))}

        <Divider sx={{ my: 1.75 }} />

        <Box id="network-controls" sx={{ scrollMarginTop: 80 }}>
        <Typography component="h3" variant="h6">Queue an allowlisted action</Typography>
        <Typography variant="caption" color="text.secondary" component="div">
          The dashboard validates and queues it; a host path unit forwards it to ws24-priv-agent, which executes a fixed argv template and appends a ledger row. No shell, no password prompt.
        </Typography>
        {ctrl.error && <Alert severity="warning" sx={{ mt: 1 }}>Control API unavailable: {ctrl.error}</Alert>}
        {pending && (
          <Alert severity="info" sx={{ mt: 1 }}>
            Pending {request?.action || "request"} ({request?.id || "?"}) since {ageText(request?.requested_at) || "?"}. A new action can be queued after the host applier consumes it.
          </Alert>
        )}
        {result && (
          <Alert severity={result.rc === 0 ? "success" : result.rejected ? "warning" : "error"} sx={{ mt: 1 }}>
            Last result: {result.action || "?"} rc {result.rc ?? "?"} · {result.duration_s != null ? `${result.duration_s}s · ` : ""}{result.finished || "?"}
            {result.out ? <Typography variant="caption" component="div" sx={{ fontFamily: "ui-monospace, monospace", whiteSpace: "pre-wrap", mt: 0.5 }}>{String(result.out).slice(-600)}</Typography> : null}
            {result.err ? <Typography variant="caption" component="div" color="error.main" sx={{ fontFamily: "ui-monospace, monospace", whiteSpace: "pre-wrap" }}>{String(result.err).slice(-400)}</Typography> : null}
          </Alert>
        )}
        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "minmax(0,1fr) minmax(0,1fr)" }, gap: 1.25, mt: 1.25, "& .MuiSelect-select": { minHeight: "44px !important", boxSizing: "border-box" } }}>
          <TextField select size="small" label="Action" value={actionId} onChange={(event) => chooseAction(event.target.value)}
            helperText={action?.description || "Choose an allowlisted action."}>
            {actions.map((item) => (
              <MenuItem key={item.id} value={item.id}>{item.label} ({item.id})</MenuItem>
            ))}
          </TextField>
          {action && Object.entries(action.args || {}).map(([key, spec]) => (
            <TextField key={key} size="small" label={spec.label || key}
              value={argValues[key] || ""}
              onChange={(event) => setArgValues((prev) => ({ ...prev, [key]: event.target.value }))}
              required={Boolean(spec.required)}
              helperText={`${spec.help || spec.kind}${spec.kind === "iface" && knownIfaces.length ? ` Known: ${knownIfaces.join(", ")}.` : ""}`} />
          ))}
          <TextField size="small" label="Typed confirmation" value={confirmText}
            onChange={(event) => setConfirmText(event.target.value)}
            error={Boolean(confirmText) && confirmText !== actionId}
            helperText={actionId ? `Type exactly: ${actionId}` : "Select an action first."}
            sx={{ "& input": { minHeight: 44, boxSizing: "border-box" } }} />
          <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center" }}>
            <Button size="small" variant="contained" onClick={queue}
              disabled={!action || confirmText !== actionId || pending || busy} sx={{ minHeight: 44 }}>
              {busy ? "Queuing…" : "Queue action"}
            </Button>
            <Button size="small" variant="outlined" onClick={() => ctrl.reload()} sx={{ minHeight: 44 }}>Refresh</Button>
            {action?.reversible && <Typography variant="caption" color="text.secondary">Reversible: {action.reversible}</Typography>}
          </Stack>
        </Box>
        {postMsg && <Typography variant="caption" component="div" sx={{ mt: 1 }} color={postMsg.startsWith("Queue failed") ? "error.main" : "text.secondary"}>{postMsg}</Typography>}
        </Box>
        {data?.devices?.length ? (
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1.25, overflowWrap: "anywhere" }}>
            Device-manager policy rows: {data.devices.map((dev) => `${dev.iface || dev.permanent_mac}=metric ${dev.metric ?? "?"}${Number(dev.enabled) === 0 ? " disabled" : ""}${dev.recover_methods ? ` [${dev.recover_methods}]` : ""}`).join(" · ")}
          </Typography>
        ) : null}
      </CardContent>
    </Card>
  );
}
