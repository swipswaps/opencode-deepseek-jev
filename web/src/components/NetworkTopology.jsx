import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Divider,
  Stack,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
  useMediaQuery,
  useTheme,
} from "@mui/material";
import { useD3 } from "../d3Loader.js";
import { useNetworkLive, liveKey, refreshNetworkLive } from "../useNetworkLive.js";
import { linkSymptoms } from "../networkDiagnosis.js";
import "../network.css";

function fmtNum(v, digits = 1) {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return v.toFixed(digits);
}

function shortText(value, max = 24) {
  const text = String(value ?? "");
  return text.length > max ? text.slice(0, max - 1) + "…" : text;
}

function fmtClock(ms) {
  if (!ms) return "—";
  try {
    return new Date(ms).toLocaleTimeString(undefined, { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch {
    return String(ms);
  }
}

function numberOrNull(value) {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function toMbps(info) {
  if (!info || (info.rx_bps == null && info.tx_bps == null)) return null;
  return ((Number(info.rx_bps || 0) + Number(info.tx_bps || 0)) * 8) / 1e6;
}

const LEVEL_RANK = { blocker: 0, bottleneck: 1, policy: 2, diagnostic: 3 };
const LEVEL_LABEL = { blocker: "Blocker", bottleneck: "Bottleneck", policy: "Policy", diagnostic: "Diagnostic" };
const LENS_LABEL = { health: "Health", signal: "Signal", rtt: "RTT", throughput: "Throughput" };

function rustdeskInfo(rd, ip) {
  const port = Number(rd?.port) || 21120;
  const address = rd?.address || (ip ? `${ip}:${port}` : "");
  const installed = Boolean(rd?.installed || rd?.version);
  const version = rd?.version || "";
  const service = rd?.service || "unknown";
  const reachable = Boolean(rd?.reachable);
  const label = reachable ? "reachable" : installed ? "unreachable" : "not installed";
  return { address, installed, version, service, reachable, label, port };
}

function lensKey(lens) {
  if (lens === "signal") return "sig_";
  if (lens === "rtt") return "rtt_";
  if (lens === "throughput") return "rate_";
  return "sig_";
}

function deriveSpark(history, lens, iface) {
  const key = lensKey(lens) + liveKey(iface);
  return (history || []).slice(-36)
    .map((row) => row[key])
    .filter((v) => typeof v === "number" && Number.isFinite(v));
}

function toneForLevels(levels) {
  if (levels.includes("blocker")) return "error";
  if (levels.includes("bottleneck")) return "warning";
  return "success";
}

function buildGraph(data, live, history, lens, backchannel) {
  const settings = Object.fromEntries((data?.settings || []).map((s) => [s.key, s.value]));
  const topology = data?.topology;
  const localMeshIp = topology?.local_mesh_ip || "";
  const topoNodes = Array.isArray(topology?.nodes) ? topology.nodes : [];
  const localRustdesk = (topoNodes.find((n) => n.mesh_ip === localMeshIp)?.rustdesk) || {};
  const liveIfaces = live?.ifaces || {};
  const snapByName = {};
  for (const item of data?.interfaces || []) snapByName[item.iface] = item;
  const names = Object.keys(liveIfaces).length
    ? Object.keys(liveIfaces).sort()
    : (data?.interfaces || []).map((item) => item.iface).sort();
  const devByIface = {};
  for (const dev of data?.devices || []) {
    if (dev.iface) devByIface[dev.iface] = dev;
  }
  const diagByIface = {};
  for (const link of (Array.isArray(backchannel?.links) ? backchannel.links : [])) {
    if (link?.iface && (!link.node || link.node === "ws24")) diagByIface[link.iface] = link;
  }
  const bcMessages = backchannel?.link_messages?.ws24 || {};
  const msgSummary = (kind) => {
    const group = bcMessages[kind] || {};
    const items = Array.isArray(group.items) ? group.items : [];
    return { available: group.available, total: group.total ?? items.length,
             errors: items.filter((item) => item.severity === "error").length,
             items };
  };
  const kernelMsgs = msgSummary("kernel");
  const wpaMsgs = msgSummary("supplicant");
  const recovery = backchannel?.recovery || {};
  const agent = backchannel?.agent || {};
  const agentLast = agent.last_result || {};
  const ledgerTail = Array.isArray(recovery.ledger_tail) ? recovery.ledger_tail : [];
  const LEVEL_MAP = { blocker: "blocker", bottleneck: "bottleneck", warning: "diagnostic", info: "policy" };
  const issues = [];
  let seq = 0;
  const addIssue = (level, nodeId, iface, title, evidence, solution) => {
    const key = `${nodeId}:${title}:${seq++}`;
    issues.push({ key, level, nodeId, iface: iface || "", title, evidence, solution });
  };

  const ifaceNodes = [];
  for (const name of names) {
    const raw = liveIfaces[name] || null;
    const snapWrap = snapByName[name] || null;
    const snap = snapWrap?.latest || null;
    const src = raw || snap || {};
    const dev = devByIface[name] || null;
    const connected = raw ? Boolean(raw.connected) : Boolean(src.connected);
    const gwUp = raw ? Boolean(raw.gw_up) : Boolean(src.gw_up);
    const gw = raw?.gw || src.gw || src.route || "";
    const state = raw?.state || (src.wifi ? String(src.wifi) : connected ? "connected" : "down");
    const ssid = raw?.ssid || src.ssid || "";
    const connection = raw?.connection || dev?.profile || "";
    const signal = numberOrNull(raw?.signal_dbm);
    const rtt = numberOrNull(raw?.rtt_ms);
    const mbps = raw ? toMbps(raw) : null;
    const retries = numberOrNull(raw?.tx_retries);
    const failed = numberOrNull(raw?.tx_failed);
    const beaconLoss = numberOrNull(raw?.beacon_loss);
    const txBitrate = numberOrNull(raw?.tx_bitrate_mbps);
    const freq = numberOrNull(raw?.freq_mhz);
    const powerSave = raw?.power_save || src.power_save || "—";
    const rxDropDelta = numberOrNull(raw?.rx_drop_delta);
    const txDropDelta = numberOrNull(raw?.tx_drop_delta);
    const levels = [];
    const note = (level, title, evidence, solution) => {
      levels.push(level);
      addIssue(level, `iface:${name}`, name, title, evidence, solution);
    };
    const methods = dev?.recover_methods || "connect";
    const devPolicy = dev
      ? `role=${dev.role || "—"} metric=${dev.metric ?? "—"} enabled=${dev.enabled ?? "—"} cap=${fmtNum(Number(dev.rate_max_mbps || 0), 1)} Mbps`
      : "no device-manager policy row";

    if (raw) {
      if (!connected) {
        note("blocker", "Radio disconnected",
          `nmcli state=${state}`,
          `Link-down dispatcher / 30s timer runs recover: reconnect the stored profile, then try allowed resets (${methods}).`);
      } else if (!gwUp) {
        note("blocker", `Gateway ${gw || "?"} unreachable`,
          "nmcli reports connected; bounded gateway ping is down",
          "Connected gateway loss is diagnostic to recover; run restore/reset if it persists and check the gateway.");
      }
      if (failed != null && failed > 0) {
        note("bottleneck", "Transmit failures",
          `tx_failed=${failed}`,
          "recover/optimize reapplies rate cap and power save after reconnect; reset follows allowed methods if the link fails.");
      }
      if (retries != null && retries > 10) {
        note("bottleneck", "High retry count",
          `tx_retries=${retries} (>10)`,
          "optimize/dispatcher applies the stored rate cap and power_save policy to stabilize the link.");
      }
      if (rtt != null && rtt > 100) {
        note("bottleneck", "Slow gateway RTT",
          `RTT ${fmtNum(rtt, 1)} ms (>100 ms)`,
          "Latency is diagnostic; failover relies on link/gateway loss, not RTT alone. Inspect gateway or Wi-Fi airtime.");
      }
      if (signal != null && signal < -70) {
        note("bottleneck", "Weak radio signal",
          `signal ${fmtNum(signal, 0)} dBm (<-70 dBm)`,
          "Secondary radio can take over if the primary drops; reposition radios/AP or use metric failover.");
      }
      if (powerSave && powerSave !== "off") {
        note("policy", "Power save enabled",
          `power_save=${powerSave}`,
          "optimize and the 30s recover timer reapply power_save off from the device policy.");
      }
      if (beaconLoss != null && beaconLoss > 50) {
        note("diagnostic", "Cumulative beacon loss",
          `beacon_loss=${beaconLoss} (station counter)`,
          "Diagnostic cumulative count, not a rate: it does not trigger recovery; compare over time or use link-lab evidence.");
      }
      if ((rxDropDelta || 0) > 0 || (txDropDelta || 0) > 0) {
        note("diagnostic", "Drop counter delta",
          `rx +${rxDropDelta || 0} / tx +${txDropDelta || 0}`,
          "Diagnostic delta only; recovery reacts to nmcli disconnected or hardware absent.");
      }
    } else if (snap) {
      if (!connected) note("blocker", "Last snapshot disconnected", `snapshot connected=false`, "Check hardware and run recover/reset from policy.");
      if (connected && !gwUp) note("blocker", "Last snapshot gateway down", `snapshot gw_ping=${src.gw_ping || "down"}`, "Check gateway; run recover/restore when the link is down.");
    } else {
      note("diagnostic", "No live or snapshot sample", "interface index exists without samples", "Check net-live.service and syswatch sampling.");
    }

    if (dev) {
      if (Number(dev.enabled) === 0) {
        note("blocker", "Disabled in device-manager DB", "enabled=0", "Set enabled=1 in the devices table and run restore to return it to service.");
      }
      if (dev.last_error) {
        note("bottleneck", "Last recovery error", String(dev.last_error).slice(0, 120),
          `Run recover then reset if hardware remains absent; allowed methods: ${methods}.`);
      }
      const cap = Number(dev.rate_max_mbps || 0);
      if (cap > 0) {
        note("policy", "Rate cap active", `rate_max_mbps=${fmtNum(cap, 1)}`,
          "optimize and the NetworkManager up dispatcher cap legacy 2.4 rates to the stored limit for stability.");
      }
      if (Number(dev.autoconnect) === 0) {
        note("policy", "Standby profile (autoconnect off)", devPolicy,
          "Metric ordering drives failover; recover can activate the profile when another radio drops.");
      }
    }

    const diag = diagByIface[name] || null;
    if (diag) {
      for (const [level, text] of linkSymptoms(diag)) {
        const mapped = LEVEL_MAP[level];
        if (!mapped || mapped === "policy") continue;
        note(mapped, `Link: ${text}`,
          `${name}${diag.ssid ? ` · ${diag.ssid}` : ""} · ${diag.source || "collector"}`,
          mapped === "blocker"
            ? "A radio carrying (or meant to carry) traffic is down. Check USB authorization, the stored profile, and the recovery policy; use the allowlisted controls."
            : "Diagnostic evidence from the link collector; confirm with the driver/station counters and the recovery policy.");
      }
    }
    const tone = toneForLevels(levels);
    const edgeLens = lens === "health"
      ? (connected ? (gwUp ? "associated" : "gw down") : "disconnected")
      : lens === "signal"
        ? (signal != null ? `${fmtNum(signal, 0)} dBm` : "signal n/a")
        : lens === "rtt"
          ? (rtt != null ? `${fmtNum(rtt, 1)} ms` : "RTT n/a")
          : (mbps != null ? `${fmtNum(mbps, 2)} Mbps` : "rate n/a");
    const lensLine = lens === "signal"
      ? `${signal != null ? fmtNum(signal, 0) + " dBm" : "signal —"}${signal != null && signal < -70 ? " · weak" : ""}`
      : lens === "rtt"
        ? `${rtt != null ? fmtNum(rtt, 1) + " ms" : "RTT —"}${rtt != null && rtt > 100 ? " · slow" : ""}`
        : lens === "throughput"
          ? `${mbps != null ? fmtNum(mbps, 2) + " Mbps" : "rate —"} · retries ${retries ?? "—"}`
          : `${signal != null ? fmtNum(signal, 0) + " dBm" : "—"} · RTT ${rtt != null ? fmtNum(rtt, 1) + " ms" : "—"}`;
    const tooltipLines = [
      `state ${state} · connected ${connected ? "yes" : "no"} · gateway ${gwUp ? "up" : "down"}`,
      `SSID ${ssid || "—"}${connection ? ` · profile ${connection}` : ""}`,
      signal != null ? `signal ${fmtNum(signal, 0)} dBm` : null,
      rtt != null ? `gateway RTT ${fmtNum(rtt, 1)} ms` : null,
      mbps != null ? `throughput ${fmtNum(mbps, 2)} Mbps (rx+tx)` : null,
      txBitrate != null ? `tx bitrate ${fmtNum(txBitrate, 1)} Mbps` : null,
      retries != null || failed != null ? `retries / failed ${retries ?? "—"} / ${failed ?? "—"}` : null,
      beaconLoss != null ? `beacon loss ${beaconLoss} (cumulative)` : null,
      powerSave ? `power save ${powerSave}` : null,
      dev ? `policy ${devPolicy}` : null,
    ].filter(Boolean);
    const details = [
      ["interface", name],
      ["state", state],
      ["connected", connected ? "yes" : "no"],
      ["SSID", ssid || "—"],
      ["profile", connection || "—"],
      ["gateway", `${gw || "—"} (${gwUp ? "up" : "down"})`],
      ["signal", signal != null ? `${fmtNum(signal, 0)} dBm` : "—"],
      ["gateway RTT", rtt != null ? `${fmtNum(rtt, 1)} ms` : "—"],
      ["throughput", mbps != null ? `${fmtNum(mbps, 2)} Mbps` : "—"],
      ["tx bitrate", txBitrate != null ? `${fmtNum(txBitrate, 1)} Mbps` : "—"],
      ["retries / failed", `${retries ?? "—"} / ${failed ?? "—"}`],
      ["beacon loss", beaconLoss != null ? `${beaconLoss} cumulative` : "—"],
      ["power save", powerSave || "—"],
      ["frequency", freq != null ? `${fmtNum(freq, 0)} MHz` : "—"],
      ["policy", dev ? devPolicy : "—"],
      ["recover methods", dev?.recover_methods || "—"],
      ["last action", dev?.last_action || "—"],
      ["last error", dev?.last_error || "—"],
    ];
    if (diag) {
      details.push(
        ["driver", diag.driver || "—"],
        ["firmware", diag.firmware || "—"],
        ["USB", diag.usb_id && diag.usb_id !== ":" ? `${diag.usb_id} · auth ${diag.usb_authorized ?? "?"} · ${diag.usb_speed ?? "?"} Mbps` : "not USB"],
        ["DHCP address", diag.addr || "—"],
        ["gateway / metric", `${diag.gateway || "—"} / ${diag.route_metric ?? "—"}`],
        ["retry ratio", diag.retry_ratio != null ? `${(diag.retry_ratio * 100).toFixed(1)}% (${diag.tx_retries ?? "?"} retries)` : "—"],
        ["tx/rx errors", `${diag.tx_errors ?? "—"} / ${diag.rx_errors ?? "—"}`],
        ["tx/rx dropped", `${diag.tx_dropped ?? "—"} / ${diag.rx_dropped ?? "—"}`],
        ["NM state", diag.nm_state || "—"],
      );
      tooltipLines.push(
        `driver ${diag.driver || "?"} · fw ${diag.firmware || "?"}${diag.usb_id && diag.usb_id !== ":" ? ` · usb ${diag.usb_id} auth ${diag.usb_authorized ?? "?"}` : ""}`,
        `DHCP ${diag.addr || "?"} · gw ${diag.gateway || "?"} · metric ${diag.route_metric ?? "?"}`,
        `retry ratio ${diag.retry_ratio != null ? (diag.retry_ratio * 100).toFixed(1) + "%" : "?"} · errors tx/rx ${diag.tx_errors ?? "?"}/${diag.rx_errors ?? "?"}`,
      );
    }
    const methodCount = String(dev?.recover_methods || "connect").split(",").filter(Boolean).length;
    const capVal = Number(dev?.rate_max_mbps || 0);
    const policyLine = dev
      ? `m${dev.metric ?? "—"} · ${methodCount} method${methodCount === 1 ? "" : "s"}${capVal > 0 ? ` · ≤${fmtNum(capVal)} Mbps` : ""}`
      : "no policy row";
    const extraLine = `${retries ?? "—"}/${failed ?? "—"} retries/failed · beacon ${beaconLoss ?? "—"} · ps ${powerSave || "—"}`;
    ifaceNodes.push({
      id: `iface:${name}`, kind: "iface", iface: name, title: name,
      subtitle: `${state} · ${connection || ssid || "no profile"}`,
      meta: lensLine, tone, levels, edgeLens, liveItem: raw, connected: Boolean(connected),
      extraLine,
      spark: raw ? deriveSpark(history, lens, name) : [],
      tooltipLines, details, policy: dev, policyLine,
      sortTone: levels.includes("blocker") ? "error" : levels.includes("bottleneck") ? "warning" : "success",
    });
  }

  const connectedCount = ifaceNodes.filter((n) => (n.liveItem ? n.liveItem.connected : true)).length;
  const gatewayDown = Object.values(liveIfaces).some((info) => info.connected && !info.gw_up);
  const rtts = ifaceNodes.map((n) => numberOrNull(n.liveItem?.rtt_ms)).filter((v) => v != null);
  const gatewayRtt = rtts.length ? Math.min(...rtts) : null;
  const hostMetrics = live?.host_metrics || {};
  const summary = data?.summary || {};
  const hostLevels = [];
  if (summary.io_full_max != null && summary.io_full_max > 30) {
    hostLevels.push("bottleneck");
    addIssue("bottleneck", "host", "", "Host IO pressure peak",
      `max ${fmtNum(summary.io_full_max)}% · avg ${fmtNum(summary.io_full_avg)}%`,
      "Inspect D-state processes and recent io-stall events; host IO can delay telemetry and recovery timers.");
  }
  if (summary.load1_max != null && summary.load1_max > 20) {
    hostLevels.push("bottleneck");
    addIssue("bottleneck", "host", "", "Host load peak",
      `max ${fmtNum(summary.load1_max)} · avg ${fmtNum(summary.load1_avg)}`,
      "Check CPU saturation; high load delays probes and control-plane tasks.");
  }
  const ioStallCount = numberOrNull((data?.event_counts || []).find((c) => c.kind === "io-stall")?.count);
  const wifiDownCount = numberOrNull((data?.event_counts || []).find((c) => c.kind === "wifi-down")?.count);
  for (const [label, summary] of (([["Kernel", kernelMsgs], ["Supplicant", wpaMsgs]]))) {
    if (!summary.errors) continue;
    hostLevels.push("bottleneck");
    addIssue("bottleneck", "host", "", `${label} radio errors`,
      `${summary.errors} error message${summary.errors === 1 ? "" : "s"} of ${summary.total} grouped`,
      `Read the grouped messages in the hero ("Radio messages") or run journalctl; a driver reset can drop the link, and the recovery timer reconnects it.`);
  }
  const hostRustdesk = rustdeskInfo(localRustdesk, localMeshIp);
  const host = {
    id: "host", kind: "host", title: live?.host || "local host",
    subtitle: localMeshIp ? `${localMeshIp} · local host` : "network control host",
    meta: `${names.length} radios · ${ifaceNodes.filter((n) => n.tone !== "success").length} issues`,
    tone: hostLevels.length ? "warning" : "primary", levels: hostLevels,
    spark: [],
    tooltipLines: [
      `host ${live?.host || "—"}${localMeshIp ? ` · mesh_ip ${localMeshIp}` : ""} · live ${live?.available ? "available" : "unavailable"}`,
      `load1 ${fmtNum(numberOrNull(hostMetrics.load1), 2)} · IO pressure ${fmtNum(numberOrNull(hostMetrics.io_full), 2)}%`,
      `mem avail ${fmtNum((hostMetrics.mem_avail_kb || 0) / 1048576, 2)} GB · D-state ${hostMetrics.dstate ?? "—"}`,
      `interfaces ${connectedCount}/${names.length} online`,
      `RustDesk ${hostRustdesk.address || "—"} · ${hostRustdesk.label}${hostRustdesk.version ? ` · v${hostRustdesk.version}` : ""}`,
      `kernel messages ${kernelMsgs.total} (${kernelMsgs.errors} error) · supplicant ${wpaMsgs.total} (${wpaMsgs.errors} error)`,
    ],
    details: [
      ["host", live?.host || "—"],
      ["mesh_ip", localMeshIp || "—"],
      ["RustDesk", `${hostRustdesk.address || "—"} · ${hostRustdesk.label}${hostRustdesk.version ? ` · v${hostRustdesk.version}` : ""}`],
      ["live source", live?.source || "live.json"],
      ["live updated", fmtClock(live?.ts_ms)],
      ["live age", live?.age_ms != null ? `${live.age_ms} ms` : "—"],
      ["interfaces online", `${connectedCount}/${names.length}`],
      ["load 1m", fmtNum(numberOrNull(hostMetrics.load1), 2)],
      ["IO pressure", `${fmtNum(numberOrNull(hostMetrics.io_full), 2)}%`],
      ["mem available", `${fmtNum(Number(hostMetrics.mem_avail_kb || 0) / 1048576, 2)} GB`],
      ["swap used", `${fmtNum(Number(hostMetrics.swap_used_kb || 0) / 1048576, 2)} GB`],
      ["D-state processes", String(hostMetrics.dstate ?? "—")],
      ["historical events", `wifi-down ${wifiDownCount ?? "—"} · io-stall ${ioStallCount ?? "—"}`],
      ["kernel messages", `${kernelMsgs.total} total · ${kernelMsgs.errors} error${kernelMsgs.available === false ? " · journal unavailable" : ""}`],
      ["supplicant messages", `${wpaMsgs.total} total · ${wpaMsgs.errors} error${wpaMsgs.available === false ? " · journal unavailable" : ""}`],
      ["grouped kernel", (kernelMsgs.items[0]?.message || "—").slice(0, 90)],
    ],
  };

  const recoveryLevels = [];
  if (agentLast.rc != null && agentLast.rc !== 0) recoveryLevels.push("bottleneck");
  const recoveryTone = recoveryLevels.length ? "warning"
    : agent.unit_active === "active" ? "success" : "info";
  const recoveryNode = {
    id: "recovery", kind: "recovery", title: "ws24-priv-agent",
    subtitle: `${agent.unit_active || "unknown"} · queue ${agent.queue ?? 0} · results ${agent.results ?? 0}`,
    meta: agentLast.action ? `last ${agentLast.action} rc ${agentLast.rc}` : "awaiting first action",
    tone: recoveryTone, levels: recoveryLevels, spark: [],
    tooltipLines: [
      `root request agent · ${agent.unit_active || "unknown"}`,
      `queue ${agent.queue ?? 0} · results ${agent.results ?? 0} · ledger ${recovery.ledger_rows ?? 0} rows`,
      `last ${agentLast.action || "none"} rc ${agentLast.rc ?? "?"} · ${agentLast.finished || "?"}`,
      "controls below: allowlisted actions with typed confirmation",
    ],
    details: [
      ["unit", "ws24-priv-agent.path"],
      ["state", agent.unit_active || "unknown"],
      ["queue", String(agent.queue ?? 0)],
      ["results", String(agent.results ?? 0)],
      ["ledger rows", String(recovery.ledger_rows ?? 0)],
      ["last action", agentLast.action || "—"],
      ["last rc", String(agentLast.rc ?? "—")],
      ["last finished", agentLast.finished || "—"],
      ["ledger tail", ledgerTail.slice(-3).map((row) => `${row.action || "?"} rc ${row.rc ?? "?"}`).join(" · ") || "—"],
    ],
    policy: null, policyLine: "",
  };

  const ssid = ifaceNodes.map((n) => n.liveItem?.ssid).find(Boolean) || settings["wifi.ssid"] || "Wi-Fi";
  const bssid = settings["wifi.bssid"] || "—";
  const band = settings["wifi.band"] || "—";
  const freqs = [...new Set(ifaceNodes.map((n) => numberOrNull(n.liveItem?.freq_mhz)).filter((v) => v != null))];
  const apTone = ifaceNodes.some((n) => n.tone === "error") ? "error" : ifaceNodes.some((n) => n.tone === "warning") ? "warning" : "success";
  const apLevels = ifaceNodes.flatMap((n) => n.levels);
  const ap = {
    id: "ap", kind: "ap", title: ssid,
    subtitle: `AP · ${band} · ${freqs.length ? freqs.join("/") + " MHz" : "frequency —"}`,
    meta: `BSSID ${shortText(bssid, 23)}`,
    tone: apTone, levels: apLevels, spark: [],
    tooltipLines: [
      `SSID ${ssid} · band ${band}`,
      `BSSID ${bssid}`,
      `frequency ${freqs.length ? freqs.join("/") + " MHz" : "—"}`,
      `radios associated ${ifaceNodes.filter((n) => !Boolean(n.liveItem ? !n.liveItem.connected : false)).length}/${names.length}`,
      `historical wifi-down ${wifiDownCount ?? "—"}`,
    ],
    details: [
      ["SSID", ssid],
      ["BSSID", bssid],
      ["band", band],
      ["frequency", freqs.length ? freqs.join("/") + " MHz" : "—"],
      ["radios", `${ifaceNodes.length}`],
      ["historical wifi-down", String(wifiDownCount ?? "—")],
    ],
  };

  const gwIp = ifaceNodes.map((n) => n.liveItem?.gw).find(Boolean)
    || ifaceNodes.map((n) => n.policy).find(Boolean)?.iface && "" || "—";
  const gateway = {
    id: "gateway", kind: "gateway", title: gwIp || "gateway",
    subtitle: gatewayDown ? "gateway unreachable" : "default gateway",
    meta: gatewayRtt != null ? `RTT ${fmtNum(gatewayRtt, 1)} ms · ${connectedCount} radios` : "RTT unavailable",
    tone: gatewayDown ? "error" : "success", levels: gatewayDown ? ["blocker"] : [], spark: [],
    tooltipLines: [
      `gateway ${gwIp || "—"} · ${gatewayDown ? "unreachable on a connected radio" : "reachable"}`,
      gatewayRtt != null ? `best RTT ${fmtNum(gatewayRtt, 1)} ms` : "RTT unavailable",
      `gateway up history ${summary.gw_up_pct ?? "—"}%`,
      `connected radios ${connectedCount}/${names.length}`,
    ],
    details: [
      ["gateway", gwIp || "—"],
      ["reachable now", gatewayDown ? "no" : "yes"],
      ["best RTT", gatewayRtt != null ? `${fmtNum(gatewayRtt, 1)} ms` : "—"],
      ["historical gateway up", `${summary.gw_up_pct ?? "—"}%`],
      ["connected radios", `${connectedCount}/${names.length}`],
    ],
  };

  let mesh = null;
  let meshProbed = false;
  let meshUp = false;
  let meshDown = false;
  let meshRtt = null;
  const liveMesh = live?.mesh && typeof live.mesh === "object" ? live.mesh : null;
  const settingMeshTarget = (settings["nebula.lighthouse_mesh"] || "").trim();
  const meshTarget = (liveMesh?.target || settingMeshTarget || "").trim();
  if (meshTarget) {
    meshProbed = Boolean(liveMesh?.probed);
    meshUp = meshProbed && liveMesh?.up === true;
    meshDown = meshProbed && liveMesh?.up === false;
    meshRtt = numberOrNull(liveMesh?.rtt_ms);
    const meshReason = liveMesh?.reason || (meshProbed ? "no reply" : "probe missing from live.json");
    const meshMeta = meshProbed
      ? (meshUp ? `measured · RTT ${fmtNum(meshRtt, 1)} ms` : "measured · unreachable")
      : "probe not provisioned";
    mesh = {
      id: "mesh", kind: "mesh", title: "Nebula lighthouse", subtitle: meshTarget,
      meta: meshMeta,
      tone: meshProbed ? (meshUp ? "success" : "error") : "info",
      levels: meshDown ? ["bottleneck"] : [],
      spark: [],
      tooltipLines: [
        `target ${meshTarget} · ${meshProbed ? (meshUp ? "measured reachable" : "measured unreachable") : "probe not provisioned"}`,
        meshProbed ? (meshRtt != null ? `bounded ping RTT ${fmtNum(meshRtt, 1)} ms` : `bounded ping: ${meshReason}`) : "Run net-live.py --once or restart net-live.service to add the mesh probe to live.json.",
        `source ${meshProbed ? `live.json · ${liveMesh?.source || "net-live.py"}${liveMesh?.fallback ? ` · ${liveMesh.fallback}` : ""}` : "settings.nebula.lighthouse_mesh"}`,
        `query interval ${settings["nebula.query_interval"] || "—"} · try interval ${settings["nebula.try_interval"] || "—"}`,
      ],
      details: [
        ["target", meshTarget],
        ["measurement", meshProbed ? (meshUp ? "bounded ping: up" : "bounded ping: down") : "not provisioned"],
        ["rtt", meshRtt != null ? `${fmtNum(meshRtt, 1)} ms` : "—"],
        ["source", meshProbed ? `live.json · ${liveMesh?.source || "net-live.py"}` : "settings.nebula.lighthouse_mesh"],
        ["method", liveMesh?.method || (meshProbed ? "icmp" : "—")],
        ["fallback", liveMesh?.fallback || "—"],
        ["reason", meshProbed ? (meshUp ? "reachable" : meshReason) : meshReason],
        ["query interval", settings["nebula.query_interval"] || "—"],
        ["try interval", settings["nebula.try_interval"] || "—"],
      ],
    };
    if (meshDown) {
      addIssue("bottleneck", "mesh", "", "Mesh lighthouse unreachable",
        `target ${meshTarget} did not answer bounded ping${meshReason ? ` (${meshReason})` : ""}`,
        "Check the Nebula route/tunnel or nebula.lighthouse_mesh setting; fix and run net-live.py --once to verify.");
    } else if (live?.available && !meshProbed) {
      addIssue("diagnostic", "mesh", "", "Mesh probe not provisioned",
        `target ${meshTarget} configured, but live.json has no mesh measurement`,
        "Run python3 scripts/maintenance/net-live.py --once or restart net-live.service, then press Retry in the Connection map.");
    }
  }

  const peerGroups = [];
  for (const pnode of topoNodes) {
    const ip = pnode.mesh_ip || "";
    if (!ip || ip === localMeshIp) continue;
    const isLighthouse = Boolean(mesh && (ip === meshTarget || (!meshTarget && ip === "10.100.0.1")));
    const name = pnode.name || pnode.hostname || ip;
    const radios = Array.isArray(pnode.radios) ? pnode.radios : [];
    const planned = Boolean(pnode.planned);
    const rdInfo = rustdeskInfo(pnode.rustdesk, ip);
    const rdLabel = planned ? "pending enrollment" : rdInfo.label;
    const rdLine = `RustDesk ${rdInfo.address || "—"} · ${rdLabel}${rdInfo.version ? ` · v${rdInfo.version}` : ""}`;
    const netLabel = planned ? "planned" : pnode.online === false ? "offline" : "online";
    let hostId;
    let groupHost = null;
    if (isLighthouse) {
      hostId = mesh.id;
      mesh.title = name;
      mesh.subtitle = ip;
      mesh.meta = `${netLabel} · ${radios.length} radio${radios.length === 1 ? "" : "s"}`;
      if (pnode.online === false && !planned) {
        mesh.tone = "error";
        mesh.levels = ["bottleneck"];
      }
      mesh.tooltipLines = [...mesh.tooltipLines,
        `topology node ${name} (${ip}): ${netLabel} · ${radios.length} radios`,
        rdLine];
      mesh.details = [...mesh.details,
        ["topology", `${netLabel} · ${radios.length} radios`],
        ["RustDesk", `${rdInfo.address || "—"} · ${rdLabel}${rdInfo.version ? ` · v${rdInfo.version}` : ""}`]];
    } else {
      hostId = `peer:${ip}`;
      const online = pnode.online !== false;
      groupHost = {
        id: hostId, kind: "peer", title: name, subtitle: ip,
        meta: `${netLabel} · ${radios.length} radio${radios.length === 1 ? "" : "s"}`,
        tone: planned ? "default" : online ? "primary" : "error", levels: planned ? [] : online ? [] : ["diagnostic"], spark: [],
        connected: online && !planned,
        tooltipLines: [
          `node ${name} · ${ip} · ${netLabel}`,
          `hostname ${pnode.hostname || "—"}`,
          `radios ${radios.map((r) => r.iface).join(", ") || "none"}`,
          rdLine,
          ...(pnode.error ? [`error ${pnode.error}`] : []),
        ],
        details: [
          ["node", name], ["mesh_ip", ip], ["hostname", pnode.hostname || "—"],
          ["online", planned ? "planned / not enrolled" : online ? "yes" : "no"],
          ["radios", radios.map((r) => r.iface).join(", ") || "—"],
          ["RustDesk", `${rdInfo.address || "—"} · ${rdLabel}${rdInfo.version ? ` · v${rdInfo.version}` : ""}`],
          ["error", pnode.error || "—"],
        ],
        policy: null,
      };
    }
    const radioNodes = [];
    for (const radio of radios) {
      const iface = radio.iface || "radio";
      const connected = Boolean(radio.connected);
      const tone = connected ? "success" : (pnode.online === false ? "error" : "warning");
      const signal = radio.signal_dbm != null ? fmtNum(Number(radio.signal_dbm), 0) + " dBm" : null;
      const rtt = radio.rtt_ms != null ? fmtNum(Number(radio.rtt_ms), 1) + " ms" : null;
      radioNodes.push({
        id: `radio:${ip}:${iface}`, kind: "peer-radio", iface, title: iface,
        subtitle: `${radio.state || (connected ? "connected" : "down")} · ${radio.connection || "no profile"}`,
        meta: [signal, rtt ? `RTT ${rtt}` : null].filter(Boolean).join(" · ") || "radio",
        tone, levels: connected ? [] : ["bottleneck"], edgeLens: connected ? "connected" : "down",
        liveItem: null, connected, extraLine: "", spark: [], policy: null, policyLine: "",
        tooltipLines: [
          `${name} (${ip}) · ${iface}`,
          `state ${radio.state || "—"} · ${connected ? "connected" : "down"}`,
          ...(radio.connection ? [`profile ${radio.connection}`] : []),
          ...(signal ? [`signal ${signal}`] : []),
          ...(rtt ? [`gateway RTT ${rtt}`] : []),
          ...(radio.power_save ? [`power save ${radio.power_save}`] : []),
        ],
        details: [
          ["node", `${name} (${ip})`], ["interface", iface], ["state", radio.state || "—"],
          ["connected", connected ? "yes" : "no"], ["connection", radio.connection || "—"],
          ["ssid", radio.ssid || "—"], ["signal", signal || "—"],
          ["gateway RTT", rtt || "—"], ["power save", radio.power_save || "—"],
        ],
      });
    }
    peerGroups.push({ host: groupHost, hostId, radios: radioNodes });
  }

  issues.sort((a, b) => (LEVEL_RANK[a.level] ?? 9) - (LEVEL_RANK[b.level] ?? 9));
  const counts = { blocker: 0, bottleneck: 0, policy: 0, diagnostic: 0 };
  for (const issue of issues) counts[issue.level] = (counts[issue.level] || 0) + 1;
  return {
    lens, names, host, ap, gateway, mesh, meshProbed, meshUp, meshDown, meshRtt,
    recovery: recoveryNode,
    interfaces: ifaceNodes, issues, counts, peerGroups, connectedCount, gatewayDown, gatewayRtt, liveAvailable: Boolean(live?.available),
    liveError: live?.error || null, liveAge: live?.age_ms ?? null,
  };
}

function layoutGraph(graph, compact) {
  const width = compact ? 390 : 1000;
  const nodes = [];
  const byId = {};
  const add = (node, x, y, w, h) => {
    const next = { ...node, x, y, w, h };
    nodes.push(next);
    byId[next.id] = next;
    return next;
  };
  let height = compact ? 540 : 470;
  if (compact) {
    const hostW = 180;
    const hostH = 64;
    const apW = 176;
    const apH = 64;
    const gwW = 176;
    const gwH = 64;
    const meshW = 220;
    const meshH = 64;
    const count = graph.interfaces.length;
    const cols = Math.min(3, Math.max(1, count));
    const gap = 10;
    const margin = 12;
    const ifaceW = count ? Math.floor((width - margin * 2 - gap * (cols - 1)) / cols) : 160;
    const ifaceH = 92;
    const rows = Math.max(1, Math.ceil(count / cols));
    add(graph.host, (width - hostW) / 2, 14, hostW, hostH);
    graph.interfaces.forEach((node, index) => {
      const col = index % cols;
      const row = Math.floor(index / cols);
      const rowCount = Math.min(cols, count - row * cols);
      const totalW = rowCount * ifaceW + Math.max(0, rowCount - 1) * gap;
      const startX = (width - totalW) / 2;
      add(node, startX + col * (ifaceW + gap), 108 + row * (ifaceH + 14), ifaceW, ifaceH);
    });
    let cursor = 108 + rows * (ifaceH + 14) + 12;
    add(graph.ap, (width - apW) / 2, cursor, apW, apH);
    cursor += apH + 38;
    add(graph.gateway, (width - gwW) / 2, cursor, gwW, gwH);
    cursor += gwH + 38;
    if (graph.mesh) {
      add(graph.mesh, (width - meshW) / 2, cursor, meshW, meshH);
      cursor += meshH + 30;
    }
    if (graph.recovery) {
      add(graph.recovery, (width - gwW) / 2, cursor, gwW, gwH);
      cursor += gwH;
    }
    height = Math.max(height, cursor + 26);
  } else {
    const count = graph.interfaces.length;
    height = Math.max(430, 150 + count * 108);
    const hostW = 150;
    const hostH = 70;
    const ifaceW = 188;
    const ifaceH = 92;
    const apW = 136;
    const apH = 70;
    const gwW = 136;
    const gwH = 70;
    const meshW = 190;
    const meshH = 70;
    const mid = height / 2;
    add(graph.host, 18, mid - hostH / 2, hostW, hostH);
    if (graph.recovery) add(graph.recovery, 18, mid + 52, hostW, hostH);
    add(graph.ap, 432, mid - apH / 2, apW, apH);
    add(graph.gateway, 606, mid - gwH / 2, gwW, gwH);
    if (graph.mesh) add(graph.mesh, 780, mid - meshH / 2, meshW, meshH);
    const ifaceX = 206;
    const top = 58;
    const span = height - 116;
    graph.interfaces.forEach((node, index) => {
      const cy = count === 1 ? mid : top + (span * index) / Math.max(1, count - 1);
      add(node, ifaceX, cy - ifaceH / 2, ifaceW, ifaceH);
    });
  }
  const peerGroups = graph.peerGroups || [];
  if (peerGroups.length) {
    if (compact) {
      let y = height + 28;
      for (const group of peerGroups) {
        if (group.host) {
          add(group.host, 15, y, 360, 60);
          y += 70;
        }
        for (const radio of group.radios) {
          add(radio, 15, y, 360, 64);
          y += 72;
        }
        y += 16;
      }
      height = y;
    } else {
      const baseHeight = height;
      const cols = 2;
      const gapX = 24;
      const gapY = 20;
      const groupW = 470;
      const hostW = 142;
      const hostH = 68;
      const radioW = 300;
      const radioH = 64;
      const rowH = 154;
      const rows = Math.ceil(peerGroups.length / cols);
      const startY = baseHeight + 30;
      peerGroups.forEach((group, index) => {
        const col = index % cols;
        const row = Math.floor(index / cols);
        const gx = 30 + col * (groupW + gapX);
        const gy = startY + row * (rowH + gapY);
        if (group.host) add(group.host, gx, gy, hostW, hostH);
        const rx = group.host ? gx + hostW + 12 : gx;
        group.radios.forEach((radio, ridx) => {
          add(radio, rx, gy + ridx * (radioH + 8), radioW, radioH);
        });
      });
      height = startY + rows * (rowH + gapY) + 10;
    }
  }
  const edges = [];
  const addEdge = (source, target, label, tone, active) => {
    if (byId[source] && byId[target]) edges.push({ source, target, label, tone, active });
  };
  let anyConnected = false;
  for (const iface of graph.interfaces) {
    anyConnected = anyConnected || Boolean(iface.connected);
    const dev = iface.policy;
    const cap = dev && Number(dev.rate_max_mbps || 0) > 0 ? ` · cap ${fmtNum(Number(dev.rate_max_mbps))} Mbps` : "";
    const role = dev ? `${dev.role || "radio"} ${dev.metric ?? ""}`.trim() : "radio";
    addEdge("host", iface.id, `${role}${cap}`, iface.tone, Boolean(iface.connected));
    addEdge(iface.id, "ap", iface.edgeLens, iface.tone, Boolean(iface.connected));
  }
  if (graph.recovery) {
    addEdge("host", "recovery",
      graph.recovery.meta || "controls", graph.recovery.tone,
      graph.recovery.levels.length === 0);
  }
  addEdge("ap", "gateway",
    graph.gatewayDown ? "gateway down" : (graph.gatewayRtt != null ? `RTT ${fmtNum(graph.gatewayRtt, 1)} ms` : "gateway"),
    graph.gatewayDown ? "error" : "success", anyConnected && !graph.gatewayDown);
  if (graph.mesh) {
    const meshLabel = graph.meshProbed
      ? (graph.meshUp ? `mesh ${fmtNum(graph.meshRtt, 1)} ms` : "mesh down")
      : "mesh unprobed";
    addEdge("gateway", "mesh", meshLabel,
      graph.meshUp ? "success" : graph.meshDown ? "error" : "info",
      Boolean(graph.meshProbed && graph.meshUp));
  }
  for (const group of peerGroups) {
    if (group.host && byId[group.hostId]) {
      addEdge(group.hostId, "mesh", "nebula", "info", Boolean(group.host.connected));
    }
    for (const radio of group.radios) {
      if (byId[group.hostId] && byId[radio.id]) {
        addEdge(group.hostId, radio.id, radio.edgeLens, radio.tone, Boolean(radio.connected));
      }
    }
  }
  return { width, height, compact, nodes, edges, byId };
}

function edgePath(source, target) {
  const sx = source.x + source.w / 2;
  const sy = source.y + source.h / 2;
  const tx = target.x + target.w / 2;
  const ty = target.y + target.h / 2;
  const horizontal = Math.abs(tx - sx) >= Math.abs(ty - sy);
  if (horizontal) {
    const x1 = tx > sx ? source.x + source.w : source.x;
    const x2 = tx > sx ? target.x : target.x + target.w;
    const midX = (x1 + x2) / 2;
    return {
      d: `M ${x1} ${sy} C ${midX} ${sy}, ${midX} ${ty}, ${x2} ${ty}`,
      lx: midX,
      ly: Math.abs(source.y - target.y) < 4 ? Math.min(source.y, target.y) - 8 : (sy + ty) / 2 - 6,
    };
  }
  const y1 = ty > sy ? source.y + source.h : source.y;
  const y2 = ty > sy ? target.y : target.y + target.h;
  const midY = (y1 + y2) / 2;
  const lx = (sx + tx) / 2;
  return {
    d: `M ${sx} ${y1} C ${sx} ${midY}, ${tx} ${midY}, ${tx} ${y2}`,
    lx, ly: midY - 6,
  };
}

function toneColor(theme, tone) {
  if (tone === "error") return theme.palette.error.main;
  if (tone === "warning") return theme.palette.warning.main;
  if (tone === "info") return theme.palette.info.main;
  if (tone === "primary") return theme.palette.primary.main;
  return theme.palette.success.main;
}

function issueChipColor(level) {
  if (level === "blocker") return "error";
  if (level === "bottleneck") return "warning";
  if (level === "policy") return "info";
  return "default";
}

function sparkPoints(node) {
  if (!node.spark || node.spark.length < 2) return "";
  const nums = node.spark.slice(-30);
  const min = Math.min(...nums);
  const max = Math.max(...nums);
  const span = max - min || 1;
  const x0 = node.w - 68;
  const y0 = node.h - 25;
  const w = 56;
  const h = 14;
  return nums.map((v, idx) => `${(x0 + (idx / (nums.length - 1)) * w).toFixed(1)},${(y0 + h - ((v - min) / span) * h).toFixed(1)}`).join(" ");
}

export default function NetworkTopology({ data, backchannel }) {
  const theme = useTheme();
  const isCompact = useMediaQuery(theme.breakpoints.down("md"));
  const { live, history, attempted } = useNetworkLive();
  const { d3, error: d3Error } = useD3();
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const rootRef = useRef(null);
  const zoomRef = useRef(null);
  const d3Ref = useRef(null);
  const layoutRef = useRef(null);
  const currentTransformRef = useRef(null);
  const zoomLabelRef = useRef(null);
  const [lens, setLens] = useState("health");
  const [issueMode, setIssueMode] = useState("all");
  const [selectedNodeId, setSelectedNodeId] = useState(null);
  const [hover, setHover] = useState(null);
  const [detailZoom, setDetailZoom] = useState(false);
  const [animateFlow, setAnimateFlow] = useState(() => {
    try {
      const saved = window.localStorage.getItem("network.flow");
      return saved === "1";
    } catch {
      return false;
    }
  });
  const [provisionCopied, setProvisionCopied] = useState("");
  const [meshEditorOpen, setMeshEditorOpen] = useState(false);
  const [meshDraft, setMeshDraft] = useState("");
  const detailZoomRef = useRef(false);
  const initializedRef = useRef(false);

  const graph = useMemo(
    () => buildGraph(data, live, history, lens, backchannel),
    [data, live, history, lens, backchannel],
  );
  const layout = useMemo(() => layoutGraph(graph, isCompact), [graph, isCompact]);
  const filteredIssues = useMemo(() => {
    if (issueMode === "all") return graph.issues;
    if (issueMode === "blockers") return graph.issues.filter((issue) => issue.level === "blocker");
    if (issueMode === "bottlenecks") return graph.issues.filter((issue) => issue.level === "bottleneck");
    if (issueMode === "policy") return graph.issues.filter((issue) => issue.level === "policy");
    return graph.issues;
  }, [graph.issues, issueMode]);

  useEffect(() => {
    initializedRef.current = false;
    currentTransformRef.current = null;
    detailZoomRef.current = false;
    setDetailZoom(false);
  }, [isCompact]);

  useEffect(() => {
    if (initializedRef.current || !graph.issues.length) return;
    initializedRef.current = true;
    setSelectedNodeId(graph.issues[0].nodeId);
  }, [graph.issues]);

  const selectedNode = selectedNodeId ? layout.byId[selectedNodeId] || null : null;
  const selectedIssues = useMemo(
    () => (selectedNodeId ? graph.issues.filter((issue) => issue.nodeId === selectedNodeId) : []),
    [graph.issues, selectedNodeId],
  );

  const focusNode = useCallback((nodeId) => {
    const d3Lib = d3Ref.current;
    const svgEl = svgRef.current;
    const zoom = zoomRef.current;
    const currentLayout = layoutRef.current;
    if (!d3Lib || !svgEl || !zoom || !currentLayout) return;
    const node = currentLayout.byId[nodeId];
    if (!node) return;
    const scale = currentLayout.compact ? 1.75 : 1.55;
    const tx = currentLayout.width / 2 - (node.x + node.w / 2) * scale;
    const ty = currentLayout.height / 2 - (node.y + node.h / 2) * scale;
    const transform = d3Lib.zoomIdentity.translate(tx, ty).scale(scale);
    d3Lib.select(svgEl).transition().duration(260).call(zoom.transform, transform);
  }, []);

  const selectNode = useCallback((nodeId, doFocus = false) => {
    setSelectedNodeId(nodeId);
    if (doFocus) focusNode(nodeId);
  }, [focusNode]);

  const zoomBy = useCallback((factor) => {
    const d3Lib = d3Ref.current;
    const svgEl = svgRef.current;
    const zoom = zoomRef.current;
    if (!d3Lib || !svgEl || !zoom) return;
    d3Lib.select(svgEl).transition().duration(180).call(zoom.scaleBy, factor);
  }, []);

  const zoomFit = useCallback(() => {
    const d3Lib = d3Ref.current;
    const svgEl = svgRef.current;
    const zoom = zoomRef.current;
    if (!d3Lib || !svgEl || !zoom) return;
    currentTransformRef.current = null;
    d3Lib.select(svgEl).transition().duration(220).call(zoom.transform, d3Lib.zoomIdentity);
    if (zoomLabelRef.current) zoomLabelRef.current.textContent = "100%";
  }, []);

  const focusBottleneck = useCallback(() => {
    const top = graph.issues.find((issue) => issue.level === "blocker")
      || graph.issues.find((issue) => issue.level === "bottleneck")
      || graph.issues[0];
    if (!top) return;
    setSelectedNodeId(top.nodeId);
    focusNode(top.nodeId);
  }, [graph.issues, focusNode]);

  const showHover = useCallback((ev, node) => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    const rect = wrap.getBoundingClientRect();
    const x = Math.max(8, Math.min(ev.clientX - rect.left + 14, Math.max(8, rect.width - 286)));
    const y = Math.max(8, Math.min(ev.clientY - rect.top + 14, Math.max(8, rect.height - 260)));
    setHover({ node, x, y });
  }, []);

  useEffect(() => {
    layoutRef.current = layout;
  }, [layout]);

  useEffect(() => {
    if (!d3 || !svgRef.current) return undefined;
    d3Ref.current = d3;
    const svg = d3.select(svgRef.current);
    const zoom = d3.zoom()
      .scaleExtent([0.55, 3.2])
      .on("zoom", (event) => {
        currentTransformRef.current = event.transform;
        if (rootRef.current) rootRef.current.setAttribute("transform", event.transform);
        if (zoomLabelRef.current) zoomLabelRef.current.textContent = `${Math.round(event.transform.k * 100)}%`;
        const detailed = event.transform.k >= 1.2;
        if (detailed !== detailZoomRef.current) {
          detailZoomRef.current = detailed;
          setDetailZoom(detailed);
        }
      });
    svg.call(zoom).on("dblclick.zoom", null);
    zoomRef.current = zoom;
    if (currentTransformRef.current) {
      svg.call(zoom.transform, currentTransformRef.current);
    } else if (rootRef.current) {
      rootRef.current.setAttribute("transform", "translate(0,0) scale(1)");
    }
    if (zoomLabelRef.current) {
      zoomLabelRef.current.textContent = `${Math.round((currentTransformRef.current?.k ?? 1) * 100)}%`;
    }
    const restoredDetailed = (currentTransformRef.current?.k ?? 1) >= 1.2;
    if (restoredDetailed !== detailZoomRef.current) {
      detailZoomRef.current = restoredDetailed;
      setDetailZoom(restoredDetailed);
    }
    return () => {
      svg.on(".zoom", null);
      zoomRef.current = null;
    };
  }, [d3, layout.compact, layout.width, layout.height, graph.names.join("|"), Boolean(graph.mesh)]);

  const configuredMeshTarget = useMemo(
    () => String((data?.settings || []).find((item) => item.key === "nebula.lighthouse_mesh")?.value || "").trim(),
    [data],
  );
  const needsLiveProvision = attempted && (!live || !live.available);
  const needsMeshProbe = attempted && live?.available && Boolean(configuredMeshTarget)
    && !(live?.mesh && live.mesh.probed);
  const cmdLive = "python3 scripts/maintenance/net-live.py --install-service";
  const cmdMesh = "systemctl --user restart net-live.service";
  const copyProvision = useCallback(async (text) => {
    try {
      await navigator.clipboard.writeText(text);
      setProvisionCopied("copied");
    } catch {
      setProvisionCopied("copy failed — run: " + text);
    }
  }, []);

  const toneLabel = selectedNode ? (selectedNode.levels?.length ? LEVEL_LABEL[selectedNode.levels[0]] : "Healthy") : "Focus";
  const selectedTone = selectedNode ? selectedNode.tone : "success";

  return (
    <Card id="network-topology" sx={{ mb: 2, overflow: "hidden" }}>
      <CardContent sx={{ p: { xs: 1.5, md: 2 }, "&:last-child": { pb: { xs: 1.5, md: 2 } } }}>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1}>
          <Box sx={{ minWidth: 0 }}>
            <Typography component="h2" variant="h5">Connection map</Typography>
            <Typography variant="body2" color="text.secondary">
              Host → Wi-Fi radios → access point → gateway → mesh target. Hover for a quick read, click a node to inspect policy/evidence, drag to pan, and scroll or pinch to zoom.
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Chip size="small" color={graph.counts.blocker ? "error" : "success"} label={`${graph.counts.blocker} blockers · ${graph.counts.bottleneck} bottlenecks`} />
            <Chip size="small" variant="outlined" label={`${graph.counts.policy} policy · ${graph.counts.diagnostic} diagnostics`} />
            <Chip size="small" variant="outlined" label={graph.liveAvailable ? `live ${graph.liveAge != null ? graph.liveAge + " ms" : "now"}` : "live unavailable"} />
          </Stack>
        </Stack>

        {d3Error && (
          <Alert severity="info" sx={{ mt: 1.25 }}>
            Graph library: {d3Error}. Use the detail sections below.
          </Alert>
        )}
        {needsLiveProvision && (
          <Alert severity="warning" sx={{ mt: 1.25 }}
            action={
              <Stack direction="row" spacing={0.75}>
                <Button color="inherit" size="small" onClick={refreshNetworkLive} sx={{ minHeight: 44 }}>Retry</Button>
                <Button color="inherit" size="small" onClick={() => copyProvision(cmdLive)} sx={{ minHeight: 44 }}>Copy command</Button>
              </Stack>
            }>
            Live sampler is not provisioned{live?.path ? ` at ${live.path}` : ""}: {live?.error || "live.json unavailable"}. Run <code>{cmdLive}</code> (or <code>python3 scripts/maintenance/net-live.py --once</code>) from the repo root, then press Retry. {provisionCopied}
          </Alert>
        )}
        {needsMeshProbe && (
          <Alert severity="info" sx={{ mt: 1.25 }}
            action={
              <Stack direction="row" spacing={0.75}>
                <Button color="inherit" size="small" onClick={refreshNetworkLive} sx={{ minHeight: 44 }}>Retry</Button>
                <Button color="inherit" size="small" onClick={() => copyProvision(cmdMesh)} sx={{ minHeight: 44 }}>Copy command</Button>
              </Stack>
            }>
            Mesh probe not provisioned in <code>live.json</code> for {configuredMeshTarget}. Run <code>{cmdMesh}</code> or <code>python3 scripts/maintenance/net-live.py --once</code>, then press Retry. {provisionCopied}
          </Alert>
        )}
        {meshEditorOpen && (() => {
          const draft = meshDraft.trim();
          const valid = /^[A-Za-z0-9_.:-]{1,253}$/.test(draft);
          const cmd = `python3 scripts/maintenance/network-settings.py set nebula.lighthouse_mesh ${draft || "<target>"}`;
          return (
            <Box sx={{ mt: 1.25, p: 1.5, border: "1px solid", borderColor: "divider", borderRadius: 2 }}>
              <Stack direction={{ xs: "column", md: "row" }} spacing={1} alignItems={{ xs: "stretch", md: "center" }}>
                <TextField size="small" label="Nebula lighthouse mesh target" value={meshDraft}
                  onChange={(event) => setMeshDraft(event.target.value)}
                  error={!valid}
                  helperText={valid ? "IPv4 address or hostname; net-live.py probes it every second." : "Enter an IP address or hostname."}
                  sx={{ flex: 1, minWidth: 220 }} />
                <Button size="small" variant="outlined" disabled={!valid}
                  onClick={() => copyProvision(cmd)} sx={{ minHeight: 44 }}>Copy set command</Button>
                <Button size="small" variant="text" onClick={() => setMeshEditorOpen(false)} sx={{ minHeight: 44 }}>Close</Button>
              </Stack>
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.75 }}>
                The dashboard reads syswatch settings read-only. Run this on the host; the sampler then writes the measured probe: <code>{cmd}</code> {provisionCopied}
              </Typography>
            </Box>
          );
        })()}

        <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1.5, flexWrap: "wrap", alignItems: "center" }}>
          <ToggleButtonGroup size="small" exclusive value={lens} onChange={(_e, next) => next && setLens(next)}
            aria-label="Metric lens" sx={{ "& .MuiToggleButton-root": { minHeight: 44, minWidth: 56, px: 1.25 } }}>
            {Object.entries(LENS_LABEL).map(([id, label]) => (
              <ToggleButton key={id} value={id}>{label}</ToggleButton>
            ))}
          </ToggleButtonGroup>
          <ToggleButtonGroup size="small" exclusive value={issueMode} onChange={(_e, next) => next && setIssueMode(next)}
            aria-label="Issue filter" sx={{ "& .MuiToggleButton-root": { minHeight: 44, minWidth: 44, px: 0.75, fontSize: 10.5, whiteSpace: "nowrap" } }}>
            <ToggleButton value="all">All {graph.issues.length}</ToggleButton>
            <ToggleButton value="blockers">Blockers {graph.counts.blocker}</ToggleButton>
            <ToggleButton value="bottlenecks">Bottlenecks {graph.counts.bottleneck}</ToggleButton>
            <ToggleButton value="policy">Policy {graph.counts.policy}</ToggleButton>
          </ToggleButtonGroup>
          <Button size="small" variant={animateFlow ? "contained" : "outlined"} aria-pressed={animateFlow}
            onClick={() => setAnimateFlow((prev) => {
              const next = !prev;
              try { window.localStorage.setItem("network.flow", next ? "1" : "0"); } catch {}
              return next;
            })}
            sx={{ minHeight: 44 }}>
            Flow {animateFlow ? "on" : "off"}
          </Button>
          <Button size="small" variant="outlined"
            onClick={() => { setMeshDraft(configuredMeshTarget); setMeshEditorOpen((v) => !v); }}
            aria-expanded={meshEditorOpen} sx={{ minHeight: 44 }}>
            Mesh target
          </Button>
          <Stack direction="row" spacing={0.75} alignItems="center"
            sx={{ width: { xs: "100%", md: "auto" }, ml: { md: "auto" }, justifyContent: "space-between", flexWrap: "wrap" }}>
            <Button size="small" variant="contained" onClick={focusBottleneck} disabled={!graph.issues.length}
              sx={{ minHeight: 44 }}>
              Focus bottleneck
            </Button>
            <Stack direction="row" spacing={0.5} alignItems="center">
              <Button size="small" variant="outlined" aria-label="Zoom out" onClick={() => zoomBy(0.8)} sx={{ minWidth: 44, minHeight: 44 }}>−</Button>
              <Typography variant="caption" component="span" ref={zoomLabelRef} sx={{ minWidth: 34, textAlign: "center", fontVariantNumeric: "tabular-nums" }}>{d3 ? "" : "100%"}</Typography>
              <Button size="small" variant="outlined" aria-label="Fit graph" onClick={zoomFit} sx={{ minHeight: 44, px: 1 }}>Fit</Button>
              <Button size="small" variant="outlined" aria-label="Zoom in" onClick={() => zoomBy(1.25)} sx={{ minWidth: 44, minHeight: 44 }}>+</Button>
            </Stack>
          </Stack>
        </Stack>

        <Box ref={wrapRef} sx={{ position: "relative", border: "1px solid", borderColor: "divider", borderRadius: 2, bgcolor: "background.default", overflow: "hidden", mt: 0.75, height: Math.min(1400, Math.max(isCompact ? 520 : 440, Math.round(layout.height * (isCompact ? 0.8 : 0.88)))) }}>
            <svg ref={svgRef} viewBox={`0 0 ${layout.width} ${layout.height}`} role="img"
              aria-label="Interactive network connection map: host, Wi-Fi radios, access point, gateway, and mesh target"
              style={{ width: "100%", height: "100%", display: "block", touchAction: "none", cursor: "grab" }}>
              <defs>
                <marker id="network-map-arrow" viewBox="0 -5 10 10" refX="9" refY="0"
                  markerWidth="6" markerHeight="6" orient="auto">
                  <path d="M 0 -5 L 10 0 L 0 5 z" fill={theme.palette.text.disabled} />
                </marker>
              </defs>
              <g ref={rootRef} className={`network-map-root${detailZoom ? " is-detailed" : ""}`}>
                <g className="network-links">
                  {layout.edges.map((edge) => {
                    const source = layout.byId[edge.source];
                    const target = layout.byId[edge.target];
                    if (!source || !target) return null;
                    const pathInfo = edgePath(source, target);
                    const color = toneColor(theme, edge.tone);
                    return (
                      <g key={`${edge.source}->${edge.target}:${edge.label}`}>
                        <path d={pathInfo.d} fill="none" stroke={color}
                          strokeWidth={edge.source === "host" ? 1.6 : 2}
                          strokeOpacity={0.75}
                          strokeDasharray={edge.tone === "info" ? "5 4" : undefined}
                          markerEnd="url(#network-map-arrow)" />
                        {animateFlow && edge.active && (
                          <path d={pathInfo.d} fill="none" stroke={color} strokeWidth={2.4} className="network-flow" />
                        )}
                        <text x={pathInfo.lx} y={pathInfo.ly} textAnchor="middle"
                          fontSize={layout.compact ? 9 : 10} fill={theme.palette.text.secondary}
                          style={{ paintOrder: "stroke" }} stroke={theme.palette.background.default}
                          strokeWidth={3} strokeLinejoin="round">
                          {edge.label}
                        </text>
                      </g>
                    );
                  })}
                </g>
                <g className="network-nodes">
                  {layout.nodes.map((node) => {
                    const color = toneColor(theme, node.tone);
                    const selected = node.id === selectedNodeId;
                    const points = sparkPoints(node);
                    return (
                      <g key={node.id} className="net-node" data-id={node.id}
                        data-selected={selected ? "true" : "false"}
                        transform={`translate(${node.x},${node.y})`}
                        tabIndex={0} role="button"
                        aria-label={`${node.kind} ${node.title}: ${node.subtitle}. ${node.meta}`}
                        style={{ cursor: "pointer", outline: "none" }}
                        onClick={(event) => { event.stopPropagation(); selectNode(node.id, false); }}
                        onKeyDown={(event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            selectNode(node.id, true);
                          }
                        }}
                        onPointerEnter={(event) => showHover(event, node)}
                        onPointerLeave={() => setHover(null)}
                        onFocus={() => {
                          const wrap = wrapRef.current;
                          if (!wrap) return;
                          const rect = wrap.getBoundingClientRect();
                          setHover({ node, x: Math.min(rect.width - 286, 12), y: Math.min(rect.height - 260, 48) });
                        }}
                        onBlur={() => setHover(null)}>
                        <rect x={0} y={0} width={node.w} height={node.h} rx={10}
                          fill={theme.palette.background.paper} stroke={color}
                          strokeWidth={selected ? 3 : 1.5}
                          style={selected ? { filter: "drop-shadow(0 0 6px rgba(88,166,255,.35))" } : undefined} />
                        <rect x={0} y={0} width={4} height={node.h} rx={2} fill={color} />
                        <circle cx={15} cy={14} r={3.5} fill={color} />
                        <text x={24} y={19} fontSize={node.kind === "iface" ? 12 : 13} fontWeight={700}
                          fill={theme.palette.text.primary}
                          fontFamily={node.kind === "iface" ? "ui-monospace, SFMono-Regular, Menlo, monospace" : "inherit"}>
                          {shortText(node.title, node.kind === "iface" ? 20 : 22)}
                        </text>
                        <text x={10} y={36} fontSize={10} fill={theme.palette.text.secondary}>
                          {shortText(node.subtitle, 32)}
                        </text>
                        <text x={10} y={51} fontSize={10.5}
                          fill={node.tone === "success" ? theme.palette.text.primary : color}>
                          {shortText(node.meta, 30)}
                        </text>
                        {node.levels?.length > 0 && (
                          <>
                            <rect x={node.w - 32} y={7} width={25} height={15} rx={7.5} fill={color} opacity={0.16} />
                            <text x={node.w - 19.5} y={18.5} textAnchor="middle" fontSize={10} fontWeight={700} fill={color}>
                              {node.levels.length}
                            </text>
                          </>
                        )}
                        {points && (
                          <polyline points={points} fill="none" stroke={color} strokeWidth={1.4}
                            strokeLinejoin="round" />
                        )}
                        {node.kind === "iface" && (
                          <>
                            <text className="net-node-extra" x={10} y={node.h - 24} fontSize={8.5} fill={theme.palette.text.secondary}>
                              {shortText(node.extraLine || "", 34)}
                            </text>
                            <text x={10} y={node.h - 10} fontSize={9.5} fill={theme.palette.text.secondary}>
                              {shortText(node.policyLine || "no policy row", 34)}
                            </text>
                          </>
                        )}
                      </g>
                    );
                  })}
                </g>
              </g>
            </svg>
            {hover && (
              <Box role="tooltip" sx={{ position: "absolute", left: hover.x, top: hover.y, zIndex: 3, pointerEvents: "none", p: 1.25, borderRadius: 1.25, bgcolor: "background.paper", border: "1px solid", borderColor: "divider", boxShadow: 4, maxWidth: 276 }}>
                <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>{hover.node.title}</Typography>
                <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 0.5 }}>{hover.node.subtitle}</Typography>
                {hover.node.tooltipLines.map((line) => (
                  <Typography key={line} variant="caption" component="div" sx={{ lineHeight: 1.45 }}>{line}</Typography>
                ))}
              </Box>
            )}
        </Box>
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.75 }}>
          Interaction: drag to pan · scroll or pinch to zoom (≥120% reveals extra node detail) · click a node to pin details · Tab + Enter for keyboard · use − / Fit / + for precise control.
        </Typography>

        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "minmax(0,1fr) minmax(0,1fr)" }, gap: 2, mt: 1.5 }}>
            <Box sx={{ p: 1.5, border: "1px solid", borderColor: "divider", borderRadius: 2, minWidth: 0 }}>
              <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1}>
                <Typography component="h3" variant="subtitle1" sx={{ fontWeight: 700 }}>
                  {selectedNode ? selectedNode.title : "Focus"}
                </Typography>
                {selectedNode && <Chip size="small" color={selectedTone === "warning" ? "warning" : selectedTone === "error" ? "error" : selectedTone === "info" ? "info" : selectedTone === "primary" ? "primary" : "success"} label={toneLabel} />}
              </Stack>
              {selectedNode ? (
                <>
                  <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 1 }}>
                    {selectedNode.subtitle} · {selectedNode.meta}
                  </Typography>
                  <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "repeat(2,minmax(0,1fr))" }, gap: 0.75 }}>
                    {selectedNode.details.map(([label, value]) => (
                      <Box key={label} sx={{ minWidth: 0 }}>
                        <Typography variant="caption" color="text.secondary" component="div">{label}</Typography>
                        <Typography variant="body2" sx={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", fontSize: 11.5, overflowWrap: "anywhere" }}>
                          {String(value ?? "—")}
                        </Typography>
                      </Box>
                    ))}
                  </Box>
                  {selectedIssues.length > 0 && (
                    <>
                      <Divider sx={{ my: 1 }} />
                      <Typography variant="caption" color="text.secondary" component="div">node issues ({selectedIssues.length})</Typography>
                      <Stack spacing={0.5} sx={{ mt: 0.5 }}>
                        {selectedIssues.map((issue) => (
                          <Typography key={issue.key} variant="caption" component="div" sx={{ color: issue.level === "blocker" ? "error.main" : issue.level === "bottleneck" ? "warning.main" : "text.secondary" }}>
                            {LEVEL_LABEL[issue.level]} · {issue.title}: {issue.evidence}
                          </Typography>
                        ))}
                      </Stack>
                    </>
                  )}
                  <Button size="small" variant="outlined" sx={{ mt: 1, minHeight: 44 }}
                    onClick={() => document.getElementById("network-controls")?.scrollIntoView({ behavior: "smooth", block: "start" })}>
                    Open controls
                  </Button>
                </>
              ) : (
                <Typography variant="body2" color="text.secondary" sx={{ mt: 0.75 }}>
                  Hover a node for live values, click or press Enter to pin its policy and evidence here.
                </Typography>
              )}
            </Box>

            <Box sx={{ p: 1.5, border: "1px solid", borderColor: "divider", borderRadius: 2, minWidth: 0 }}>
              <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1} sx={{ mb: 0.5 }}>
                <Typography component="h3" variant="subtitle1" sx={{ fontWeight: 700 }}>Blockers &amp; solutions</Typography>
                <Chip size="small" variant="outlined" label={`${filteredIssues.length} shown`} />
              </Stack>
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 1 }}>
                Click an item to focus its node. Solutions mirror the device-manager recovery/optimization policy.
              </Typography>
              <Box sx={{ maxHeight: 284, overflowY: "auto", pr: 0.5 }}>
                {filteredIssues.length === 0 && (
                  <Typography variant="body2" color="text.secondary">
                    {issueMode === "blockers" ? "No active blockers in this view." : issueMode === "bottlenecks" ? "No bottleneck indicators in this view." : "No policy items in this view."}
                  </Typography>
                )}
                <Stack spacing={0.75}>
                  {filteredIssues.map((issue) => {
                    const active = selectedNodeId === issue.nodeId;
                    return (
                      <Box component="button" type="button" key={issue.key}
                        onClick={() => selectNode(issue.nodeId, true)}
                        aria-label={`Focus ${issue.title}: ${issue.evidence}`}
                        sx={{
                          display: "block", width: "100%", minHeight: 44, textAlign: "left", p: 1,
                          border: "1px solid", borderColor: active ? "primary.main" : "divider", borderRadius: 1.25,
                          bgcolor: active ? "action.selected" : "transparent", color: "inherit", cursor: "pointer",
                          "&:hover": { bgcolor: "action.hover" },
                          "&:focus-visible": { outline: "2px solid", outlineColor: "primary.main", outlineOffset: 2 },
                        }}>
                        <Stack direction="row" spacing={0.75} alignItems="center" useFlexGap sx={{ flexWrap: "wrap" }}>
                          <Chip size="small" color={issueChipColor(issue.level)} label={LEVEL_LABEL[issue.level]} variant={issue.level === "diagnostic" ? "outlined" : "filled"} sx={{ height: 20, fontSize: 10 }} />
                          <Typography variant="body2" sx={{ fontWeight: 700, overflowWrap: "anywhere" }}>{issue.title}</Typography>
                        </Stack>
                        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.35, overflowWrap: "anywhere" }}>{issue.evidence}</Typography>
                        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.35, overflowWrap: "anywhere" }}>solution: {issue.solution}</Typography>
                      </Box>
                    );
                  })}
                </Stack>
              </Box>
            </Box>
        </Box>
      </CardContent>
    </Card>
  );
}
