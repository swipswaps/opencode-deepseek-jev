import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Divider,
  Stack,
  Typography,
  useTheme,
} from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import RefreshIcon from "@mui/icons-material/Refresh";
import WifiIcon from "@mui/icons-material/Wifi";
import { fetchJSON } from "../lib.js";
import { useD3 } from "../d3Loader.js";
import { useNetworkLive, liveKey } from "../useNetworkLive.js";
import NetworkTopology from "./NetworkTopology.jsx";
import NetworkHero from "./NetworkHero.jsx";
import AutoHealPanel from "./AutoHealPanel.jsx";

const pageHidden = () => typeof document !== "undefined" && document.visibilityState === "hidden";
const LIVE_SIGNAL_THRESHOLDS = [{ value: -70, label: "weak < -70 dBm" }];
const LIVE_RTT_THRESHOLDS = [{ value: 100, label: "stall > 100 ms" }];
const DEVICE_IO_THRESHOLDS = [{ value: 30, label: "IO pressure 30%" }];

function fmtTs(ms, raw) {
  if (ms == null) return raw || "—";
  try {
    return new Date(ms).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "medium" });
  } catch {
    return raw || String(ms);
  }
}

function fmtClock(ms) {
  if (!ms) return "";
  try {
    return new Date(ms).toLocaleTimeString(undefined, { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch {
    return "";
  }
}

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

function fmtGB(kb) {
  if (typeof kb !== "number" || !Number.isFinite(kb)) return "—";
  return (kb / 1048576).toFixed(2) + " GB";
}

function fmtNum(v, digits = 2) {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return v.toFixed(digits);
}

const fmtDbm = (v) => fmtNum(v, 0) + " dBm";
const fmtMs = (v) => fmtNum(v, 1) + " ms";
const fmtMbps = (v) => fmtNum(v, 2) + " Mbps";
const fmtPct = (v) => fmtNum(v) + "%";
const fmtPlain = (v) => fmtNum(v);
const fmtGbChart = (v) => fmtNum(v, 2) + "G";

function useWidth(ref, fallback = 640) {
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const update = () => setWidth(Math.max(280, Math.floor(el.clientWidth || fallback)));
    update();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", update);
      return () => window.removeEventListener("resize", update);
    }
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref, fallback]);
  return width;
}

function Kpi({ label, value, hint, color = "text.primary" }) {
  return (
    <Card>
      <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
        <Typography variant="overline" color="text.secondary" sx={{ letterSpacing: ".08em" }}>
          {label}
        </Typography>
        <Typography component="div" variant="h5" sx={{ color, lineHeight: 1.2 }} noWrap>
          {value}
        </Typography>
        {hint && (
          <Typography variant="caption" color="text.secondary">
            {hint}
          </Typography>
        )}
      </CardContent>
    </Card>
  );
}

function TimelineChart({ data, theme, selected, ifaceNames, onSelectSample, onSelectEvent }) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const width = useWidth(wrapRef, 760);
  const { d3 } = useD3();

  useEffect(() => {
    if (!d3 || !svgRef.current) return;
    const svg = d3.select(svgRef.current);
    svg.selectAll("*").remove();
    const all = Object.values(data.series || {}).flat().filter((r) => r.ts_ms != null);
    if (!all.length) {
      svg.attr("viewBox", `0 0 ${width} 80`).attr("width", width).attr("height", 80);
      svg.append("text").attr("x", 12).attr("y", 42).attr("font-size", 12).attr("fill", theme.palette.text.secondary)
        .text("No samples in this window.");
      return;
    }
    const from = data.window?.from_ms ?? Math.min(...all.map((r) => r.ts_ms));
    const to = data.window?.to_ms ?? Math.max(...all.map((r) => r.ts_ms));
    const span = Math.max(1000, to - from);
    const left = 116;
    const right = 14;
    const top = 22;
    const laneH = 28;
    const eventTop = top + ifaceNames.length * laneH + 8;
    const eventH = 38;
    const axisTop = eventTop + eventH;
    const plotW = Math.max(120, width - left - right);
    const x = d3.scaleTime().domain([new Date(from), new Date(to)]).range([left, left + plotW]);
    const svgH = axisTop + 26;
    svg.attr("viewBox", `0 0 ${width} ${svgH}`).attr("width", width).attr("height", svgH)
      .attr("role", "img")
      .attr("aria-label", "Wi-Fi connectivity timeline per interface with syswatch events");

    const ticks = x.ticks(width < 560 ? 3 : 5);
    for (const t of ticks) {
      svg.append("line").attr("x1", x(t)).attr("x2", x(t)).attr("y1", top - 6).attr("y2", axisTop)
        .attr("stroke", theme.palette.divider).attr("stroke-dasharray", "2 3").attr("opacity", 0.55);
    }

    ifaceNames.forEach((iface, index) => {
      const y = top + index * laneH;
      svg.append("text").attr("x", left - 8).attr("y", y + 15).attr("text-anchor", "end")
        .attr("font-size", 11).attr("font-family", "ui-monospace, SFMono-Regular, Menlo, monospace")
        .attr("fill", theme.palette.text.secondary).text(iface);
      svg.append("rect").attr("x", left).attr("y", y + 2).attr("width", plotW).attr("height", 18)
        .attr("rx", 3).attr("fill", theme.palette.divider).attr("opacity", 0.22);
      const rows = data.series[iface] || [];
      rows.forEach((row, idx) => {
        if (row.ts_ms == null) return;
        const x0 = x(new Date(row.ts_ms));
        const next = idx + 1 < rows.length && rows[idx + 1].ts_ms != null ? rows[idx + 1].ts_ms : row.ts_ms + 30000;
        const barW = Math.max(1.5, x(new Date(Math.min(next, to))) - x0);
        const fill = !row.connected ? theme.palette.error.main : !row.gw_up ? theme.palette.warning.main : theme.palette.success.main;
        const isSel = selected && selected.type === "sample" && selected.row.iface === row.iface && selected.row.ts === row.ts;
        const rect = svg.append("rect")
          .attr("x", x0).attr("y", y + 4).attr("width", barW).attr("height", 14).attr("rx", 1.5)
          .attr("fill", fill).attr("fill-opacity", row.connected && row.gw_up ? 0.7 : 0.92)
          .attr("stroke", isSel ? theme.palette.text.primary : "none").attr("stroke-width", isSel ? 2 : 0)
          .style("cursor", "pointer");
        rect.append("title").text(
          `${iface} · ${fmtTs(row.ts_ms)} · wifi ${row.wifi || "?"} · gw ${row.gw_ping || "?"} · ssid ${row.ssid || "?"} · route ${row.route || "?"}`
        );
        rect.on("click", () => onSelectSample({ iface, row }));
      });
    });

    svg.append("text").attr("x", left - 8).attr("y", eventTop + 20).attr("text-anchor", "end")
      .attr("font-size", 11).attr("fill", theme.palette.text.secondary).text("events");
    svg.append("line").attr("x1", left).attr("x2", left + plotW).attr("y1", eventTop + 2)
      .attr("y2", eventTop + 2).attr("stroke", theme.palette.divider);
    const events = (data.events || []).filter((ev) => ev.ts_ms != null && ev.ts_ms >= from && ev.ts_ms <= to);
    if (!events.length) {
      svg.append("text").attr("x", left + 6).attr("y", eventTop + 20).attr("font-size", 10)
        .attr("fill", theme.palette.text.disabled).text("no events in window");
    } else {
      events.forEach((ev, idx) => {
        const ex = x(new Date(ev.ts_ms));
        const color = ev.kind === "wifi-down" ? theme.palette.error.main
          : ev.kind === "io-stall" ? theme.palette.secondary.main : theme.palette.warning.main;
        const cy = eventTop + 13 + (idx % 3) * 7;
        const isSel = selected && selected.type === "event" && selected.event.id === ev.id;
        svg.append("line").attr("x1", ex).attr("x2", ex).attr("y1", top - 4).attr("y2", axisTop)
          .attr("stroke", color).attr("stroke-width", 1).attr("opacity", 0.15);
        const dot = svg.append("circle").attr("cx", ex).attr("cy", cy).attr("r", isSel ? 6 : 4)
          .attr("fill", color).attr("stroke", isSel ? theme.palette.text.primary : "none")
          .attr("stroke-width", isSel ? 2 : 0).style("cursor", "pointer");
        dot.append("title").text(`${fmtTs(ev.ts_ms)} · ${ev.kind} · ${ev.detail || ""}`);
        dot.on("click", () => onSelectEvent(ev));
      });
    }

    const fmt = span > 18 * 3600000 ? "%m-%d %H:%M" : "%H:%M";
    const axis = d3.axisBottom(x).ticks(width < 560 ? 3 : 5).tickFormat(d3.timeFormat(fmt)).tickSizeOuter(0);
    const gx = svg.append("g").attr("transform", `translate(0,${axisTop})`).call(axis);
    gx.selectAll("text").attr("fill", theme.palette.text.secondary).attr("font-size", 10);
    gx.selectAll("line").attr("stroke", theme.palette.divider);
    gx.select("path.domain").attr("stroke", theme.palette.divider);
  }, [d3, data, theme, selected, ifaceNames, onSelectSample, onSelectEvent, width]);

  return (
    <Box ref={wrapRef} sx={{ width: "100%", overflowX: "auto", p: 1 }}>
      <svg ref={svgRef} style={{ display: "block", minHeight: 120 }} />
    </Box>
  );
}

