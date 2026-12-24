import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  Box,
  Button,
  ButtonBase,
  Card,
  CardContent,
  Checkbox,
  Chip,
  FormControlLabel,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from "@mui/material";
import { useTheme } from "@mui/material/styles";
import { useD3 } from "../d3Loader.js";
import { copyText, dateStr, fmtInt } from "../lib.js";
import {
  clusterMatches,
  clusterTimeRange,
  facetCounts,
  parseEvidenceHash,
  serializeEvidenceState,
  sortClusters,
} from "../evidenceState.js";
import IncidentClusterTable from "./IncidentClusterTable.jsx";
import RemediationPanel from "./RemediationPanel.jsx";
import TimeRangeControl from "./TimeRangeControl.jsx";

const LAYERS = ["hardware", "kernel", "settings", "runtime", "symptoms"];
const LAYER_COLORS = {
  hardware: "#79c0ff",
  kernel: "#d2a8ff",
  settings: "#ffa657",
  runtime: "#7ee787",
  symptoms: "#ff7b72",
};
const LANES = [
  { key: "io_full", label: "IO full %", max: 100, color: "#ff7b72" },
  { key: "dstate", label: "D-state", max: 20, color: "#d2a8ff" },
  { key: "load1", label: "load1", max: 24, color: "#79c0ff" },
  { key: "mem_gb", label: "free mem GB", max: 7, color: "#7ee787" },
  { key: "swap_gb", label: "swap GB", max: 7, color: "#ffa657" },
];

function shortText(text, n = 24) {
  const s = String(text || "");
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

function EvidenceGraph({ graph, selectedNode, onSelectNode, highlightIds, queryTerms, hiddenLayers }) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const zoomRef = useRef(null);
  const { d3 } = useD3();
  const theme = useTheme();
  const resetZoom = useCallback(() => {
    if (!d3 || !svgRef.current || !zoomRef.current) return;
    d3.select(svgRef.current).transition().duration(250).call(zoomRef.current.transform, d3.zoomIdentity);
  }, [d3]);
  useEffect(() => {
    const wrap = wrapRef.current;
    const svgEl = svgRef.current;
    if (!d3 || !wrap || !svgEl || !graph) return;
    const nodes = (graph.nodes || []).filter((n) => !(hiddenLayers || []).includes(n.layer));
    const edges = graph.edges || [];
    const visibleIds = new Set(nodes.map((n) => n.id));
    const layers = LAYERS.filter((l) => nodes.some((n) => n.layer === l))
      .concat([...new Set(nodes.map((n) => n.layer))].filter((l) => !LAYERS.includes(l)));
    if (!layers.length) return;
    const byLayer = {};
    for (const layer of layers) {
      byLayer[layer] = nodes.filter((n) => n.layer === layer)
        .sort((a, b) => String(a.label).localeCompare(String(b.label)));
    }
    const maxRows = Math.max(1, ...layers.map((l) => byLayer[l].length));
    const width = Math.max(900, wrap.clientWidth || 900);
    const colW = Math.floor(width / layers.length);
    const nodeW = Math.max(120, colW - 22);
    const nodeH = 48;
    const rowH = 62;
    const top = 48;
    const height = top + maxRows * rowH + 12;
    const svg = d3.select(svgEl);
    svg.selectAll("*").remove();
    svg.attr("viewBox", `0 0 ${width} ${height}`).attr("width", width).attr("height", height)
      .attr("role", "img").attr("aria-label", "Hardware, settings, services and symptom evidence graph");
    const root = svg.append("g").attr("class", "evidence-root");
    const zoom = d3.zoom().scaleExtent([0.5, 3]).on("zoom", (ev) => root.attr("transform", ev.transform));
    svg.call(zoom);
    svg.on("dblclick.zoom", null);
    zoomRef.current = zoom;
    const highlightSet = new Set(highlightIds || []);
    if (selectedNode) highlightSet.add(selectedNode);
    const terms = (queryTerms || []).map((t) => String(t).toLowerCase()).filter(Boolean);
    const pos = new Map();
    layers.forEach((layer, li) => {
      const x = li * colW + 11;
      root.append("rect").attr("x", li * colW).attr("y", 0).attr("width", colW - 2).attr("height", height)
        .attr("fill", LAYER_COLORS[layer] || theme.palette.text.secondary).attr("fill-opacity", 0.035);
      root.append("text").attr("x", x + 2).attr("y", 20).attr("font-size", 11).attr("font-weight", 700)
        .attr("fill", LAYER_COLORS[layer] || theme.palette.text.primary)
        .text(`${layer.toUpperCase()} (${byLayer[layer].length})`);
      byLayer[layer].forEach((n, ri) => pos.set(n.id, { x, y: top + ri * rowH, w: nodeW, h: nodeH, n }));
    });
    for (const e of edges) {
      if (!visibleIds.has(e.from) || !visibleIds.has(e.to)) continue;
      const a = pos.get(e.from);
      const b = pos.get(e.to);
      if (!a || !b) continue;
      const x1 = a.x + a.w / 2;
      const y1 = a.y + a.h / 2;
      const x2 = b.x + b.w / 2;
      const y2 = b.y + b.h / 2;
      const mx = (x1 + x2) / 2;
      const incidentToSelection = selectedNode && (e.from === selectedNode || e.to === selectedNode);
      const withinHighlight = !selectedNode && highlightSet.size > 0 && highlightSet.has(e.from) && highlightSet.has(e.to);
      const related = Boolean(incidentToSelection || withinHighlight);
      const hasHighlight = Boolean(selectedNode || highlightSet.size);
      root.append("path")
        .attr("d", `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`)
        .attr("fill", "none")
        .attr("stroke", e.inferred ? theme.palette.warning.main : theme.palette.text.secondary)
        .attr("stroke-width", related ? 2.2 : 1)
        .attr("stroke-dasharray", e.inferred ? "4 4" : "0")
        .attr("stroke-opacity", hasHighlight ? (related ? 0.95 : 0.16) : 0.38);
    }
    for (const p of pos.values()) {
      const n = p.n;
      const selected = n.id === selectedNode;
      const highlighted = highlightSet.has(n.id);
      const hay = `${n.label || ""} ${n.detail || ""} ${n.layer || ""} ${n.id || ""}`.toLowerCase();
      const matchesQuery = !terms.length || terms.every((t) => hay.includes(t));
      const g = root.append("g")
        .attr("class", "evidence-node")
        .attr("data-id", n.id)
        .attr("tabindex", 0)
        .attr("opacity", matchesQuery ? 1 : 0.35)
        .attr("role", "button")
        .attr("aria-label", `${n.label} (${n.layer}): ${n.detail}`)
        .style("cursor", "pointer");
      g.append("title").text(`${n.label}\n${n.detail}`);
      g.append("rect")
        .attr("x", p.x).attr("y", p.y).attr("width", p.w).attr("height", p.h).attr("rx", 6)
        .attr("fill", theme.palette.background.paper)
        .attr("stroke", selected || highlighted ? theme.palette.primary.main : (LAYER_COLORS[n.layer] || theme.palette.divider))
        .attr("stroke-width", selected ? 2.5 : highlighted ? 2 : 1);
      g.append("text").attr("x", p.x + 8).attr("y", p.y + 17).attr("font-size", 11).attr("font-weight", 700)
        .attr("fill", theme.palette.text.primary).text(shortText(n.label, 22));
      g.append("text").attr("x", p.x + 8).attr("y", p.y + 32).attr("font-size", 9.5)
        .attr("fill", theme.palette.text.secondary)
        .text(`${fmtInt(n.occurrences || 0)} hits · ${fmtInt(n.cluster_count || n.clusters || 0)} clusters`);
      g.on("click", () => onSelectNode(n.id))
        .on("keydown", (ev) => {
          if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelectNode(n.id); }
        });
    }
  }, [d3, graph, selectedNode, onSelectNode, theme, highlightIds, queryTerms, hiddenLayers]);
  return (
    <Box ref={wrapRef} sx={{ overflowX: "auto", width: "100%", position: "relative" }}>
      <Button
        size="small"
        variant="outlined"
        onClick={resetZoom}
        sx={{ position: "absolute", top: 8, right: 8, zIndex: 2, minHeight: 44, bgcolor: "background.paper" }}
      >
        Reset view
      </Button>
      <svg ref={svgRef} className="evidence-graph" style={{ display: "block", minHeight: 220 }} />
    </Box>
  );
}

