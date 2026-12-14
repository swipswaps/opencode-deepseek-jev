import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Divider,
  Skeleton,
  Stack,
  Typography,
  useTheme,
} from "@mui/material";
import RefreshIcon from "@mui/icons-material/Refresh";
import WifiIcon from "@mui/icons-material/Wifi";
import { fetchJSON } from "../lib.js";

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

function fmtGB(kb) {
  if (typeof kb !== "number" || !Number.isFinite(kb)) return "—";
  return (kb / 1048576).toFixed(2) + " GB";
}

function fmtNum(v, digits = 2) {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  return v.toFixed(digits);
}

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
  const d3 = typeof window !== "undefined" ? window.d3 : null;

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

function MetricChart({ title, subtitle, rows, defs, theme, height = 170, formatValue, selected, onSelect }) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const width = useWidth(wrapRef, 380);
  const d3 = typeof window !== "undefined" ? window.d3 : null;

  useEffect(() => {
    if (!d3 || !svgRef.current) return;
    const svg = d3.select(svgRef.current);
    svg.selectAll("*").remove();
    const clean = (rows || []).filter((r) => r.ts_ms != null);
    if (!clean.length) {
      svg.attr("viewBox", `0 0 ${width} 80`).attr("width", width).attr("height", 80);
      svg.append("text").attr("x", 12).attr("y", 42).attr("font-size", 12).attr("fill", theme.palette.text.secondary)
        .text("No device samples.");
      return;
    }
    const m = { top: 10, right: 12, bottom: 22, left: 42 };
    const plotW = Math.max(80, width - m.left - m.right);
    const plotH = Math.max(60, height - m.top - m.bottom);
    const from = clean[0].ts_ms;
    const to = clean[clean.length - 1].ts_ms;
    let max = 0;
    for (const row of clean) {
      for (const def of defs) {
        const v = Number(row[def.key]);
        if (Number.isFinite(v) && v > max) max = v;
      }
    }
    if (!Number.isFinite(max) || max <= 0) max = 1;
    const x = d3.scaleTime().domain([new Date(from), new Date(Math.max(to, from + 1000))]).range([m.left, m.left + plotW]);
    const y = d3.scaleLinear().domain([0, max * 1.12]).nice().range([m.top + plotH, m.top]);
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

    for (const def of defs) {
      const line = d3.line()
        .defined((d) => typeof d[def.key] === "number" && Number.isFinite(d[def.key]))
        .x((d) => x(new Date(d.ts_ms)))
        .y((d) => y(d[def.key]));
      if (def.area) {
        const area = d3.area()
          .defined((d) => typeof d[def.key] === "number" && Number.isFinite(d[def.key]))
          .x((d) => x(new Date(d.ts_ms)))
          .y0(y(0))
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
      .attr("fill", "transparent").style("cursor", "crosshair");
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
      if (row) onSelect(row);
    });
  }, [d3, rows, defs, theme, width, height, formatValue, selected, onSelect]);

  return (
    <Card sx={{ height: "100%" }}>
      <CardContent sx={{ p: 1.75, "&:last-child": { pb: 1.5 } }}>
        <Typography component="h3" variant="h6">{title}</Typography>
        {subtitle && <Typography variant="caption" color="text.secondary">{subtitle}</Typography>}
        <Box ref={wrapRef} sx={{ width: "100%", overflowX: "auto", mt: 0.5 }}>
          <svg ref={svgRef} style={{ display: "block" }} />
        </Box>
      </CardContent>
    </Card>
  );
}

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

  useEffect(() => {
    let alive = true;
    let timer = null;
    const run = async () => {
      try {
        const next = await fetchJSON("/api/network?limit=300", 12000);
        if (!alive) return;
        setState({ data: next, error: null, loading: false, updated: Date.now() });
        timer = setTimeout(run, 15000);
      } catch (e) {
        if (!alive) return;
        setState((s) => ({ ...s, error: e.message || "request failed", loading: false }));
        timer = setTimeout(run, 5000);
      }
    };
    run();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
  }, [nonce]);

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
  const closeDetail = useCallback(() => setSelected(null), []);

  const data = state.data;
  const ifaceNames = useMemo(() => Object.keys(data?.series || {}).sort(), [data]);
  const device = data?.device || [];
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
          <Chip size="small" variant="outlined" label={`db ${data?.source || "syswatch.db"}`} />
          {data?.available && (
            <Chip size="small" color={summary.online_now === summary.interface_count ? "success" : "warning"}
              label={`${summary.online_now ?? 0}/${summary.interface_count ?? 0} online`} />
          )}
          <Chip size="small" variant="outlined" label={state.updated ? `updated ${fmtClock(state.updated)}` : "loading"} />
          <Button size="small" variant="outlined" startIcon={<RefreshIcon />} onClick={reload} disabled={state.loading}>
            Refresh
          </Button>
        </Stack>
      </Stack>

      {state.error && (
        <Alert severity="warning" sx={{ mb: 2 }}>Network API error: {state.error} (retrying in 5 s)</Alert>
      )}
      {!data && state.loading && (
        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "repeat(2,minmax(0,1fr))", md: "repeat(3,minmax(0,1fr))" }, gap: 2 }}>
          {[0, 1, 2, 3, 4, 5].map((i) => (
            <Card key={i}><CardContent><Skeleton variant="text" width="55%" /><Skeleton variant="text" width="35%" height={32} /></CardContent></Card>
          ))}
        </Box>
      )}
      {data && dbMissing && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          syswatch database not available at <code>{data.db}</code>: {data.error || "unavailable"}. Mount /mnt/nvme/syswatch read-only into the dashboard container or set SYSWATCH_DB.
        </Alert>
      )}
      {data?.available && (
        <>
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

          <Card sx={{ mb: 2 }}>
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
              <TimelineChart data={data} theme={theme} selected={selected} ifaceNames={ifaceNames}
                onSelectSample={onSelectSample} onSelectEvent={onSelectEvent} />
            </CardContent>
          </Card>

          <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(3,minmax(0,1fr))" }, gap: 2, mb: 2 }}>
            <MetricChart title="IO pressure" subtitle="syswatch samples · device io_full (%)" rows={device} defs={defsIo}
              theme={theme} selected={selected} onSelect={onSelectDevice} formatValue={(v) => fmtNum(v) + "%"} />
            <MetricChart title="Load average" subtitle="syswatch samples · load1" rows={device} defs={defsLoad}
              theme={theme} selected={selected} onSelect={onSelectDevice} formatValue={(v) => fmtNum(v)} />
            <MetricChart title="Memory & swap" subtitle="syswatch samples · MemAvailable / SwapUsed (GB)" rows={memRows} defs={defsMem}
              theme={theme} selected={selected} onSelect={onSelectDevice} formatValue={(v) => fmtNum(v, 2) + "G"} />
          </Box>

          <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", lg: "minmax(0,1fr) minmax(0,1fr)" }, gap: 2, mb: 2 }}>
            <Card>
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

            <Card>
              <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
                <Typography component="h2" variant="h6">Watchdog events</Typography>
                <Typography variant="caption" color="text.secondary">
                  syswatch.db events · newest first (click to inspect).
                </Typography>
                <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1, flexWrap: "wrap" }}>
                  {(data.event_counts || []).slice(0, 5).map((c) => (
                    <Chip key={c.kind} size="small" variant="outlined" label={`${c.kind} ${c.count}`} />
                  ))}
                </Stack>
                <Box sx={{ mt: 1.25, maxHeight: 330, overflowY: "auto", border: "1px solid", borderColor: "divider", borderRadius: 1 }}>
                  {(data.events || []).length === 0 && (
                    <Typography variant="body2" color="text.secondary" sx={{ p: 1.5 }}>No events recorded.</Typography>
                  )}
                  {(data.events || []).map((ev) => {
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

          <DetailPanel selected={selected} theme={theme} onClose={closeDetail} />

          <Card sx={{ mt: 2 }}>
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
        </>
      )}
    </Box>
  );
}