function MetricChart({ title, subtitle, rows, defs, theme, height = 170, formatValue, selected, onSelect, zeroBased = true, thresholds = [], emptyText = "No device samples." }) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const width = useWidth(wrapRef, 380);
  const { d3 } = useD3();

  useEffect(() => {
    if (!d3 || !svgRef.current) return;
    const svg = d3.select(svgRef.current);
    svg.selectAll("*").remove();
    const clean = (rows || []).filter((r) => r.ts_ms != null);
    if (!clean.length) {
      svg.attr("viewBox", `0 0 ${width} ${height}`).attr("width", width).attr("height", height)
        .attr("role", "img").attr("aria-label", `${title} time series`);
      svg.append("text").attr("x", 12).attr("y", height / 2).attr("font-size", 12).attr("fill", theme.palette.text.secondary)
        .text(emptyText);
      return;
    }
    const m = { top: 10, right: 12, bottom: 22, left: 42 };
    const plotW = Math.max(80, width - m.left - m.right);
    const plotH = Math.max(60, height - m.top - m.bottom);
    const from = clean[0].ts_ms;
    const to = clean[clean.length - 1].ts_ms;
    let min = Infinity;
    let max = -Infinity;
    for (const row of clean) {
      for (const def of defs) {
        const v = Number(row[def.key]);
        if (Number.isFinite(v)) {
          if (v < min) min = v;
          if (v > max) max = v;
        }
      }
    }
    if (!Number.isFinite(min) || !Number.isFinite(max)) { min = 0; max = 1; }
    let lo;
    let hi;
    if (zeroBased) {
      lo = 0;
      hi = max > 0 ? max * 1.12 : 1;
    } else {
      if (min === max) { min -= 1; max += 1; }
      const pad = (max - min) * 0.12;
      lo = min - pad;
      hi = max + pad;
    }
    const x = d3.scaleTime().domain([new Date(from), new Date(Math.max(to, from + 1000))]).range([m.left, m.left + plotW]);
    const y = d3.scaleLinear().domain([lo, hi]).nice().range([m.top + plotH, m.top]);
    svg.attr("viewBox", `0 0 ${width} ${height}`).attr("width", width).attr("height", height)
      .attr("role", "img").attr("aria-label", `${title} time series`);

    const yTicks = y.ticks(3);
    for (const t of yTicks) {
      svg.append("line").attr("x1", m.left).attr("x2", m.left + plotW).attr("y1", y(t)).attr("y2", y(t))
        .attr("stroke", theme.palette.divider).attr("stroke-dasharray", "2 3").attr("opacity", 0.5);
      svg.append("text").attr("x", m.left - 6).attr("y", y(t) + 3).attr("text-anchor", "end")
        .attr("font-size", 9.5).attr("fill", theme.palette.text.secondary)
        .text(formatValue ? formatValue(t) : String(t));
    }
    const xTicks = x.ticks(width < 360 ? 2 : 3);
    for (const t of xTicks) {
      svg.append("text").attr("x", x(t)).attr("y", height - 6).attr("text-anchor", "middle")
        .attr("font-size", 9.5).attr("fill", theme.palette.text.secondary).text(d3.timeFormat("%H:%M")(t));
    }
    for (const th of thresholds) {
      const tv = Number(th.value);
      if (!Number.isFinite(tv) || tv < lo || tv > hi) continue;
      const ty = y(tv);
      const color = th.color || theme.palette.warning.main;
      svg.append("line").attr("x1", m.left).attr("x2", m.left + plotW).attr("y1", ty).attr("y2", ty)
        .attr("stroke", color).attr("stroke-width", 1).attr("stroke-dasharray", "4 3").attr("opacity", 0.8);
      svg.append("text").attr("x", m.left + plotW - 2).attr("y", Math.max(m.top + 10, ty - 4))
        .attr("text-anchor", "end").attr("font-size", 9.5).attr("fill", color).text(th.label);
    }

    for (const def of defs) {
      const line = d3.line()
        .defined((d) => typeof d[def.key] === "number" && Number.isFinite(d[def.key]))
        .x((d) => x(new Date(d.ts_ms)))
        .y((d) => y(d[def.key]));
      if (def.area) {
        const area = d3.area()
          .defined((d) => typeof d[def.key] === "number" && Number.isFinite(d[def.key]))
          .x((d) => x(new Date(d.ts_ms)))
          .y0(y(zeroBased ? 0 : lo))
          .y1((d) => y(d[def.key]));
        svg.append("path").datum(clean).attr("d", area).attr("fill", def.color).attr("fill-opacity", 0.12);
      }
      svg.append("path").datum(clean).attr("d", line).attr("fill", "none")
        .attr("stroke", def.color).attr("stroke-width", 1.8).attr("stroke-linejoin", "round");
    }

    const selectedMs = selected?.ts_ms;
    if (selectedMs && selectedMs >= from && selectedMs <= to) {
      svg.append("line").attr("x1", x(new Date(selectedMs))).attr("x2", x(new Date(selectedMs)))
        .attr("y1", m.top).attr("y2", m.top + plotH).attr("stroke", theme.palette.text.primary)
        .attr("stroke-width", 1).attr("stroke-dasharray", "3 3").attr("opacity", 0.7);
    }

    const bisect = d3.bisector((d) => d.ts_ms).center;
    const hover = svg.append("g").style("display", "none");
    const hoverLine = hover.append("line").attr("y1", m.top).attr("y2", m.top + plotH)
      .attr("stroke", theme.palette.text.primary).attr("stroke-width", 1).attr("opacity", 0.5);
    const hoverText = hover.append("text").attr("font-size", 9.5)
      .attr("fill", theme.palette.text.primary);
    const dots = defs.map((def) => hover.append("circle").attr("r", 3).attr("fill", def.color)
      .attr("stroke", theme.palette.background.paper).attr("stroke-width", 1));
    const overlay = svg.append("rect")
      .attr("x", m.left).attr("y", m.top).attr("width", plotW).attr("height", plotH)
      .attr("fill", "transparent").style("cursor", onSelect ? "crosshair" : "default");
    const nearest = (ev) => {
      const [mx] = d3.pointer(ev, svgRef.current);
      const t = x.invert(mx).getTime();
      const idx = bisect(clean, t);
      return clean[Math.max(0, Math.min(clean.length - 1, idx))];
    };
    overlay.on("mousemove", (ev) => {
      const row = nearest(ev);
      if (!row) return;
      const px = x(new Date(row.ts_ms));
      hover.style("display", null);
      hoverLine.attr("x1", px).attr("x2", px);
      const label = `${fmtClock(row.ts_ms)} · ` + defs.map((def) => `${def.label} ${formatValue ? formatValue(row[def.key]) : row[def.key]}`).join(" · ");
      hoverText.attr("x", Math.max(m.left, Math.min(px + 6, width - 190))).attr("y", m.top + 10).text(label);
      dots.forEach((dot, i) => {
        const v = row[defs[i].key];
        if (typeof v === "number" && Number.isFinite(v)) {
          dot.style("display", null).attr("cx", px).attr("cy", y(v));
        } else {
          dot.style("display", "none");
        }
      });
    });
    overlay.on("mouseleave", () => hover.style("display", "none"));
    overlay.on("click", (ev) => {
      const row = nearest(ev);
      if (row && onSelect) onSelect(row);
    });
  }, [d3, rows, defs, theme, width, height, formatValue, selected, onSelect, zeroBased, thresholds, title, emptyText]);

  return (
    <Card sx={{ height: "100%" }}>
      <CardContent sx={{ p: 1.75, "&:last-child": { pb: 1.5 } }}>
        <Typography component="h3" variant="h6">{title}</Typography>
        {subtitle && <Typography variant="caption" color="text.secondary" component="div">{subtitle}</Typography>}
        {thresholds.length > 0 && (
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 0.25, flexWrap: "wrap" }}>
            {thresholds.map((th) => (
              <Typography key={th.label} variant="caption" color="text.secondary">threshold: {th.label}</Typography>
            ))}
          </Stack>
        )}
        <Box ref={wrapRef} sx={{ width: "100%", overflowX: "auto", mt: 0.5 }}>
          <svg ref={svgRef} style={{ display: "block" }} />
        </Box>
      </CardContent>
    </Card>
  );
}

function MeshNodesPanel({ data }) {
  const topology = data?.topology;
  const nodes = Array.isArray(topology?.nodes) ? topology.nodes : [];
  if (nodes.length <= 1) return null;
  return (
    <Card sx={{ mb: 2 }} variant="outlined">
      <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1}>
          <Box>
            <Typography component="h2" variant="h6">Mesh nodes &amp; radios</Typography>
            <Typography variant="caption" color="text.secondary" component="div">
              Collected over SSH by topology-collect.py · {topology.online_count ?? nodes.filter((n) => n.online).length}/{nodes.length} online · updated {topology.ts ? new Date(topology.ts).toLocaleTimeString() : "—"}
            </Typography>
          </Box>
          <Chip size="small" variant="outlined" label={`${nodes.length} nodes`} />
        </Stack>
        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(3,minmax(0,1fr))" }, gap: 1.5, mt: 1.5 }}>
          {nodes.map((node) => (
            <Box key={node.mesh_ip || node.name} sx={{ p: 1.5, border: "1px solid", borderColor: "divider", borderRadius: 1.5, minWidth: 0 }}>
              <Stack direction="row" spacing={1} alignItems="center" justifyContent="space-between">
                <Typography variant="body2" sx={{ fontWeight: 700, overflowWrap: "anywhere" }}>
                  {node.name || node.hostname || node.mesh_ip}
                </Typography>
                <Chip size="small" color={node.planned ? "default" : node.online ? "success" : "error"} variant={node.planned ? "outlined" : node.online ? "outlined" : "filled"}
                  label={node.planned ? "planned" : node.online ? "online" : "offline"} sx={{ height: 20, fontSize: 10 }} />
              </Stack>
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 0.75 }}>
                {node.mesh_ip} · {node.hostname || "—"}{node.error ? ` · ${node.error}` : ""}
              </Typography>
              {node.rustdesk && (
                <Typography variant="caption" component="div" color={node.rustdesk.reachable ? "success.main" : "text.secondary"} sx={{ mb: 0.5 }}>
                  RustDesk {node.rustdesk.address || `${node.mesh_ip}:${node.rustdesk.port || 21120}`} · {node.rustdesk.reachable ? "reachable" : "unreachable"}
                </Typography>
              )}
              {(node.radios || []).length === 0 && (
                <Typography variant="caption" color="text.secondary">No radios reported</Typography>
              )}
              <Stack spacing={0.5}>
                {(node.radios || []).map((radio) => (
                  <Box key={radio.iface} sx={{ minWidth: 0 }}>
                    <Typography variant="caption" component="div" sx={{ overflowWrap: "anywhere" }}>
                      <strong>{radio.iface}</strong> · {radio.state || (radio.connected ? "connected" : "down")}
                      {radio.connection ? ` · ${radio.connection}` : ""}
                      {radio.signal_dbm != null ? ` · ${fmtNum(Number(radio.signal_dbm), 0)} dBm` : ""}
                      {radio.rtt_ms != null ? ` · RTT ${fmtNum(Number(radio.rtt_ms), 1)} ms` : ""}
                    </Typography>
                  </Box>
                ))}
              </Stack>
            </Box>
          ))}
        </Box>
      </CardContent>
    </Card>
  );
}