function TimelineChart({ timeline, rangeHours, win, onWindowChange, selectedIncident, onSelectIncident, selectedChange, onSelectChange }) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const tipRef = useRef(null);
  const { d3 } = useD3();
  const theme = useTheme();
  useEffect(() => {
    const wrap = wrapRef.current;
    const svgEl = svgRef.current;
    if (!d3 || !wrap || !svgEl || !timeline || !Array.isArray(timeline.samples)) return;
    const all = [...timeline.samples].sort((a, b) => Number(a.t) - Number(b.t));
    if (!all.length) return;
    const maxT = d3.max(all, (d) => Number(d.t)) || Date.now();
    const minT = d3.min(all, (d) => Number(d.t)) || maxT;
    const endT = win?.to ? Math.min(maxT, Number(win.to)) : maxT;
    const startT = win?.from
      ? Math.max(minT, Number(win.from))
      : (rangeHours > 0 ? Math.max(minT, endT - rangeHours * 3600 * 1000) : minT);
    const samples = all.filter((d) => d.t >= startT && d.t <= endT);
    const incidents = (timeline.incidents || []).filter((i) => i.end >= startT && i.start <= endT);
    const changes = (timeline.config_changes || []).filter((c) => c.t >= startT && c.t <= endT);
    const width = Math.max(760, wrap.clientWidth || 760);
    const left = 86;
    const right = 18;
    const top = 18;
    const ctxH = 44;
    const ctxY = top;
    const lanesTop = top + ctxH + 14;
    const laneH = 46;
    const plotW = Math.max(120, width - left - right);
    const plotH = LANES.length * laneH;
    const height = lanesTop + plotH + 30;
    const svg = d3.select(svgEl);
    svg.selectAll("*").remove();
    svg.attr("viewBox", `0 0 ${width} ${height}`).attr("width", width).attr("height", height)
      .attr("role", "img").attr("aria-label", "Incident swimlane timeline of IO, D-state, load, memory, swap, events and config changes");
    const x = d3.scaleUtc().domain([new Date(startT), new Date(Math.max(endT, startT + 1000))]).range([left, left + plotW]);
    // Pointer overlay sits below incident/change hit targets.
    const overlay = svg.append("rect")
      .attr("x", left).attr("y", lanesTop).attr("width", plotW).attr("height", plotH)
      .attr("fill", "transparent").style("cursor", "crosshair");
    // Incident spans behind lanes.
    incidents.forEach((inc) => {
      const x0 = x(new Date(Math.max(inc.start, startT)));
      const x1 = x(new Date(Math.min(inc.end, endT)));
      if (x1 <= x0) return;
      const g = svg.append("g").attr("class", "timeline-incident").attr("tabindex", 0).attr("role", "button")
        .attr("aria-label", `Incident: ${inc.title}. ${inc.summary}`).style("cursor", "pointer");
      g.append("title").text(`${inc.title}\n${inc.summary}`);
      g.append("rect").attr("x", x0).attr("y", lanesTop).attr("width", Math.max(2, x1 - x0)).attr("height", plotH)
        .attr("fill", selectedIncident === inc.id ? "#ff7b72" : "#ffa657")
        .attr("fill-opacity", selectedIncident === inc.id ? 0.22 : 0.10)
        .attr("stroke", selectedIncident === inc.id ? "#ff7b72" : "none").attr("stroke-width", 1);
      g.on("click", () => onSelectIncident(inc.id))
        .on("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelectIncident(inc.id); } });
    });
    LANES.forEach((lane, li) => {
      const yTop = lanesTop + li * laneH;
      const base = yTop + laneH - 12;
      const vals = samples.map((d) => Number(d[lane.key]) || 0);
      const maxV = Math.max(lane.max, d3.max(vals) || 0);
      const y = d3.scaleLinear().domain([0, maxV]).range([base, yTop + 10]);
      svg.append("text").attr("x", 6).attr("y", yTop + 20).attr("font-size", 10).attr("fill", theme.palette.text.secondary)
        .attr("font-weight", 600).text(lane.label);
      svg.append("line").attr("x1", left).attr("x2", left + plotW).attr("y1", yTop + laneH - 10).attr("y2", yTop + laneH - 10)
        .attr("stroke", theme.palette.divider);
      const area = d3.area().x((d) => x(new Date(d.t))).y0(base).y1((d) => y(Number(d[lane.key]) || 0)).curve(d3.curveMonotoneX);
      const line = d3.line().x((d) => x(new Date(d.t))).y((d) => y(Number(d[lane.key]) || 0)).curve(d3.curveMonotoneX);
      if (samples.length) {
        svg.append("path").datum(samples).attr("d", area).attr("fill", lane.color).attr("fill-opacity", 0.16);
        svg.append("path").datum(samples).attr("d", line).attr("fill", "none").attr("stroke", lane.color).attr("stroke-width", 1.5);
      }
      // Event-count ticks at lane bottom.
      const evKey = li === 0 ? "io_stall" : (li === 1 ? "wifi_down" : null);
      if (evKey) {
        samples.filter((s) => Number(s[evKey]) > 0).forEach((s) => {
          svg.append("rect").attr("x", x(new Date(s.t)) - 1).attr("y", base - 3).attr("width", 2).attr("height", 4)
            .attr("fill", li === 0 ? "#ff7b72" : "#d2a8ff").attr("opacity", 0.7);
        });
      }
    });
    for (const c of changes) {
      const cx = x(new Date(c.t));
      const g = svg.append("g").attr("class", "timeline-change").attr("tabindex", 0).attr("role", "button")
        .attr("aria-label", `Config change: ${c.title}`).style("cursor", "pointer");
      g.append("title").text(`${dateStr(c.t)} · ${c.title}`);
      g.append("line").attr("x1", cx).attr("x2", cx).attr("y1", lanesTop).attr("y2", lanesTop + plotH)
        .attr("stroke", "#ffa657").attr("stroke-width", selectedChange === c.t ? 2.2 : 1).attr("stroke-dasharray", "3 3");
      g.append("circle").attr("cx", cx).attr("cy", lanesTop + 5).attr("r", selectedChange === c.t ? 4.5 : 3)
        .attr("fill", "#ffa657");
      g.on("click", () => onSelectChange(c))
        .on("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelectChange(c); } });
    }
    const spanHours = Math.max(0, (endT - startT) / 3600000);
    const axis = d3.axisBottom(x).ticks(width < 560 ? 4 : 7)
      .tickFormat(d3.timeFormat(spanHours > 0 && spanHours <= 48 ? "%H:%M" : "%b %d")).tickSizeOuter(0);
    svg.append("g").attr("transform", `translate(0,${lanesTop + plotH + 2})`).call(axis)
      .attr("color", theme.palette.text.secondary);

    // Focus+context brush: a compact strip over the full span drives the
    // detail window. Programmatic moves from props are recognised by the
    // equal-window guard so they do not feed back into React state.
    const xAll = d3.scaleUtc().domain([new Date(minT), new Date(Math.max(maxT, minT + 1000))]).range([left, left + plotW]);
    const stride = Math.max(1, Math.ceil(all.length / 400));
    const ctxSamples = all.filter((_, i) => i % stride === 0 || i === all.length - 1);
    svg.append("text").attr("x", 6).attr("y", ctxY + 20).attr("font-size", 10).attr("fill", theme.palette.text.secondary)
      .attr("font-weight", 600).text("CONTEXT");
    const ctxYScale = d3.scaleLinear().domain([0, Math.max(100, d3.max(all, (d) => Number(d.io_full) || 0))]).range([ctxY + ctxH - 4, ctxY + 6]);
    const ctxArea = d3.area().x((d) => xAll(new Date(d.t))).y0(ctxY + ctxH - 4).y1((d) => ctxYScale(Number(d.io_full) || 0)).curve(d3.curveMonotoneX);
    svg.append("path").datum(ctxSamples).attr("d", ctxArea)
      .attr("fill", theme.palette.text.secondary).attr("fill-opacity", 0.18).attr("stroke", "none");
    svg.append("rect").attr("x", left).attr("y", ctxY).attr("width", plotW).attr("height", ctxH)
      .attr("fill", "none").attr("stroke", theme.palette.divider);
    const brush = d3.brushX()
      .extent([[left, ctxY], [left + plotW, ctxY + ctxH]])
      .on("end", (ev) => {
        if (!onWindowChange) return;
        if (!ev.selection) {
          if (win?.from || win?.to) onWindowChange({ from: 0, to: 0 });
          return;
        }
        const [bx0, bx1] = ev.selection;
        const from = Math.round(xAll.invert(bx0).getTime());
        const to = Math.round(xAll.invert(bx1).getTime());
        if (from === Number(win?.from || 0) && to === Number(win?.to || 0)) return;
        onWindowChange({ from, to });
      });
    const brushG = svg.append("g").attr("class", "timeline-brush").attr("aria-label", "Drag to select a time window").call(brush);
    if (win?.from || win?.to) {
      const b0 = xAll(new Date(Math.max(minT, Number(win.from || minT))));
      const b1 = xAll(new Date(Math.min(maxT, Number(win.to || maxT))));
      brushG.call(brush.move, [b0, b1]);
    }

    // Crosshair with click-to-stick: DOM-only updates (no React state) keep
    // pointer movement within one frame of paint work.
    const tip = tipRef.current;
    const cross = svg.append("g").attr("class", "timeline-crosshair").attr("opacity", 0);
    const crossLine = cross.append("line").attr("y1", lanesTop).attr("y2", lanesTop + plotH)
      .attr("stroke", theme.palette.primary.main).attr("stroke-width", 1);
    let pinned = null;
    const showSample = (sample, clientX) => {
      const cx = x(new Date(sample.t));
      cross.attr("opacity", 1);
      crossLine.attr("x1", cx).attr("x2", cx);
      if (tip) {
        const wrapW = wrap.clientWidth || width;
        const leftPx = Math.max(8, Math.min(clientX - wrap.getBoundingClientRect().left + 14, Math.max(8, wrapW - 210)));
        tip.style.display = "block";
        tip.style.left = leftPx + "px";
        tip.textContent =
          `${dateStr(sample.t)} · IO ${Number(sample.io_full || 0).toFixed(1)}% · D ${sample.dstate ?? 0} · load ${Number(sample.load1 || 0).toFixed(2)} · free ${Number(sample.mem_gb || 0).toFixed(2)}GB · swap ${Number(sample.swap_gb || 0).toFixed(2)}GB · io_stall ${sample.io_stall ?? 0} · wifi_down ${sample.wifi_down ?? 0}`;
      }
    };
    const hideSample = () => {
      if (pinned) return;
      cross.attr("opacity", 0);
      if (tip) tip.style.display = "none";
    };
    overlay
      .on("pointermove", (ev) => {
        const [mx] = d3.pointer(ev);
        const when = x.invert(mx).getTime();
        const idx = d3.bisectLeft(samples, when, (d) => Number(d.t));
        const candidates = [samples[Math.max(0, idx - 1)], samples[Math.min(samples.length - 1, idx)]].filter(Boolean);
        if (!candidates.length) return;
        const nearest = candidates.reduce((best, d) => (Math.abs(Number(d.t) - when) < Math.abs(Number(best.t) - when) ? d : best), candidates[0]);
        showSample(pinned || nearest, ev.clientX);
      })
      .on("pointerleave", hideSample)
      .on("click", (ev) => {
        const [mx] = d3.pointer(ev);
        const when = x.invert(mx).getTime();
        const idx = d3.bisectLeft(samples, when, (d) => Number(d.t));
        const candidates = [samples[Math.max(0, idx - 1)], samples[Math.min(samples.length - 1, idx)]].filter(Boolean);
        if (!candidates.length) return;
        const nearest = candidates.reduce((best, d) => (Math.abs(Number(d.t) - when) < Math.abs(Number(best.t) - when) ? d : best), candidates[0]);
        pinned = pinned && Number(pinned.t) === Number(nearest.t) ? null : nearest;
        if (!pinned) hideSample();
        else showSample(pinned, ev.clientX);
      });
    if (tip) tip.style.display = "none";
  }, [d3, timeline, rangeHours, win, onWindowChange, selectedIncident, onSelectIncident, selectedChange, onSelectChange, theme]);
  return (
    <Box ref={wrapRef} sx={{ overflowX: "auto", width: "100%", position: "relative" }}>
      <svg ref={svgRef} className="incident-timeline-chart" style={{ display: "block", minHeight: 220 }} />
      <Box
        ref={tipRef}
        aria-live="polite"
        sx={{
          display: "none", position: "absolute", top: 8, maxWidth: 320, px: 1, py: 0.75, borderRadius: 1,
          bgcolor: "background.paper", border: "1px solid", borderColor: "divider", fontSize: 11,
          pointerEvents: "none", zIndex: 3, boxShadow: 2,
        }}
      />
    </Box>
  );
}

function TimelineDataTable({ timeline, win }) {
  const all = [...(timeline?.samples || [])].sort((a, b) => Number(a.t) - Number(b.t));
  const rows = (win?.from || win?.to)
    ? all.filter((d) => (!win.from || Number(d.t) >= Number(win.from)) && (!win.to || Number(d.t) <= Number(win.to)))
    : all;
  const step = Math.max(1, Math.ceil(rows.length / 40));
  const shown = rows.filter((_, i) => i % step === 0);
  if (!rows.length) return null;
  return (
    <Box component="details" sx={{ mt: 1 }}>
      <Box component="summary" sx={{ cursor: "pointer", minHeight: 44, display: "flex", alignItems: "center" }}>
        <Typography variant="caption" color="primary">Show timeline data table ({fmtInt(rows.length)} buckets{step > 1 ? `, sampled every ${step}` : ""})</Typography>
      </Box>
      <TableContainer sx={{ maxHeight: 300, overflow: "auto", border: "1px solid", borderColor: "divider", borderRadius: 1, mt: 0.5 }}>
        <Table size="small" aria-label="Incident timeline samples">
          <TableHead>
            <TableRow>
              <TableCell>Time</TableCell><TableCell align="right">IO full %</TableCell><TableCell align="right">D-state</TableCell>
              <TableCell align="right">load1</TableCell><TableCell align="right">free mem GB</TableCell><TableCell align="right">swap GB</TableCell>
              <TableCell align="right">io_stall</TableCell><TableCell align="right">wifi_down</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {shown.map((d) => (
              <TableRow key={d.t}>
                <TableCell>{dateStr(d.t)}</TableCell>
                <TableCell align="right">{Number(d.io_full || 0).toFixed(1)}</TableCell>
                <TableCell align="right">{d.dstate ?? 0}</TableCell>
                <TableCell align="right">{Number(d.load1 || 0).toFixed(2)}</TableCell>
                <TableCell align="right">{Number(d.mem_gb || 0).toFixed(2)}</TableCell>
                <TableCell align="right">{Number(d.swap_gb || 0).toFixed(2)}</TableCell>
                <TableCell align="right">{d.io_stall ?? 0}</TableCell>
                <TableCell align="right">{d.wifi_down ?? 0}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
    </Box>
  );
}

export default function IncidentExplorer() {
  const [index, setIndex] = useState(null);
  const [timeline, setTimeline] = useState(null);
  const [error, setError] = useState("");
  const initialEv = () => parseEvidenceHash(typeof window !== "undefined" ? window.location.hash : "");
  const [query, setQuery] = useState(() => initialEv().q);
  const [showNoise, setShowNoise] = useState(() => initialEv().noise);
  const [sev, setSev] = useState(() => initialEv().sev);
  const [sort, setSort] = useState(() => initialEv().sort);
  const [dir, setDir] = useState(() => initialEv().dir);
  const [win, setWin] = useState(() => { const s = initialEv(); return { from: s.from, to: s.to }; });
  const [rangeHours, setRangeHours] = useState(48);
  const [selectedNode, setSelectedNode] = useState(() => initialEv().entity);
  const [selectedIncident, setSelectedIncident] = useState(() => initialEv().incident);
  const [selectedChange, setSelectedChange] = useState(null);
  const [selectedClusterId, setSelectedClusterId] = useState(() => initialEv().cluster);
  const [hiddenLayers, setHiddenLayers] = useState([]);
  const lastWrittenHash = useRef("");

  useEffect(() => {
    const qs = serializeEvidenceState({
      from: win.from, to: win.to, entity: selectedNode, cluster: selectedClusterId,
      incident: selectedIncident, q: query, sev, noise: showNoise, sort, dir,
    });
    const hash = "#evidence" + (qs ? `?${qs}` : "");
    lastWrittenHash.current = hash;
    if (window.location.hash !== hash) window.history.replaceState(null, "", hash);
  }, [win, selectedNode, selectedClusterId, selectedIncident, query, sev, showNoise, sort, dir]);

  useEffect(() => {
    const onHash = () => {
      if (window.location.hash === lastWrittenHash.current) return;
      const s = parseEvidenceHash(window.location.hash);
      setWin({ from: s.from, to: s.to });
      setSelectedNode(s.entity);
      setSelectedClusterId(s.cluster);
      setSelectedIncident(s.incident);
      setQuery(s.q);
      setSev(s.sev);
      setShowNoise(s.noise);
      setSort(s.sort);
      setDir(s.dir);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    let stop = false;
    const load = async () => {
      try {
        const [ir, tr] = await Promise.all([
          fetch("/api/incidents", { cache: "no-store" }),
          fetch("/api/incident-timeline", { cache: "no-store" }),
        ]);
        if (!ir.ok) throw new Error(`incidents HTTP ${ir.status}`);
        const [ij, tj] = await Promise.all([ir.json(), tr.ok ? tr.json() : null]);
        if (!stop) { setIndex(ij); setTimeline(tj); setError(""); }
      } catch (e) {
        if (!stop) setError(String(e?.message || e));
      }
    };
    load();
    const timer = setInterval(load, 60000);
    return () => { stop = true; clearInterval(timer); };
  }, []);

  const clusters = Array.isArray(index?.clusters) ? index.clusters : [];
  const nodes = Array.isArray(index?.graph?.nodes) ? index.graph.nodes : [];
  const incidents = Array.isArray(index?.incidents) ? index.incidents : [];
  const changes = Array.isArray(timeline?.config_changes) ? timeline.config_changes : [];
  const terms = useMemo(() => query.toLowerCase().split(/\s+/).filter(Boolean), [query]);
  const baseRows = useMemo(() => clusters.filter((c) => clusterMatches(c, {
    q: query, sev: "all", noise: showNoise, entity: selectedNode, from: win.from, to: win.to,
  })), [clusters, query, showNoise, selectedNode, win]);
  const facets = useMemo(() => facetCounts(baseRows), [baseRows]);
  const filtered = useMemo(() => sortClusters(
    baseRows.filter((c) => sev === "all" || String(c.severity || "").toLowerCase() === sev),
    sort, dir,
  ), [baseRows, sev, sort, dir]);
  const selectedCluster = clusters.find((c) => c.signature_hash === selectedClusterId) || filtered[0] || null;
  const selectedNodeObj = nodes.find((n) => n.id === selectedNode) || null;
  const selectedIncidentObj = incidents.find((i) => i.id === selectedIncident) || null;
  const selectedChangeObj = selectedChange || null;
  const highlightIds = useMemo(
    () => (selectedNode ? [selectedNode] : (selectedCluster?.entities || [])),
    [selectedNode, selectedCluster],
  );

  const onSelectCluster = useCallback((id) => setSelectedClusterId(id), []);
  const handleNode = useCallback((id) => setSelectedNode((prev) => (prev === id ? "" : id)), []);
  const handleIncident = (id) => {
    if (selectedIncident === id) {
      setSelectedIncident("");
      setWin({ from: 0, to: 0 });
      return;
    }
    setSelectedIncident(id);
    const inc = incidents.find((i) => i.id === id);
    if (inc) setWin({ from: Number(inc.start) || 0, to: Number(inc.end) || 0 });
  };
  const patchClusterState = useCallback((patch) => {
    if (patch.q !== undefined) setQuery(patch.q);
    if (patch.sev !== undefined) setSev(patch.sev);
    if (patch.noise !== undefined) setShowNoise(Boolean(patch.noise));
    if (patch.sort !== undefined) setSort(patch.sort);
    if (patch.dir !== undefined) setDir(patch.dir);
  }, []);
  const onWindowChange = useCallback((next) => setWin({ from: Number(next?.from || 0), to: Number(next?.to || 0) }), []);
  const onPresetRange = useCallback((h) => { setRangeHours(h); setWin({ from: 0, to: 0 }); }, []);
  const onResetBrush = useCallback(() => { setWin({ from: 0, to: 0 }); setRangeHours(48); }, []);

  if (error && !index) return <Alert severity="error">Unable to load incident evidence: {error}</Alert>;
  if (!index) return <Typography color="text.secondary">Loading incident evidence…</Typography>;
  const stats = index.stats || {};
  const indexUnavailable = index.ok === false || index.available === false;
  const timelineUnavailable = !timeline || timeline.available === false;

  return (
    <Box>
      <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1} sx={{ mb: 2 }}>
        <Box>
          <Typography component="h1" variant="h5" sx={{ fontWeight: 800 }}>Incident evidence explorer</Typography>
          <Typography variant="body2" color="text.secondary">
            Log/DB error signatures deduplicated and matched by DuckDB; linked to hardware, settings, services, stalls and timelines.
          </Typography>
        </Box>
        <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
          {indexUnavailable ? (
            <Chip size="small" color="warning" variant="outlined" label="index unavailable" />
          ) : (
            <>
              <Chip size="small" color="primary" variant="outlined" label={`${fmtInt(stats.actionable_clusters || clusters.length)} actionable clusters`} />
              <Chip size="small" variant="outlined" label={`${fmtInt(stats.total_occurrences || 0)} occurrences`} />
              <Chip size="small" variant="outlined" label={`${fmtInt(stats.solutions || 0)} solutions`} />
              <Chip size="small" variant="outlined" label={`${index.engine?.name || "DuckDB"} ${index.engine?.version || ""}`} />
            </>
          )}
        </Stack>
      </Stack>
      {error && <Alert severity="warning" sx={{ mb: 2 }}>Refresh issue: {error}</Alert>}
      {indexUnavailable && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          Incident evidence index is unavailable: <code>data/observability/error-index.json</code> is missing or unreadable.
          Rebuild it with <code>python3 scripts/maintenance/collect-error-evidence.py --build</code> and
          {" "}<code>node scripts/maintenance/duckdb-error-index.mjs --build</code>.
        </Alert>
      )}
      {index.engine?.native_note && !indexUnavailable && (
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mb: 1.25 }}>
          Offline index built with {index.engine.name} {index.engine.version}; {index.engine.native_note}.
        </Typography>
      )}

      <RemediationPanel />

      {!indexUnavailable && (
        <>
      <Card variant="outlined" sx={{ mb: 2 }}>
        <CardContent>
          <Stack direction={{ xs: "column", sm: "row" }} justifyContent="space-between" spacing={1} sx={{ mb: 0.75 }}>
            <Typography component="h2" variant="h6">Hardware, settings & service evidence graph</Typography>
            <Typography variant="caption" color="text.secondary">
              solid = explicit config/topology · dashed = inferred · drag to pan, scroll to zoom · click node to filter clusters
            </Typography>
          </Stack>
          <Stack direction="row" spacing={0.5} useFlexGap sx={{ mb: 0.75, flexWrap: "wrap" }} aria-label="Graph layers">
            {LAYERS.map((layer) => {
              const hidden = hiddenLayers.includes(layer);
              return (
                <Chip
                  key={layer}
                  size="small"
                  clickable
                  color={hidden ? "default" : "primary"}
                  variant={hidden ? "outlined" : "filled"}
                  aria-pressed={!hidden}
                  label={`${layer}${hidden ? " hidden" : ""}`}
                  onClick={() => setHiddenLayers((prev) => (prev.includes(layer) ? prev.filter((l) => l !== layer) : [...prev, layer]))}
                  sx={{ minHeight: 44 }}
                />
              );
            })}
          </Stack>
          <EvidenceGraph graph={index.graph} selectedNode={selectedNode} onSelectNode={handleNode}
            highlightIds={highlightIds} queryTerms={terms} hiddenLayers={hiddenLayers} />
          {selectedNodeObj && (
            <Alert severity="info" sx={{ mt: 1 }} onClose={() => setSelectedNode("")}>
              <strong>Selected entity {selectedNodeObj.label}:</strong> {selectedNodeObj.detail}
              {" "}· {fmtInt(selectedNodeObj.occurrences || 0)} occurrences / {fmtInt(selectedNodeObj.clusters || 0)} clusters
            </Alert>
          )}
        </CardContent>
      </Card>

      <Card variant="outlined" sx={{ mb: 2 }}>
        <CardContent>
          <Stack spacing={1} sx={{ mb: 0.75 }}>
            <Typography component="h2" variant="h6">Stall / blocker / config-change timeline</Typography>
            <TimeRangeControl
              from={win.from}
              to={win.to}
              presetHours={rangeHours}
              onPreset={onPresetRange}
              onChange={onWindowChange}
              onReset={onResetBrush}
            />
          </Stack>
          {timelineUnavailable ? (
            <Alert severity="warning">
              Timeline data is unavailable: <code>data/observability/incident-timeline.json</code> is missing or unreadable.
              Rebuild it with <code>python3 scripts/maintenance/collect-error-evidence.py --build</code>.
            </Alert>
          ) : (
            <TimelineChart timeline={timeline} rangeHours={rangeHours} win={win} onWindowChange={onWindowChange}
              selectedIncident={selectedIncident}
              onSelectIncident={handleIncident} selectedChange={selectedChangeObj?.t}
              onSelectChange={(c) => setSelectedChange((prev) => (prev?.t === c.t ? null : c))} />
          )}
          {!timelineUnavailable && <TimelineDataTable timeline={timeline} win={win} />}
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 1, flexWrap: "wrap" }}>
            {incidents.map((inc) => (
              <Button key={inc.id} size="small" variant={selectedIncident === inc.id ? "contained" : "outlined"}
                color={selectedIncident === inc.id ? "error" : "primary"}
                onClick={() => handleIncident(inc.id)}>
                {inc.title}
              </Button>
            ))}
          </Stack>
          {selectedIncidentObj && (
            <Alert severity="warning" sx={{ mt: 1 }} onClose={() => setSelectedIncident("")}>
              <strong>{selectedIncidentObj.title}</strong> · {dateStr(selectedIncidentObj.start)} → {dateStr(selectedIncidentObj.end)}<br />
              {selectedIncidentObj.summary} · entities: {(selectedIncidentObj.entities || []).join(", ")}
            </Alert>
          )}
          {selectedChangeObj && (
            <Alert severity="info" sx={{ mt: 1 }} onClose={() => setSelectedChange(null)}>
              <strong>{dateStr(selectedChangeObj.t)}</strong> · {selectedChangeObj.title}
            </Alert>
          )}
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 0.75, flexWrap: "wrap" }}>
            {changes.slice(-6).map((c) => (
              <Chip key={`${c.t}-${c.title}`} size="small" variant="outlined" label={`${dateStr(c.t)} · ${shortText(c.title, 34)}`}
                onClick={() => setSelectedChange(c)} />
            ))}
          </Stack>
        </CardContent>
      </Card>

      <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", lg: "minmax(0, 1.05fr) minmax(0, 0.95fr)" }, gap: 2 }}>
        <IncidentClusterTable
          rows={filtered}
          total={clusters.length}
          facets={facets}
          state={{ q: query, sev, noise: showNoise, sort, dir }}
          onPatch={patchClusterState}
          selectedId={selectedCluster?.signature_hash || ""}
          onSelect={onSelectCluster}
          selectedNode={selectedNode}
          onClearNode={() => setSelectedNode("")}
        />

        <Card variant="outlined">
          <CardContent>
            <Typography component="h2" variant="h6" sx={{ mb: 1 }}>Selected signature & solutions</Typography>
            {!selectedCluster && <Typography variant="body2" color="text.secondary">Select a cluster to inspect evidence and suggested fixes.</Typography>}
            {selectedCluster && (
              <>
                <Typography variant="body2" sx={{ fontFamily: "monospace", wordBreak: "break-word" }}>
                  {selectedCluster.signature}
                </Typography>
                <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.4 }}>
                  {fmtInt(selectedCluster.count)} occurrences · severity {selectedCluster.severity} · entities {(selectedCluster.entities || []).join(", ") || "none"}
                  {" "}· sources {(selectedCluster.sources || []).join(", ") || "none"}
                </Typography>
                <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.4 }}>
                  first {selectedCluster.first_seen} · last {selectedCluster.last_seen}
                </Typography>
                {(selectedCluster.entities || []).length > 0 && (
                  <>
                    <Typography variant="body2" component="div" sx={{ mt: 1, fontWeight: 600 }}>Linked entities</Typography>
                    <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap", mt: 0.5 }}>
                      {(selectedCluster.entities || []).map((entity) => (
                        <Chip
                          key={entity}
                          size="small"
                          clickable
                          color={selectedNode === entity ? "primary" : "default"}
                          variant={selectedNode === entity ? "filled" : "outlined"}
                          label={entity}
                          onClick={() => handleNode(entity)}
                          sx={{ minHeight: 44 }}
                        />
                      ))}
                    </Stack>
                  </>
                )}
                <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 1, flexWrap: "wrap" }}>
                  <Button
                    size="small"
                    variant="outlined"
                    onClick={() => {
                      const [from, to] = clusterTimeRange(selectedCluster);
                      setWin({ from, to });
                    }}
                  >
                    Filter timeline to this cluster
                  </Button>
                  <Button size="small" variant="outlined" onClick={() => copyText(window.location.href)}>
                    Copy deep link
                  </Button>
                </Stack>
                <Typography variant="body2" component="div" sx={{ mt: 1, fontWeight: 600 }}>Similar errors</Typography>
                {(selectedCluster.similar || []).length === 0 ? (
                  <Typography variant="caption" color="text.secondary">No similar signature above threshold.</Typography>
                ) : (
                  <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap", mt: 0.5 }}>
                    {selectedCluster.similar.slice(0, 5).map((s) => {
                      const other = clusters.find((c) => c.signature_hash === s.id);
                      return (
                        <Chip key={s.id} size="small" variant="outlined"
                          label={`${shortText(other?.signature || s.id, 38)} · ${s.score}`}
                          onClick={() => other && onSelectCluster(other.signature_hash)} />
                      );
                    })}
                  </Stack>
                )}
                <Typography variant="body2" component="div" sx={{ mt: 1.5, fontWeight: 600 }}>Suggested solutions (verify before applying)</Typography>
                {(selectedCluster.solutions || []).length === 0 && (
                  <Typography variant="caption" color="text.secondary">No matched solution above threshold; use the graph/search to inspect the entity.</Typography>
                )}
                {(selectedCluster.solutions || []).map((s) => (
                  <Box key={s.id} sx={{ mt: 1, p: 1.25, borderRadius: 1, border: "1px solid", borderColor: "divider" }}>
                    <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap", alignItems: "center", mb: 0.4 }}>
                      <Chip size="small" color={s.verified ? "success" : "warning"} variant="outlined"
                        label={s.verified ? "verified runbook" : "proposed"} />
                      <Typography variant="body2" sx={{ fontWeight: 700 }}>{s.title}</Typography>
                      <Chip size="small" variant="outlined" label={`score ${s.score}`} />
                    </Stack>
                    <Typography variant="caption" color="text.secondary" component="div">{s.root_cause}</Typography>
                    {(s.steps || []).length > 0 && (
                      <>
                        <Box component="pre" sx={{ m: 0, mt: 0.75, p: 1, borderRadius: 1, bgcolor: "action.hover", fontFamily: "monospace", fontSize: 11, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                          {(s.steps || []).join("\n")}
                        </Box>
                        <Stack direction="row" spacing={0.75} sx={{ mt: 0.75, alignItems: "center", flexWrap: "wrap" }}>
                          <Button size="small" variant="outlined" onClick={() => copyText((s.steps || []).join("\n"))}>Copy steps</Button>
                          <Typography variant="caption" color="text.secondary">source: {s.source}</Typography>
                        </Stack>
                      </>
                    )}
                  </Box>
                ))}
              </>
            )}
          </CardContent>
        </Card>
      </Box>
        </>
      )}
      <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 2 }}>
        Provenance: read-only <code>data/observability/error-index.json</code> (DuckDB-WASM ETL) and <code>data/observability/incident-timeline.json</code> (syswatch.db samples/events + config markers). No commands are executed from this view.
      </Typography>
    </Box>
  );
}
