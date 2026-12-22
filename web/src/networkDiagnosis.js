export const LEVEL_COLOR = { blocker: "error", bottleneck: "warning", warning: "warning", info: "default", ok: "success" };

export function linkSymptoms(link) {
  const out = [];
  if (!link || typeof link !== "object") return [["ok", "no link record"]];
  const connected = /connected/i.test(String(link.nm_state || "")) || link.carrier === 1;
  const primary = Boolean(link.primary);
  if (link.operstate && link.operstate !== "up") out.push([primary ? "blocker" : "info", `link ${link.operstate}`]);
  if (link.usb_authorized === 0) out.push(["blocker", "USB not authorized"]);
  if (connected && !link.addr) out.push([primary ? "blocker" : "warning", "no IPv4 address (DHCP?)"]);
  if (connected && !link.gateway) out.push([primary ? "bottleneck" : "warning", "no default gateway"]);
  if (link.signal_dbm != null && link.signal_dbm < -70) out.push(["bottleneck", `signal ${link.signal_dbm} dBm`]);
  if (link.retry_ratio != null && link.retry_ratio > 0.1) out.push(["bottleneck", `retry ratio ${(link.retry_ratio * 100).toFixed(1)}%`]);
  if (link.error_total > 0) out.push(["bottleneck", `tx/rx errors ${link.error_total}`]);
  if (link.tx_failed > 0) out.push(["bottleneck", `tx failed ${link.tx_failed}`]);
  if (link.tx_dropped > 100) out.push(["warning", `tx dropped ${link.tx_dropped}`]);
  if (link.beacon_loss > 50) out.push(["warning", `beacon loss ${link.beacon_loss}`]);
  if (link.power_save && link.power_save !== "off") out.push(["info", `power save ${link.power_save}`]);
  if (!out.length) out.push(["ok", "no symptoms"]);
  return out;
}

export function summarizeLinks(links) {
  const counts = { blocker: 0, bottleneck: 0, warning: 0, info: 0 };
  for (const link of Array.isArray(links) ? links : []) {
    for (const [level] of linkSymptoms(link)) {
      if (counts[level] != null) counts[level] += 1;
    }
  }
  const list = Array.isArray(links) ? links : [];
  return {
    counts,
    upLinks: list.filter((link) => link && (link.carrier === 1 || link.operstate === "up")).length,
  };
}

export function messageRows(messages) {
  const rows = [];
  for (const [node, groups] of Object.entries(messages || {})) {
    for (const [kind, group] of Object.entries(groups || {})) {
      const items = Array.isArray(group?.items) ? group.items : [];
      if (items.length || group?.available === false) {
        rows.push({ node, kind, available: group.available, unavailable: group.unavailable, items });
      }
    }
  }
  return rows;
}

export function heroVerdict({ counts, messageErrors = 0, resourceIssues = 0, proofState = "none", agentRc = null, snapshotStale = false }) {
  if (counts?.blocker) return { color: "error", label: "blocked" };
  if (counts?.bottleneck) return { color: "warning", label: "attention" };
  if (messageErrors || resourceIssues || proofState === "failed" || (agentRc != null && agentRc !== 0) || snapshotStale) {
    return { color: "warning", label: "watch" };
  }
  return { color: "success", label: "healthy" };
}