function RustDeskPanel({ data }) {
  const topology = data?.topology;
  const nodes = Array.isArray(topology?.nodes) ? topology.nodes : [];
  const [copied, setCopied] = useState("");
  if (!nodes.length) return null;
  const ordered = [...nodes].sort((a, b) => {
    const ar = a.rustdesk?.reachable ? 0 : 1;
    const br = b.rustdesk?.reachable ? 0 : 1;
    return ar - br || String(a.name || a.mesh_ip || "").localeCompare(String(b.name || b.mesh_ip || ""));
  });
  const copy = async (address) => {
    if (!address) return;
    try {
      await navigator.clipboard.writeText(address);
      setCopied(address);
      setTimeout(() => setCopied((cur) => (cur === address ? "" : cur)), 1600);
    } catch {
      setCopied("");
    }
  };
  const reachableCount = nodes.filter((n) => n.rustdesk?.reachable).length;
  return (
    <Card sx={{ mb: 2 }} variant="outlined">
      <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1}>
          <Box>
            <Typography component="h2" variant="h6">RustDesk remote desktops</Typography>
            <Typography variant="caption" color="text.secondary" component="div">
              Direct IP over Nebula · tcp/21120 · open RustDesk from any mesh peer and connect to the address below (password auth required)
            </Typography>
          </Box>
          <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Chip size="small" variant="outlined" label={`${reachableCount}/${nodes.length} reachable`} />
            <Chip size="small" variant="outlined" label="port 21120" />
          </Stack>
        </Stack>
        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(3,minmax(0,1fr))" }, gap: 1.5, mt: 1.5 }}>
          {ordered.map((node) => {
            const rd = node.rustdesk || {};
            const address = rd.address || (node.mesh_ip ? `${node.mesh_ip}:${rd.port || 21120}` : "");
            const installed = Boolean(rd.installed || rd.version);
            const reachable = Boolean(rd.reachable);
            const version = rd.version || "";
            const service = rd.service || "unknown";
            const isCopied = copied === address;
            return (
              <Box key={node.mesh_ip || node.name} sx={{ p: 1.5, border: "1px solid", borderColor: "divider", borderRadius: 1.5, minWidth: 0 }}>
                <Stack direction="row" spacing={1} alignItems="center" justifyContent="space-between">
                  <Typography variant="body2" sx={{ fontWeight: 700, overflowWrap: "anywhere" }}>
                    {node.name || node.hostname || node.mesh_ip}
                  </Typography>
                  <Chip size="small" color={node.planned ? "default" : reachable ? "success" : installed ? "warning" : "default"}
                    variant={reachable || node.planned ? "outlined" : "filled"}
                    label={node.planned ? "planned" : reachable ? "reachable" : installed ? "unreachable" : "not installed"}
                    sx={{ height: 20, fontSize: 10 }} />
                </Stack>
                <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 0.75 }}>
                  {node.mesh_ip || "—"} · {node.hostname || "—"}{node.planned ? " · planned reservation (not enrolled)" : node.online === false ? " · node offline" : ""}
                </Typography>
                <Stack direction="row" spacing={1} alignItems="center" useFlexGap sx={{ flexWrap: "wrap", mb: 0.75 }}>
                  <Typography variant="body2" component="span" sx={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", fontSize: 12, wordBreak: "break-word" }}>
                    {address || "address unavailable"}
                  </Typography>
                  <Button size="small" variant="outlined" disabled={!address} onClick={() => copy(address)}
                    aria-label={`Copy RustDesk address for ${node.name || node.mesh_ip}`}
                    sx={{ minWidth: 44, minHeight: 44, py: 0.25 }}>
                    {isCopied ? "Copied" : "Copy"}
                  </Button>
                </Stack>
                <Typography variant="caption" color="text.secondary" component="div">
                  {node.planned ? "RustDesk pending until this node is enrolled" : <>RustDesk {version ? `v${version}` : "not installed"} · service {service}{rd.listening ? " · direct listener up" : " · direct listener down"}</>}
                </Typography>
              </Box>
            );
          })}
        </Box>
      </CardContent>
    </Card>
  );
}

function BackchannelPanel({ data }) {
  if (!data) return null;
  const tr = data.transport || {};
  const lr = data.latest_run || {};
  const lp = data.last_pass || {};
  const nodes = Array.isArray(data.nodes) ? data.nodes : [];
  const requests = Array.isArray(data.requests) ? data.requests : [];
  const peers = Array.isArray(data.peers) ? data.peers : [];
  const nodeNet = data.node_network || {};
  const rf = data.rf || {};
  const rfStations = Array.isArray(rf.stations) ? rf.stations : [];
  const rfIsAp = String(rf.mode || "").toLowerCase() === "ap";
  const collection = data.collection || {};
  const dhFailed = collection.darkhouse && collection.darkhouse.ok === false;
  const lhFailed = collection.lighthouse && collection.lighthouse.ok === false;
  const resources = data.resources || {};
  const resourceIssues = Array.isArray(data.resource_issues)
    ? data.resource_issues
    : Object.values(resources).flatMap((r) => (r && Array.isArray(r.flags) ? r.flags : []));
  const resourceNodes = [...new Set(resourceIssues.map((f) => f.node).filter(Boolean))];
  const resourceSeverity = resourceIssues.some((f) => f.severity === "critical") ? "error" : "warning";
  const storage = data.storage || {};
  const storageFiles = Array.isArray(storage.files) ? storage.files : [];
  const storageIssues = Array.isArray(storage.issues) ? storage.issues : [];
  const snapshotAge = ageLabel(data.ts);
  const snapshotMs = Date.parse(data.ts || "");
  const snapshotStale = Number.isFinite(snapshotMs) && Date.now() - snapshotMs > 120000;
  const hasRun = Boolean(lr.start_ts || lr.end_ts);
  const rfAge = ageLabel(rf.collected);
  const ok = Number(lr.hold_sync_ok || 0);
  const fail = Number(lr.hold_sync_fail || 0);
  const total = Math.max(1, ok + fail);
  const joined = [
    lr.host_started ? "host" : null,
    lr.ws24_joined ? "ws24" : null,
    lr.lighthouse_joined ? "Lighthouse" : null,
  ].filter(Boolean);
  const passAge = ageLabel(lp.ts);
  const agent = data.agent || {};
  const agentLast = agent.last_result || {};
  const proofState = lr.failover_recovered ? "recovered" : lr.failover_proof ? "failed" : "none";
  return (
    <Card id="backchannel-panel" sx={{ mb: 2, scrollMarginTop: 80 }} variant="outlined">
      <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1}>
          <Box>
            <Stack direction="row" spacing={0.75} useFlexGap alignItems="center" sx={{ flexWrap: "wrap" }}>
              <Typography component="h2" variant="h6">Encrypted spare-radio backchannel</Typography>
              <Chip size="small" variant="outlined" label="on-demand" sx={{ height: 20, fontSize: 10 }} />
              <Chip size="small" variant="outlined" color={snapshotStale ? "warning" : "default"}
                label={snapshotAge ? `snapshot ${snapshotAge}` : "snapshot time unknown"} sx={{ height: 20, fontSize: 10 }} />
            </Stack>
            <Typography variant="caption" color="text.secondary" component="div">
              Static no-NAT <code>{tr.subnet || "10.42.78.0/24"}</code> · host <code>{tr.host || "10.42.78.1"}</code>:<code>{tr.port || 8787}</code> · allowlist {((tr.allowed_peers || []).join(", ") || "—")} · {tr.link_security || "encrypted"} · app AES-CBC+HMAC
            </Typography>
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.25 }}>
              Latest status is the last recorded armed run, not a continuous AP. The link is normally off.
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Chip size="small" variant="outlined" label={`ch ${tr.channel || 6}`} />
            <Chip size="small" color={rfIsAp ? "warning" : "default"} variant={rfIsAp ? "filled" : "outlined"}
              label={rfIsAp ? `AP active${rfStations.length ? ` · ${rfStations.length} sta` : ""}` : "AP idle"} />
            <Chip size="small" color={hasRun ? (lr.pass ? "success" : "error") : "default"}
              label={hasRun ? (lr.pass ? "latest PASS" : "latest FAIL") : "no recorded run"} />
            <Chip size="small" variant="outlined" label={`${ok}/${ok + fail} sync ok`} />
            <Chip size="small" variant="outlined" color={proofState === "recovered" ? "success" : proofState === "failed" ? "error" : "default"}
              label={proofState === "none" ? "no failover proof" : `failover proof ${proofState}`} />
            <Chip size="small" variant="outlined" color={agent.unit_active === "active" ? "success" : "default"}
              label={`agent ${agent.unit_active || "unknown"}`} />
            <Chip size="small" variant="outlined" label={lr.hold_seconds ? `hold ${lr.hold_seconds}s` : "not armed"} />
            <Chip size="small" variant="outlined" color={resourceIssues.length ? resourceSeverity : "success"}
              label={resourceIssues.length ? `resource flags ${resourceIssues.length}` : "resources ok"} />
          </Stack>
        </Stack>
        {snapshotStale && (
          <Alert severity="warning" sx={{ mt: 1.5 }}>
            Snapshot is older than 2 minutes; observability-extras.timer may be inactive. Run
            <code> python3 scripts/maintenance/observability-extras.py --once</code> to refresh.
          </Alert>
        )}
        {lr.start_ts && !lr.pass && (
          <Alert severity="warning" sx={{ mt: 1.5 }}>
            Latest run failed ({lr.end_ts || "?"}, cleanup failures {lr.cleanup_failures ?? "?"}). Last passing run: {lp.ts || "—"} (rc {lp.rc ?? "?"}).
          </Alert>
        )}
        {rfIsAp && (
          <Alert severity="warning" sx={{ mt: 1.5 }}>
            AP is active now (live RF evidence). This is an on-demand hold with a bounded timeout; verify cleanup and primary restoration after it ends.
          </Alert>
        )}
        {dhFailed && (
          <Alert severity="warning" sx={{ mt: 1.5 }}>
            Darkhouse host RF/log collection failed (rc {collection.darkhouse.rc}); RF and host-log fields may be stale.
          </Alert>
        )}
        {lhFailed && (
          <Alert severity="warning" sx={{ mt: 1.5 }}>
            Lighthouse guidance collection failed (rc {collection.lighthouse.rc}); node guidance may be stale.
          </Alert>
        )}
        {resourceIssues.length > 0 && (
          <Alert severity={resourceSeverity} sx={{ mt: 1.5 }}>
            Resource contention on {resourceNodes.join(", ")} ({resourceIssues.length} flag{resourceIssues.length === 1 ? "" : "s"}): high IO/load/memory/swap or D-state pressure can delay backchannel sync, SSH collection, recovery timers, and n8n SQLite reads.
          </Alert>
        )}
        {storageIssues.length > 0 && (
          <Alert severity="warning" sx={{ mt: 1.5 }}>
            Storage placement warning: {storageIssues.map((issue) => issue.message).join("; ")}. Use the read-only storage report and migrate-observability-storage.py in a safe window.
          </Alert>
        )}
        <Box sx={{ mt: 1.5 }}>
          <Stack direction="row" justifyContent="space-between" alignItems="center">
            <Typography variant="caption" color="text.secondary">hold sync outcomes (latest run)</Typography>
            <Typography variant="caption" color="text.secondary">{ok} ok / {fail} fail</Typography>
          </Stack>
          <Box sx={{ display: "flex", height: 12, borderRadius: 1, overflow: "hidden", bgcolor: "action.hover", mt: 0.5 }}>
            <Box sx={{ width: `${(ok / total) * 100}%`, bgcolor: "success.main" }} />
            <Box sx={{ width: `${(fail / total) * 100}%`, bgcolor: "error.main" }} />
          </Box>
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
            run {lr.start_ts || "—"} → {lr.end_ts || "—"} · duration {lr.duration_s ?? "—"}s · joined {joined.length ? joined.join(" + ") : "none"} · last pass {lp.ts || "—"}{passAge ? ` (${passAge})` : ""}
          </Typography>
          {lr.failover_proof && (
            <Typography variant="caption" color={lr.failover_recovered ? "text.secondary" : "warning.main"} component="div" sx={{ mt: 0.25 }}>
              failover proof: apply rc {lr.failover_apply_rc ?? "?"} · probe attempt {lr.failover_probe_attempt ?? "?"} rc {lr.failover_probe_rc ?? "?"} · recovered {lr.failover_recovered ? "yes" : "no"}
            </Typography>
          )}
        </Box>
        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(3,minmax(0,1fr))" }, gap: 1.25, mt: 1.5 }}>
          {nodes.map((n) => {
            const g = n.guidance || {};
            const net = nodeNet[n.name] || {};
            const res = resources[n.name] || {};
            const stale = Array.isArray(g.stale_peers) ? g.stale_peers : [];
            const pcount = Array.isArray(g.peers) ? g.peers.length : 0;
            return (
              <Box key={n.name} sx={{ p: 1.25, border: "1px solid", borderColor: "divider", borderRadius: 1.5, minWidth: 0 }}>
                <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1}>
                  <Typography variant="body2" sx={{ fontWeight: 700 }}>{n.name} <span className="muted" style={{ fontWeight: 400 }}>({n.role || "peer"})</span></Typography>
                  <Chip size="small" variant="outlined" label={n.backchannel_ip || "—"} sx={{ height: 20, fontSize: 10 }} />
                </Stack>
                <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
                  {n.iface} · {n.driver} · uplink {n.uplink || "—"}
                </Typography>
                <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap", mt: 0.75 }}>
                  <Chip size="small" color={g.action === "recover_primary" ? "error" : g.action === "monitor_rf_risk" || g.action === "peer_missing_alert" ? "warning" : g.action ? "success" : "default"}
                    label={g.action || (n.role === "host" ? "host role" : "no guidance")} sx={{ height: 20, fontSize: 10 }} />
                  {g.overall ? (
                    <Chip size="small" variant="outlined" label={`overall ${g.overall}`} sx={{ height: 20, fontSize: 10 }} />
                  ) : net.overall ? (
                    <Chip size="small" variant="outlined" color={net.overall === "healthy" ? "success" : net.overall === "degraded" ? "warning" : "default"}
                      label={`node ${net.overall}`} sx={{ height: 20, fontSize: 10 }} />
                  ) : null}
                  {g.severity && <Chip size="small" variant="outlined" label={g.severity} sx={{ height: 20, fontSize: 10 }} />}
                  {pcount > 0 && <Chip size="small" variant="outlined" label={`${pcount} peers`} sx={{ height: 20, fontSize: 10 }} />}
                  {res.flags && res.flags.length > 0 && (
                    <Chip size="small" variant="outlined" color={res.overall === "critical" ? "error" : "warning"}
                      label={`resource flags ${res.flags.length}`} sx={{ height: 20, fontSize: 10 }} />
                  )}
                </Stack>
                {stale.length > 0 && <Typography variant="caption" color="warning.main" component="div" sx={{ mt: 0.5 }}>stale peers: {stale.join(", ")}</Typography>}
                {g.overall && (
                  <Typography variant="caption" color={g.stale ? "warning.main" : "text.secondary"} component="div" sx={{ mt: 0.5 }}>
                    last sync {g.received || "—"}{g.stale ? " (stale)" : ""}
                  </Typography>
                )}
              </Box>
            );
          })}
        </Box>
        {Object.keys(resources).length > 0 && (
          <Box sx={{ mt: 1.5, p: 1.25, border: "1px solid", borderColor: resourceIssues.length ? (resourceSeverity === "error" ? "error.main" : "warning.main") : "divider", borderRadius: 1.5 }}>
            <Stack direction="row" spacing={0.75} useFlexGap alignItems="center" sx={{ flexWrap: "wrap" }}>
              <Typography variant="caption" color="text.secondary">Backchannel node resource contention (read-only)</Typography>
              <Chip size="small" color={resourceIssues.length ? resourceSeverity : "success"} variant="outlined"
                label={resourceIssues.length ? `${resourceIssues.length} flag${resourceIssues.length === 1 ? "" : "s"}` : "no flags"} sx={{ height: 20, fontSize: 10 }} />
            </Stack>
            <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(3,minmax(0,1fr))" }, gap: 1, mt: 0.75 }}>
              {Object.entries(resources).map(([name, r]) => {
                const cur = (r && r.current) || {};
                const win = (r && r.window_24h) || null;
                const flags = Array.isArray(r && r.flags) ? r.flags : [];
                const cpu = Number(cur.cpu_count);
                const load = Number(cur.load1);
                const perCpu = cpu > 0 && Number.isFinite(load) ? load / cpu : null;
                const tone = r && r.overall === "critical" ? "error" : r && r.overall === "warning" ? "warning" : "success";
                return (
                  <Box key={name} sx={{ minWidth: 0, p: 1, border: "1px solid", borderColor: flags.length ? (tone === "error" ? "error.main" : "warning.main") : "divider", borderRadius: 1 }}>
                    <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1}>
                      <Typography variant="body2" sx={{ fontWeight: 700 }}>{name} <span className="muted" style={{ fontWeight: 400 }}>({(r && r.role) || "node"})</span></Typography>
                      <Chip size="small" color={tone} variant="outlined" label={(r && r.overall) || "?"} sx={{ height: 18, fontSize: 9 }} />
                    </Stack>
                    <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.4 }}>
                      load {fmtNum(cur.load1, 2)}{perCpu != null ? ` (${fmtNum(perCpu, 2)}/cpu)` : ""} · IO full {fmtNum(cur.io_full, 2)}% · mem {fmtGB(cur.mem_avail_kb)} · swap {fmtGB(cur.swap_used_kb)} · D-state {cur.dstate ?? "—"}
                    </Typography>
                    {win && win.samples ? (
                      <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.25 }}>
                        24h peak IO {fmtNum(win.io_full_max, 1)}% · load {fmtNum(win.load1_max, 1)} · mem min {fmtGB(win.mem_avail_min_kb)} · swap max {fmtGB(win.swap_used_max_kb)} · D-state {win.dstate_max ?? "—"} · io-stalls {win.io_stall_events ?? "—"} · {win.samples} samples
                      </Typography>
                    ) : (
                      <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.25 }}>
                        current snapshot only; no local 24h history collected for remote node
                      </Typography>
                    )}
                    {flags.slice(0, 4).map((f, i) => (
                      <Typography key={`${f.kind}-${i}`} variant="caption" component="div" color={f.severity === "critical" ? "error.main" : "warning.main"}>
                        {f.message}
                      </Typography>
                    ))}
                    {flags.length > 4 && <Typography variant="caption" color="text.secondary" component="div">+{flags.length - 4} more flag(s) in backchannel.json</Typography>}
                  </Box>
                );
              })}
            </Box>
          </Box>
        )}
        {storageFiles.length > 0 && (
          <Box sx={{ mt: 1.5, p: 1.25, border: "1px solid", borderColor: storageIssues.length ? "warning.main" : "divider", borderRadius: 1.5 }}>
            <Stack direction="row" spacing={0.75} useFlexGap alignItems="center" sx={{ flexWrap: "wrap" }}>
              <Typography variant="caption" color="text.secondary">Observability storage placement (read-only)</Typography>
              <Chip size="small" color={storageIssues.length ? "warning" : "success"} variant="outlined"
                label={storageIssues.length ? `${storageIssues.length} issue${storageIssues.length === 1 ? "" : "s"}` : "hot DBs on /mnt/nvme"} sx={{ height: 20, fontSize: 10 }} />
            </Stack>
            {storageFiles.filter((f) => f.name.endsWith(".db")).map((f) => (
              <Typography key={f.name} variant="caption" component="div"
                color={(!f.on_nvme && (f.name === "lifecycle.db" || f.name === "desktop-forensics.db")) ? "warning.main" : "text.secondary"}
                sx={{ fontFamily: "monospace", fontSize: 10 }}>
                {f.name} → {f.resolved} · {f.mount || "?"} ({f.source || "?"}) · {f.size_bytes != null ? `${(f.size_bytes / 1048576).toFixed(1)} MB` : "?"}{f.symlink ? " · symlink" : ""}
              </Typography>
            ))}
          </Box>
        )}
        <Box sx={{ mt: 1.5, p: 1.25, border: "1px dashed", borderColor: "divider", borderRadius: 1.5 }}>
          <Stack direction="row" spacing={0.75} useFlexGap alignItems="center" sx={{ flexWrap: "wrap" }}>
            <Typography variant="caption" color="text.secondary">Host RF (read-only from iw)</Typography>
            {rfAge ? <Typography variant="caption" color="text.secondary">sampled {rfAge}</Typography> : null}
            <Chip size="small" variant="outlined" label={`mode ${rf.mode || "unknown"}`} sx={{ height: 20, fontSize: 10 }} />
            {rf.channel ? <Chip size="small" variant="outlined" label={`ch ${rf.channel}`} sx={{ height: 20, fontSize: 10 }} /> : null}
          </Stack>
          {rfIsAp && rfStations.length > 0 ? (
            <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "repeat(2,minmax(0,1fr))" }, gap: 1, mt: 0.75 }}>
              {rfStations.map((station) => {
                const sig = station.signal_avg_dbm ?? station.signal_dbm;
                const sigColor = sig == null ? "default" : sig >= -67 ? "success" : sig >= -75 ? "warning" : "error";
                const d = station.deltas || {};
                const deltaParts = [
                  d.tx_packets_delta != null ? `tx +${d.tx_packets_delta}` : null,
                  d.rx_packets_delta != null ? `rx +${d.rx_packets_delta}` : null,
                  d.tx_retries_delta != null ? `retries +${d.tx_retries_delta}` : null,
                  d.tx_failed_delta != null ? `failed +${d.tx_failed_delta}` : null,
                  d.beacon_loss_delta != null ? `beacon loss +${d.beacon_loss_delta}` : null,
                ].filter(Boolean);
                return (
                  <Box key={station.mac} sx={{ minWidth: 0 }}>
                    <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center" }}>
                      <Typography variant="caption" component="div" sx={{ fontFamily: "monospace" }}>{station.mac}</Typography>
                      {sig != null && <Chip size="small" color={sigColor} variant="outlined" label={`sig ${sig} dBm`} sx={{ height: 18, fontSize: 9 }} />}
                      {d.window_s != null && <Chip size="small" variant="outlined" label={`Δ ${d.window_s}s`} sx={{ height: 18, fontSize: 9 }} />}
                    </Stack>
                    <Typography variant="caption" color="text.secondary" component="div">
                      signal {station.signal_dbm ?? "—"} dBm{station.signal_avg_dbm != null ? ` (avg ${station.signal_avg_dbm})` : ""} · tx {station.tx_bitrate || "—"} · retries {station.tx_retries ?? "—"} / failed {station.tx_failed ?? "—"} · inactive {station.inactive_ms ?? "—"} ms · connected {station.connected_s ?? "—"} s
                    </Typography>
                    <Typography variant="caption" color={deltaParts.length ? "text.secondary" : "text.disabled"} component="div">
                      {deltaParts.length ? `since last sample: ${deltaParts.join(" · ")}` : "next 30s sample adds rx/tx counter deltas"}
                    </Typography>
                  </Box>
                );
              })}
            </Box>
          ) : (
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
              {rfIsAp ? "AP active; waiting for associated station counters." : "Host radio is not in AP mode (backchannel is armed on demand only)."}
            </Typography>
          )}
        </Box>
        {peers.length > 0 ? (
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1.25 }}>
            peer bus: {peers.map((p) => {
              const age = ageLabel(p.last_received || p.received);
              const stale = p.stale || p.stale_now;
              return `${p.node}=${p.overall || "?"}${stale ? ` (stale${age ? `, ${age}` : ""})` : ""}`;
            }).join(" · ")}
          </Typography>
        ) : (
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1.25 }}>
            peer bus: no peer summaries yet
          </Typography>
        )}
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1 }}>
          allowlisted requests ({requests.length}; the root request agent executes validated actions automatically)
        </Typography>
        {agentLast.action && (
          <Typography variant="caption" component="div" color={agentLast.rc === 0 ? "text.secondary" : "error.main"} sx={{ fontFamily: "monospace" }}>
            agent last: {agentLast.action} rc {agentLast.rc ?? "?"} · {agentLast.finished || "?"} · queue {agent.queue ?? 0} · results {agent.results ?? 0} · ledger {agent.ledger_rows ?? 0}
          </Typography>
        )}
        {requests.slice(-5).map((r, i) => (
          <Typography key={i} variant="caption" component="div" sx={{ fontFamily: "monospace" }}>
            {r.ts || "?"} · {r.node || "?"} · {r.action || "?"} · {r.status || "?"}
          </Typography>
        ))}
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1.25 }}>
          Provenance: <code>data/observability/backchannel.json</code> · host log and run evidence · read-only; n8n workflows and executions are in the new <a href="/app/#n8n">n8n tab</a>.
        </Typography>
      </CardContent>
    </Card>
  );
}

function CollapsibleSection({ id, title, caption, badges, defaultExpanded = false, keepMounted = false, children }) {
  const [expanded, setExpanded] = useState(() => {
    try {
      const saved = window.localStorage.getItem(`network.section.${id}`);
      return saved == null ? defaultExpanded : saved === "1";
    } catch {
      return defaultExpanded;
    }
  });
  const onChange = (_event, next) => {
    setExpanded(next);
    try { window.localStorage.setItem(`network.section.${id}`, next ? "1" : "0"); } catch {}
  };
  return (
    <Accordion disableGutters variant="outlined" expanded={expanded} onChange={onChange}
      sx={{ mb: 2, borderRadius: 2, borderColor: "divider", boxShadow: "none", "&:before": { display: "none" }, bgcolor: "background.paper" }}>
      <AccordionSummary expandIcon={<ExpandMoreIcon />} id={`network-section-${id}-header`}
        aria-controls={`network-section-${id}`}
        sx={{ minHeight: 56, "& .MuiAccordionSummary-content": { my: 1, minWidth: 0, alignItems: "center", flexWrap: "wrap", gap: 1 } }}>
        <Box sx={{ minWidth: 0 }}>
          <Typography component="h2" variant="h6">{title}</Typography>
          {caption && <Typography variant="caption" color="text.secondary" component="div">{caption}</Typography>}
        </Box>
        {badges}
      </AccordionSummary>
      <AccordionDetails id={`network-section-${id}`} sx={{ pt: 0 }}>
        {keepMounted
          ? <Box sx={{ display: expanded ? "block" : "none" }}>{children}</Box>
          : (expanded ? children : null)}
      </AccordionDetails>
    </Accordion>
  );
}

const LiveSection = memo(function LiveSection({ theme, dbIfaceNames, onInspectLive, onInspectLiveRow }) {
  const { live, error, history } = useNetworkLive();

  const namesKey = (dbIfaceNames || []).slice().sort().join("|");
  const liveNamesKey = Object.keys(live?.ifaces || {}).sort().join("|");
  const names = useMemo(() => {
    const set = new Set(dbIfaceNames || []);
    for (const n of Object.keys(live?.ifaces || {})) set.add(n);
    return [...set].sort();
  }, [namesKey, liveNamesKey]);
  const palette = [theme.palette.secondary.main, theme.palette.warning.main, theme.palette.primary.main, theme.palette.error.main];
  const sigDefs = useMemo(() => names.map((name, i) => ({
    key: "sig_" + liveKey(name), label: name, color: palette[i % palette.length],
  })), [names, theme]);
  const rttDefs = useMemo(() => names.map((name, i) => ({
    key: "rtt_" + liveKey(name), label: name, color: palette[i % palette.length],
  })), [names, theme]);
  const rateDefs = useMemo(() => names.map((name, i) => ({
    key: "rate_" + liveKey(name), label: name, color: palette[i % palette.length],
  })), [names, theme]);

  const available = Boolean(live && live.available);
  const stale = Boolean(live && live.stale);
  const ifaces = available ? Object.values(live.ifaces || {}).sort((a, b) => String(a.iface).localeCompare(String(b.iface))) : [];
  const hostMetrics = (live && live.host_metrics) || {};
  const stallSignals = [];
  if (available) {
    const addStall = (item, mode, text, logic) => {
      stallSignals.push({
        key: `${item.iface}:${text}`, mode, text: `${item.iface}: ${text}`, logic,
      });
    };
    for (const item of ifaces) {
      if (!item.connected) {
        addStall(item, "AUTO", `disconnected (${item.state || "unknown"})`,
          "nmcli reports not connected: link-down dispatcher or the 30s timer runs recover, reconnects the stored profile, then tries the allowed usbreset/driver-reload/xhci-reset methods if needed.");
      }
      if (item.connected && !item.gw_up) {
        addStall(item, "DIAGNOSTIC", `gateway ${item.gw || "?"} unreachable`,
          "nmcli still reports connected: the primary role probes the default gateway each cycle and disconnects/reconnects after two consecutive failed probes (hysteresis, no driver reload); secondary roles stay observe-only.");
      }
      if (item.rtt_ms != null && item.rtt_ms > 100) {
        addStall(item, "DIAGNOSTIC", `gateway RTT ${fmtNum(item.rtt_ms, 1)} ms > 100 ms`,
          "latency does not trigger a reset or failover; recover only acts on nmcli disconnected/absent state or repeated primary gateway-probe failure.");
      }
      if (item.signal_dbm != null && item.signal_dbm < -70) {
        addStall(item, "DIAGNOSTIC", `weak signal ${fmtNum(item.signal_dbm, 0)} dBm (< -70)`,
          "no automatic radio switch from signal threshold; secondary interfaces are selected by NetworkManager metric if the primary link drops.");
      }
      if (item.tx_failed != null && item.tx_failed > 0) {
        addStall(item, "DIAGNOSTIC", `tx_failed ${item.tx_failed}`,
          "does not trigger recovery by itself; stored rate-cap/powersave policy is reapplied by optimize or the 30s recover timer on connected links.");
      }
      if (item.tx_retries != null && item.tx_retries > 10) {
        addStall(item, "DIAGNOSTIC", `tx_retries ${item.tx_retries}`,
          "does not trigger recovery by itself; stored rate-cap/powersave policy is reapplied by optimize or the 30s recover timer on connected links.");
      }
      if (item.beacon_loss != null && item.beacon_loss > 50) {
        addStall(item, "DIAGNOSTIC", `beacon_loss ${item.beacon_loss} (cumulative)`,
          "cumulative station-dump counter, not a rate: no automatic action from this value; recover only reacts to nmcli disconnected or hardware absent.");
      }
      if ((item.rx_drop_delta || 0) > 0 || (item.tx_drop_delta || 0) > 0) {
        addStall(item, "DIAGNOSTIC", `drop delta rx +${item.rx_drop_delta || 0} / tx +${item.tx_drop_delta || 0}`,
          "counter delta is diagnostic only; recover does not trigger from drops while nmcli reports connected.");
      }
      if (item.power_save && item.power_save !== "off") {
        addStall(item, "POLICY", `power_save ${item.power_save}`,
          "optimize and the 30s recover timer reapply power_save off from the device policy; the up dispatcher also applies it on link up.");
      }
    }
  }

  return (
    <Box sx={{ mb: 2 }}>
      <Stack direction={{ xs: "column", sm: "row" }} justifyContent="space-between" spacing={1} alignItems={{ xs: "flex-start", sm: "center" }}>
        <Box>
          <Typography component="h2" variant="h6">Live network · 1 s</Typography>
          <Typography variant="caption" color="text.secondary">
            Host-side sampler: kernel counters, iw station dump, nmcli state, and a bounded gateway ping. No packet capture, no payloads.
          </Typography>
        </Box>
        <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }} alignItems="center">
          <Chip size="small" variant="outlined" label="live.json" />
          <Chip size="small" color={!available ? "default" : stale ? "warning" : "success"}
            label={!live ? "waiting" : !available ? "offline" : stale ? "stale" : "live"} />
          {available && <Chip size="small" variant="outlined" label={`age ${live.age_ms ?? "?"} ms`} />}
          {available && <Chip size="small" variant="outlined" label={`updated ${fmtClock(live.ts_ms)}`} />}
        </Stack>
      </Stack>

      {!available && (
        <Alert severity={error ? "warning" : "info"} sx={{ mt: 1.25 }}>
          {error || (live && live.error) || "Starting live sampler…"} — run{" "}
          <code>python3 scripts/maintenance/net-live.py --once</code> or enable{" "}
          <code>net-live.service</code>.
        </Alert>
      )}

      {available && (
        <>
          {stale && (
            <Alert severity="warning" sx={{ mt: 1.25, mb: 0.5 }}>
              Live snapshot is stale ({live.age_ms ?? "?"} ms old). Check <code>systemctl --user status net-live.service</code>.
            </Alert>
          )}
          <Alert severity={stallSignals.length ? "warning" : "success"} sx={{ mt: 1.25 }}>
            {stallSignals.length ? (
              <>
                <Typography variant="body2" sx={{ fontWeight: 600 }}>Live stall indicators ({stallSignals.length})</Typography>
                <Box component="ul" sx={{ m: 0, pl: 2 }}>
                  {stallSignals.map((sig) => (
                    <li key={sig.key}>
                      <Typography variant="caption" component="div"><strong>{sig.mode}</strong> · {sig.text}</Typography>
                      <Typography variant="caption" color="text.secondary" component="div">code logic: {sig.logic}</Typography>
                    </li>
                  ))}
                </Box>
              </>
            ) : (
              <Typography variant="body2">No live stall indicators (RTT ≤ 100 ms, signal ≥ −70 dBm, retries ≤ 10, tx_failed 0, beacon_loss ≤ 50, drop deltas 0, power_save off).</Typography>
            )}
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.75 }}>
              What the code does with this: the 30s timer and link-down dispatcher run <code>recover</code>, which reconnects enabled devices that nmcli reports disconnected and then walks allowed <code>usbreset</code>/<code>driver_reload</code>/<code>xhci_reset</code> recovery methods. While connected, it only reapplies <code>optimize</code> policy: metric, autoconnect, rate cap, power save, and txpower. Gateway/RTT/signal/tx counters and cumulative beacon loss are diagnostic and do not trigger recovery; <code>optimize</code>, <code>reset</code>, and <code>restore</code> remain explicit actions.
            </Typography>
          </Alert>
          <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(3,minmax(0,1fr))" }, gap: 2, mt: 1.5 }}>
            <MetricChart title="Live signal" subtitle="dBm per interface · 1 s client-side ring (last 120 s)"
              rows={history} defs={sigDefs} theme={theme} selected={null} zeroBased={false}
              thresholds={LIVE_SIGNAL_THRESHOLDS} onSelect={onInspectLiveRow} emptyText="Collecting live samples…"
              formatValue={fmtDbm} />
            <MetricChart title="Live gateway RTT" subtitle="ms per interface · bounded ICMP probe"
              rows={history} defs={rttDefs} theme={theme} selected={null} zeroBased
              thresholds={LIVE_RTT_THRESHOLDS} onSelect={onInspectLiveRow} emptyText="Collecting live samples…"
              formatValue={fmtMs} />
            <MetricChart title="Live throughput" subtitle="rx+tx Mbps per interface · /proc/net/dev deltas"
              rows={history} defs={rateDefs} theme={theme} selected={null} zeroBased
              onSelect={onInspectLiveRow} emptyText="Collecting live samples…"
              formatValue={fmtMbps} />
          </Box>
          <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(2,minmax(0,1fr))" }, gap: 2, mt: 1.5 }}>
            {ifaces.map((item) => {
              const mbps = item.rx_bps != null || item.tx_bps != null
                ? (Number(item.rx_bps || 0) + Number(item.tx_bps || 0)) / 1e6 : null;
              const fields = [
                ["signal", item.signal_dbm != null ? `${fmtNum(item.signal_dbm, 0)} dBm` : "—"],
                ["tx bitrate", item.tx_bitrate_mbps != null ? `${fmtNum(item.tx_bitrate_mbps, 1)} Mbps` : "—"],
                ["throughput", mbps != null ? `${fmtNum(mbps, 2)} Mbps` : "—"],
                ["rx / tx pkt", item.rx_pps != null ? `${fmtNum(item.rx_pps, 1)} / ${fmtNum(item.tx_pps, 1)} pps` : "—"],
                ["retries / failed", `${item.tx_retries ?? "—"} / ${item.tx_failed ?? "—"}`],
                ["beacon loss", item.beacon_loss != null ? String(item.beacon_loss) : "—"],
                ["rx drop delta", item.rx_drop_delta != null ? String(item.rx_drop_delta) : "—"],
                ["tx drop delta", item.tx_drop_delta != null ? String(item.tx_drop_delta) : "—"],
                ["power save", item.power_save || "—"],
              ];
              return (
                <Card key={item.iface}>
                  <CardContent sx={{ p: 1.75, "&:last-child": { pb: 1.5 } }}>
                    <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1}>
                      <Typography component="h3" variant="h6" sx={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace" }}>
                        {item.iface}
                      </Typography>
                      <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }}>
                        <Chip size="small" variant="outlined" color={item.connected ? "success" : "error"}
                          label={item.state || (item.connected ? "connected" : "down")} />
                        <Chip size="small" variant="outlined" color={item.gw_up ? "success" : "error"}
                          label={item.gw_up ? `gw ${fmtNum(item.rtt_ms, 1)} ms` : "gw down"} />
                        {onInspectLive && (
                          <Button size="small" variant="text" onClick={() => onInspectLive({ ...item, ts_ms: live.ts_ms, ts: live.ts })}
                            aria-label={`Inspect raw live data for ${item.iface}`} sx={{ minWidth: 44, minHeight: 44 }}>
                            Inspect
                          </Button>
                        )}
                      </Stack>
                    </Stack>
                    <Typography variant="caption" color="text.secondary">
                      {item.ssid || "no SSID"} · {item.connection || "no profile"}
                      {item.freq_mhz ? ` · ${fmtNum(item.freq_mhz, 0)} MHz` : ""}
                      {item.gw ? ` · gw ${item.gw}` : ""}
                    </Typography>
                    <Box sx={{ display: "grid", gridTemplateColumns: { xs: "repeat(2,minmax(0,1fr))", sm: "repeat(3,minmax(0,1fr))" }, gap: 1, mt: 1.25 }}>
                      {fields.map(([label, value]) => (
                        <Box key={label} sx={{ minWidth: 0 }}>
                          <Typography variant="caption" color="text.secondary" component="div">{label}</Typography>
                          <Typography variant="body2" sx={{ fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", fontSize: 12, wordBreak: "break-word" }}>
                            {value}
                          </Typography>
                        </Box>
                      ))}
                    </Box>
                  </CardContent>
                </Card>
              );
            })}
          </Box>
          <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1.5, flexWrap: "wrap" }}>
            <Chip size="small" variant="outlined" label={`host ${live.host || "?"}`} />
            <Chip size="small" variant="outlined" label={`load1 ${fmtNum(hostMetrics.load1, 2)}`} />
            <Chip size="small" variant="outlined" label={`io_full ${fmtNum(hostMetrics.io_full, 2)}%`} />
            <Chip size="small" variant="outlined" label={`mem ${fmtGB(hostMetrics.mem_avail_kb)}`} />
            <Chip size="small" variant="outlined" label={`swap ${fmtGB(hostMetrics.swap_used_kb)}`} />
            <Chip size="small" variant="outlined" label={`D-state ${hostMetrics.dstate ?? "—"}`} />
          </Stack>
        </>
      )}
    </Box>
  );
});

function DetailPanel({ selected, theme, onClose }) {
  if (!selected) return null;
  const rows = [];
  let title = "";
  let source = "";
  if (selected.type === "sample") {
    const r = selected.row;
    title = `Sample · ${r.iface || "?"} · ${fmtTs(r.ts_ms, r.ts)}`;
    source = "syswatch.db · samples";
    rows.push(["interface", r.iface], ["state", r.wifi], ["ssid", r.ssid || "—"], ["gateway", `${r.gw_ping || "?"} (${r.gw_up ? "up" : "down"})`],
      ["route", r.route || "—"], ["power save", r.power_save || "—"], ["signal", r.signal || "—"],
      ["IO pressure", fmtNum(r.io_full) + "%"], ["load 1m", fmtNum(r.load1)],
      ["mem available", fmtGB(r.mem_avail_kb)], ["swap used", fmtGB(r.swap_used_kb)],
      ["D-state procs", r.dstate ?? "—"], ["D-state GUI", r.dstate_gui ?? "—"]);
  } else if (selected.type === "event") {
    const e = selected.event;
    title = `Event · ${e.kind || "event"} · ${fmtTs(e.ts_ms, e.ts)}`;
    source = "syswatch.db · events";
    rows.push(["kind", e.kind || "—"], ["detail", e.detail || "—"], ["action", e.action || "—"], ["result", e.result || "—"]);
  } else if (selected.type === "device") {
    const d = selected.row;
    title = `Device sample · ${fmtTs(d.ts_ms, d.ts)}`;
    source = "syswatch.db · samples (device metrics)";
    rows.push(["IO pressure", fmtNum(d.io_full) + "%"], ["load 1m", fmtNum(d.load1)],
      ["mem available", fmtGB(d.mem_avail_kb)], ["swap used", fmtGB(d.swap_used_kb)],
      ["D-state procs", d.dstate ?? "—"], ["D-state GUI", d.dstate_gui ?? "—"]);
  } else if (selected.type === "live") {
    const it = selected.item || {};
    title = `Live interface · ${it.iface || "?"} · ${fmtClock(it.ts_ms)}`;
    source = "live.json · 1 s net-live sampler";
    for (const [key, value] of Object.entries(it)) {
      rows.push([key, value == null ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value)]);
    }
  } else if (selected.type === "liveRow") {
    const row = selected.row || {};
    title = `Live ring point · ${fmtClock(row.ts_ms)}`;
    source = "live.json · 1 s client-side ring (last 120 s)";
    for (const [key, value] of Object.entries(row)) {
      rows.push([key, value == null ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value)]);
    }
  }
  return (
    <Card sx={{ mt: 1.5 }}>
      <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
        <Stack direction="row" justifyContent="space-between" alignItems="center" spacing={1}>
          <Box>
            <Typography component="h3" variant="h6">{title}</Typography>
            <Typography variant="caption" color="text.secondary">provenance: {source}</Typography>
          </Box>
          <Button size="small" variant="text" onClick={onClose}>Clear</Button>
        </Stack>
        <Divider sx={{ my: 1.5 }} />
        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "repeat(2, minmax(0, 1fr))", lg: "repeat(3, minmax(0, 1fr))" }, gap: 1 }}>
          {rows.map(([label, value]) => (
            <Box key={label} sx={{ minWidth: 0 }}>
              <Typography variant="caption" color="text.secondary" component="div">{label}</Typography>
              <Typography variant="body2" sx={{ wordBreak: "break-word", fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace", fontSize: 12 }}>
                {String(value ?? "—")}
              </Typography>
            </Box>
          ))}
        </Box>
      </CardContent>
    </Card>
  );
}

export default function Network() {
  const theme = useTheme();
  const [state, setState] = useState({ data: null, error: null, loading: true, updated: 0 });
  const [nonce, setNonce] = useState(0);
  const [selected, setSelected] = useState(null);
  const [eventFilter, setEventFilter] = useState("all");
  const [backchannel, setBackchannel] = useState(null);

  useEffect(() => {
    let alive = true;
    let timer = null;
    let busy = false;
    const clearTimer = () => {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
    };
    const schedule = (ms) => {
      clearTimer();
      if (!alive || pageHidden()) return;
      timer = setTimeout(run, ms);
    };
    const run = async () => {
      if (!alive || pageHidden() || busy) return;
      clearTimer();
      busy = true;
      let nextMs = 15000;
      try {
        const next = await fetchJSON("/api/network?limit=300", 12000);
        if (!alive) return;
        setState({ data: next, error: null, loading: false, updated: Date.now() });
        nextMs = 15000;
      } catch (e) {
        if (!alive) return;
        setState((s) => ({ ...s, error: e.message || "request failed", loading: false }));
        nextMs = 5000;
      } finally {
        busy = false;
        if (alive) schedule(nextMs);
      }
    };
    const onVisibility = () => {
      if (pageHidden()) clearTimer();
      else if (!busy && !timer) run();
    };
    document.addEventListener("visibilitychange", onVisibility);
    if (!pageHidden()) run();
    return () => {
      alive = false;
      document.removeEventListener("visibilitychange", onVisibility);
      clearTimer();
    };
  }, [nonce]);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const d = await fetchJSON("/api/backchannel", 8000);
        if (alive) setBackchannel(d);
      } catch { /* panel stays on last snapshot */ }
    };
    load();
    const timer = setInterval(load, 30000);
    return () => { alive = false; clearInterval(timer); };
  }, []);

  const reload = useCallback(() => {
    setState((s) => ({ ...s, loading: true }));
    setNonce((n) => n + 1);
  }, []);

  const onSelectSample = useCallback(({ iface, row }) => {
    setSelected({ type: "sample", iface, row, ts_ms: row.ts_ms });
  }, []);
  const onSelectEvent = useCallback((event) => {
    setSelected({ type: "event", event, ts_ms: event.ts_ms });
  }, []);
  const onSelectDevice = useCallback((row) => {
    setSelected({ type: "device", row, ts_ms: row.ts_ms });
  }, []);
  const onSelectLive = useCallback((item) => {
    setSelected({ type: "live", item, ts_ms: item.ts_ms });
  }, []);
  const onSelectLiveRow = useCallback((row) => {
    setSelected({ type: "liveRow", row, ts_ms: row.ts_ms });
  }, []);
  const closeDetail = useCallback(() => setSelected(null), []);

  const data = state.data;
  const ifaceNames = useMemo(() => Object.keys(data?.series || {}).sort(), [data]);
  const device = data?.device || [];
  const eventCountsMap = {};
  for (const c of (data?.event_counts || [])) eventCountsMap[c.kind] = c.count;
  const eventGroups = data?.event_groups || {};
  const allEvents = data?.events || [];
  const filteredEvents = eventFilter === "all"
    ? allEvents
    : eventFilter === "other"
      ? allEvents.filter((ev) => !["wifi-down", "io-stall", "powersave-drift"].includes(ev.kind))
      : (eventGroups[eventFilter] || []);
  const memRows = useMemo(() => device.map((d) => ({
    ts: d.ts,
    ts_ms: d.ts_ms,
    mem_gb: typeof d.mem_avail_kb === "number" ? d.mem_avail_kb / 1048576 : null,
    swap_gb: typeof d.swap_used_kb === "number" ? d.swap_used_kb / 1048576 : null,
  })), [device]);

  const defsIo = useMemo(() => [{ key: "io_full", label: "IO pressure", color: theme.palette.warning.main, area: true }], [theme]);
  const defsLoad = useMemo(() => [{ key: "load1", label: "Load 1m", color: theme.palette.secondary.main, area: true }], [theme]);
  const defsMem = useMemo(() => [
    { key: "mem_gb", label: "Mem avail", color: theme.palette.success.main },
    { key: "swap_gb", label: "Swap used", color: theme.palette.error.main },
  ], [theme]);

  const summary = data?.summary || {};
  const windowHours = data?.window?.from_ms && data?.window?.to_ms
    ? (data.window.to_ms - data.window.from_ms) / 3600000 : null;
  const dbMissing = data && !data.available;
  const bcRun = backchannel?.latest_run || {};
  const bcHasRun = Boolean(bcRun.start_ts || bcRun.end_ts);

  return (
    <Box>
      <Stack direction={{ xs: "column", sm: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", sm: "center" }} spacing={1} sx={{ mb: 2 }}>
        <Box>
          <Stack direction="row" spacing={1} alignItems="center">
            <WifiIcon color="primary" />
            <Typography component="h1" variant="h4">Network &amp; devices</Typography>
          </Stack>
          <Typography variant="body2" color="text.secondary">
            Ongoing Wi-Fi connectivity and device telemetry from the shared SQLite syswatch store (read-only).
          </Typography>
        </Box>
        <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }} alignItems="center">
          <Chip size="small" variant="outlined" label={`db ${data?.source || "syswatch.db"}`} sx={{ minWidth: 104, justifyContent: "center" }} />
          <Chip size="small" color={!data?.available ? "default" : summary.online_now === summary.interface_count ? "success" : "warning"}
            label={data?.available ? `${summary.online_now ?? 0}/${summary.interface_count ?? 0} online` : "online…"}
            sx={{ minWidth: 96, justifyContent: "center" }} />
          <Chip size="small" variant="outlined" label={state.updated ? `updated ${fmtClock(state.updated)}` : "loading"}
            sx={{ minWidth: 122, justifyContent: "center" }} />
          <Button size="small" variant="outlined" startIcon={<RefreshIcon />} onClick={reload} disabled={state.loading} sx={{ minHeight: 44 }}>
            Refresh
          </Button>
          <Button size="small" variant="outlined"
            color={backchannel ? (bcHasRun ? (bcRun.pass ? "success" : "error") : "default") : "primary"}
            aria-label="Jump to recorded backchannel status"
            title="Jump to the recorded backchannel run status"
            onClick={() => document.getElementById("backchannel-panel")?.scrollIntoView({ behavior: "smooth", block: "start" })}
            sx={{ minHeight: 44 }}
          >
            {backchannel ? (bcHasRun ? `Backchannel ${bcRun.pass ? "PASS" : "FAIL"}` : "Backchannel no run") : "Backchannel"}
          </Button>
        </Stack>
      </Stack>

      <NetworkTopology data={data} backchannel={backchannel} />
      <NetworkHero data={data} backchannel={backchannel} />
      <MeshNodesPanel data={data} />
      <RustDeskPanel data={data} />
      <BackchannelPanel data={backchannel} />
      <AutoHealPanel />
      <CollapsibleSection id="live" title="Live telemetry & trend charts"
        caption="1-second client ring, thresholds, per-interface cards and stall logic."
        defaultExpanded
        badges={<Chip size="small" variant="outlined" label="1 s ring" />}>
        <LiveSection theme={theme} dbIfaceNames={ifaceNames} onInspectLive={onSelectLive} onInspectLiveRow={onSelectLiveRow} />
      </CollapsibleSection>

      {state.error && (
        <Alert severity="warning" sx={{ mb: 2 }}>Network API error: {state.error} (retrying in 5 s)</Alert>
      )}
      {!data && state.loading && (
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          Loading syswatch snapshot…
        </Typography>
      )}
      {data && dbMissing && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          syswatch database not available at <code>{data.db}</code>: {data.error || "unavailable"}. Mount /mnt/nvme/syswatch read-only into the dashboard container or set SYSWATCH_DB.
        </Alert>
      )}
      {data?.available && (
        <>
          <CollapsibleSection id="kpis" title="Snapshot KPIs"
            caption="Interface online %, gateway history, window sample count and host resource peaks."
            badges={<Chip size="small" variant="outlined" label={`${summary.online_now ?? 0}/${summary.interface_count ?? 0} online`} />}>
          <Box sx={{ display: "grid", gridTemplateColumns: { xs: "repeat(2,minmax(0,1fr))", md: "repeat(3,minmax(0,1fr))", lg: "repeat(6,minmax(0,1fr))" }, gap: 2, mb: 2 }}>
            <Kpi label="Interfaces" value={`${summary.online_now ?? 0}/${summary.interface_count ?? 0}`}
              hint="connected + gateway up now" color={summary.online_now === summary.interface_count ? "success.main" : "warning.main"} />
            <Kpi label="Gateway up" value={`${summary.gw_up_pct ?? "—"}%`} hint={`connected ${summary.connected_pct ?? "—"}%`} color="primary.main" />
            <Kpi label="Window" value={`${summary.window_samples ?? 0}`}
              hint={windowHours ? `${windowHours.toFixed(1)} h sampled · ${data.window.per_iface_limit}/iface cap` : "samples"} />
            <Kpi label="IO pressure" value={summary.io_full_max != null ? `${fmtNum(summary.io_full_max)}%` : "—"}
              hint={`avg ${summary.io_full_avg != null ? fmtNum(summary.io_full_avg) + "%" : "—"}`} color="warning.main" />
            <Kpi label="Load 1m" value={fmtNum(summary.load1_max)} hint={`avg ${fmtNum(summary.load1_avg)}`} color="secondary.main" />
            <Kpi label="Memory min" value={fmtGB(summary.mem_avail_min_kb)}
              hint={`swap max ${fmtGB(summary.swap_used_max_kb)} · D-state ${summary.dstate_max ?? "—"}`} color="success.main" />
          </Box>
          </CollapsibleSection>

          <CollapsibleSection id="timeline" title="Connectivity timeline"
            caption="One bar per sample interval from syswatch.db; markers are syswatch events. Click any bar or marker to drill in."
            badges={<><Chip size="small" variant="outlined" label={`${data.summary?.events_total ?? 0} events`} /><Chip size="small" variant="outlined" label={`${data.summary?.window_samples ?? 0} samples`} /></>}>
          <Card sx={{ mb: 0 }}>
            <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
              <Stack direction={{ xs: "column", sm: "row" }} justifyContent="space-between" spacing={1} alignItems={{ xs: "flex-start", sm: "center" }}>
                <Box>
                  <Typography component="h2" variant="h6">Connectivity timeline</Typography>
                  <Typography variant="caption" color="text.secondary">
                    One bar per sample interval from syswatch.db samples; markers below are syswatch events. Click any sample or event to drill into it.
                  </Typography>
                </Box>
                <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }}>
                  <Chip size="small" label="online + gw up" sx={{ bgcolor: theme.palette.success.main, color: "#0d1117" }} />
                  <Chip size="small" label="gw down" sx={{ bgcolor: theme.palette.warning.main, color: "#0d1117" }} />
                  <Chip size="small" label="wifi down" sx={{ bgcolor: theme.palette.error.main, color: "#fff" }} />
                </Stack>
              </Stack>
              <TimelineChart data={data} theme={theme} ifaceNames={ifaceNames}
                onSelectSample={onSelectSample} onSelectEvent={onSelectEvent}
              selected={selected?.type === "sample" || selected?.type === "event" ? selected : null} />
            </CardContent>
          </Card>
          </CollapsibleSection>

          <CollapsibleSection id="resources" title="Host resources"
            caption="IO pressure, load average, memory and swap from the shared syswatch samples."
            badges={<Chip size="small" variant="outlined" label={`IO max ${fmtNum(summary.io_full_max)}%`} />}>
          <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(3,minmax(0,1fr))" }, gap: 2, mb: 0 }}>
            <MetricChart title="IO pressure" subtitle="syswatch samples · device io_full (%)" rows={device} defs={defsIo}
              theme={theme} selected={selected?.type === "device" ? selected : null} onSelect={onSelectDevice} thresholds={DEVICE_IO_THRESHOLDS}
              formatValue={fmtPct} />
            <MetricChart title="Load average" subtitle="syswatch samples · load1" rows={device} defs={defsLoad}
              theme={theme} selected={selected?.type === "device" ? selected : null} onSelect={onSelectDevice} formatValue={fmtPlain} />
            <MetricChart title="Memory & swap" subtitle="syswatch samples · MemAvailable / SwapUsed (GB)" rows={memRows} defs={defsMem}
              theme={theme} selected={selected?.type === "device" ? selected : null} onSelect={onSelectDevice} formatValue={fmtGbChart} />
          </Box>
          </CollapsibleSection>

          <CollapsibleSection id="adapters-events" title="Adapters & stall/watchdog events"
            caption="Latest sample per interface and syswatch events; click any row, event, or filter chip to inspect."
            badges={<><Chip size="small" variant="outlined" label={`${(data.interfaces || []).length} adapters`} /><Chip size="small" variant="outlined" label={`${filteredEvents.length} shown events`} /></>}>
          <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", lg: "minmax(0,1fr) minmax(0,1fr)" }, gap: 2, mb: 0 }}>
            <Card variant="outlined">
              <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
                <Typography component="h2" variant="h6">Wi-Fi adapters</Typography>
                <Typography variant="caption" color="text.secondary">
                  Latest sample per interface from syswatch.db samples (click a row for full detail).
                </Typography>
                <Box sx={{ mt: 1.5, overflowX: "auto" }}>
                  <Box component="table" sx={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                    <Box component="thead">
                      <Box component="tr" sx={{ color: "text.secondary", textAlign: "left" }}>
                        <Box component="th" sx={{ py: 0.75, pr: 1 }}>interface</Box>
                        <Box component="th" sx={{ py: 0.75, pr: 1 }}>state</Box>
                        <Box component="th" sx={{ py: 0.75, pr: 1 }}>SSID</Box>
                        <Box component="th" sx={{ py: 0.75, pr: 1 }}>gw</Box>
                        <Box component="th" sx={{ py: 0.75, pr: 1 }}>route</Box>
                        <Box component="th" sx={{ py: 0.75, pr: 1 }}>win online</Box>
                        <Box component="th" sx={{ py: 0.75 }}>last seen</Box>
                      </Box>
                    </Box>
                    <Box component="tbody">
                      {(data.interfaces || []).map((iface) => {
                        const r = iface.latest || {};
                        const ok = r.connected && r.gw_up;
                        return (
                          <Box component="tr" key={iface.iface} onClick={() => iface.latest && onSelectSample({ iface: iface.iface, row: iface.latest })}
                            sx={{ cursor: iface.latest ? "pointer" : "default", borderTop: "1px solid", borderColor: "divider", "&:hover": { bgcolor: "action.hover" } }}>
                            <Box component="td" sx={{ py: 0.75, pr: 1, fontFamily: "ui-monospace, monospace" }}>{iface.iface}</Box>
                            <Box component="td" sx={{ py: 0.75, pr: 1 }}>
                              <Chip size="small" label={ok ? "connected" : r.connected ? "gw down" : "down"}
                                color={ok ? "success" : r.connected ? "warning" : "error"} variant="outlined" sx={{ height: 20, fontSize: 10 }} />
                            </Box>
                            <Box component="td" sx={{ py: 0.75, pr: 1 }}>{r.ssid || "—"}</Box>
                            <Box component="td" sx={{ py: 0.75, pr: 1 }}>{r.gw_ping || "—"}</Box>
                            <Box component="td" sx={{ py: 0.75, pr: 1, fontFamily: "ui-monospace, monospace" }}>{r.route || "—"}</Box>
                            <Box component="td" sx={{ py: 0.75, pr: 1 }}>{iface.connected_pct != null ? `${iface.connected_pct}%` : "—"}</Box>
                            <Box component="td" sx={{ py: 0.75 }}>{fmtTs(Date.parse(iface.last_ts || ""), iface.last_ts)}</Box>
                          </Box>
                        );
                      })}
                    </Box>
                  </Box>
                </Box>
              </CardContent>
            </Card>

            <Card variant="outlined">
              <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
                <Typography component="h2" variant="h6">Stall &amp; watchdog events</Typography>
                <Typography variant="caption" color="text.secondary">
                  syswatch.db events (wifi-down, io-stall, powersave-drift) · filter by kind, click to inspect.
                </Typography>
                <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 1, flexWrap: "wrap" }}>
                  {[
                    ["all", "all"],
                    ["wifi-down", `wifi-down ${eventCountsMap["wifi-down"] || 0}`],
                    ["io-stall", `io-stall ${eventCountsMap["io-stall"] || 0}`],
                    ["powersave-drift", `powersave ${eventCountsMap["powersave-drift"] || 0}`],
                    ["other", "other"],
                  ].map(([id, label]) => (
                    <Button key={id} size="small" variant={eventFilter === id ? "contained" : "outlined"}
                      aria-pressed={eventFilter === id}
                      onClick={() => setEventFilter(id)} sx={{ minWidth: 44, minHeight: 44, px: 1.25, py: 0.25, fontSize: 11 }}>
                      {label}
                    </Button>
                  ))}
                </Stack>
                <Box sx={{ mt: 1.25, maxHeight: 330, overflowY: "auto", border: "1px solid", borderColor: "divider", borderRadius: 1 }}>
                  {filteredEvents.length === 0 && (
                    <Typography variant="body2" color="text.secondary" sx={{ p: 1.5 }}>No events for this filter.</Typography>
                  )}
                  {filteredEvents.map((ev) => {
                    const active = selected && selected.type === "event" && selected.event.id === ev.id;
                    return (
                      <Box component="button" type="button" key={ev.id} onClick={() => onSelectEvent(ev)}
                        sx={{
                          display: "block", width: "100%", textAlign: "left", px: 1.25, py: 1,
                          border: 0, borderBottom: "1px solid", borderColor: "divider", cursor: "pointer",
                          bgcolor: active ? "action.selected" : "transparent", color: "inherit",
                          "&:hover": { bgcolor: "action.hover" },
                        }}>
                        <Stack direction="row" spacing={1} alignItems="center" useFlexGap sx={{ flexWrap: "wrap" }}>
                          <Typography variant="caption" color="text.secondary">{fmtTs(ev.ts_ms, ev.ts)}</Typography>
                          <Chip size="small" label={ev.kind || "event"}
                            color={ev.kind === "wifi-down" ? "error" : ev.kind === "io-stall" ? "secondary" : "warning"}
                            variant="outlined" sx={{ height: 20, fontSize: 10 }} />
                        </Stack>
                        <Typography variant="body2" sx={{ mt: 0.25, wordBreak: "break-word" }}>{ev.detail || "—"}</Typography>
                        <Typography variant="caption" color="text.secondary" sx={{ display: "block", wordBreak: "break-word" }}>
                          {ev.action || "—"}{ev.result ? ` → ${ev.result}` : ""}
                        </Typography>
                      </Box>
                    );
                  })}
                </Box>
              </CardContent>
            </Card>
          </Box>
          </CollapsibleSection>

          <DetailPanel selected={selected} theme={theme} onClose={closeDetail} />

          <CollapsibleSection id="settings" title="DB-managed settings" keepMounted
            caption="Shared settings table in syswatch.db (the same values read by syswatch, wifi-reconcile, and nebula-roam-tune)."
            badges={<Chip size="small" variant="outlined" label={`${(data.settings || []).length} keys`} />}>
          <Card sx={{ mt: 0 }} variant="outlined">
            <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
              <Typography component="h2" variant="h6">DB-managed settings</Typography>
              <Typography variant="caption" color="text.secondary">
                Shared settings table in syswatch.db (the same values read by syswatch, wifi-reconcile, and nebula-roam-tune).
              </Typography>
              <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", sm: "repeat(2,minmax(0,1fr))", lg: "repeat(3,minmax(0,1fr))" }, gap: 1, mt: 1.5 }}>
                {(data.settings || []).map((s) => (
                  <Box key={s.key} sx={{ px: 1.25, py: 0.75, border: "1px solid", borderColor: "divider", borderRadius: 1, minWidth: 0 }}>
                    <Typography variant="caption" color="text.secondary" component="div" sx={{ wordBreak: "break-word" }}>{s.key}</Typography>
                    <Typography variant="body2" sx={{ fontFamily: "ui-monospace, monospace", fontSize: 12, wordBreak: "break-word" }}>{String(s.value ?? "")}</Typography>
                  </Box>
                ))}
              </Box>
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1.5 }}>
                Provenance: SQLite <code>{data.db}</code> · tables samples / events / settings · read-only · per-interface cap {data.window?.per_iface_limit ?? "—"} · generated {data.generated_at || "—"}
              </Typography>
            </CardContent>
          </Card>
          </CollapsibleSection>
        </>
      )}
    </Box>
  );
}
