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
  TextField,
  Typography,
} from "@mui/material";
import { useTheme } from "@mui/material/styles";
import { useD3 } from "../d3Loader.js";
import { copyText, dateStr, fmtInt } from "../lib.js";
import RemediationPanel from "./RemediationPanel.jsx";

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

function EvidenceGraph({ graph, selectedNode, onSelectNode }) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const { d3 } = useD3();
  const theme = useTheme();
  useEffect(() => {
    const wrap = wrapRef.current;
    const svgEl = svgRef.current;
    if (!d3 || !wrap || !svgEl || !graph) return;
    const nodes = graph.nodes || [];
    const edges = graph.edges || [];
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
    const pos = new Map();
    layers.forEach((layer, li) => {
      const x = li * colW + 11;
      svg.append("rect").attr("x", li * colW).attr("y", 0).attr("width", colW - 2).attr("height", height)
        .attr("fill", LAYER_COLORS[layer] || theme.palette.text.secondary).attr("fill-opacity", 0.035);
      svg.append("text").attr("x", x + 2).attr("y", 20).attr("font-size", 11).attr("font-weight", 700)
        .attr("fill", LAYER_COLORS[layer] || theme.palette.text.primary)
        .text(`${layer.toUpperCase()} (${byLayer[layer].length})`);
      byLayer[layer].forEach((n, ri) => pos.set(n.id, { x, y: top + ri * rowH, w: nodeW, h: nodeH, n }));
    });
    for (const e of edges) {
      const a = pos.get(e.from);
      const b = pos.get(e.to);
      if (!a || !b) continue;
      const x1 = a.x + a.w / 2;
      const y1 = a.y + a.h / 2;
      const x2 = b.x + b.w / 2;
      const y2 = b.y + b.h / 2;
      const mx = (x1 + x2) / 2;
      const related = selectedNode && (e.from === selectedNode || e.to === selectedNode);
      svg.append("path")
        .attr("d", `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`)
        .attr("fill", "none")
        .attr("stroke", e.inferred ? theme.palette.warning.main : theme.palette.text.secondary)
        .attr("stroke-width", related ? 2.2 : 1)
        .attr("stroke-dasharray", e.inferred ? "4 4" : "0")
        .attr("stroke-opacity", selectedNode ? (related ? 0.95 : 0.16) : 0.38);
    }
    for (const p of pos.values()) {
      const n = p.n;
      const selected = n.id === selectedNode;
      const g = svg.append("g")
        .attr("class", "evidence-node")
        .attr("data-id", n.id)
        .attr("tabindex", 0)
        .attr("role", "button")
        .attr("aria-label", `${n.label} (${n.layer}): ${n.detail}`)
        .style("cursor", "pointer");
      g.append("title").text(`${n.label}\n${n.detail}`);
      g.append("rect")
        .attr("x", p.x).attr("y", p.y).attr("width", p.w).attr("height", p.h).attr("rx", 6)
        .attr("fill", theme.palette.background.paper)
        .attr("stroke", selected ? theme.palette.primary.main : (LAYER_COLORS[n.layer] || theme.palette.divider))
        .attr("stroke-width", selected ? 2.5 : 1);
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
  }, [d3, graph, selectedNode, onSelectNode, theme]);
  return (
    <Box ref={wrapRef} sx={{ overflowX: "auto", width: "100%" }}>
      <svg ref={svgRef} className="evidence-graph" style={{ display: "block", minHeight: 220 }} />
    </Box>
  );
}

function TimelineChart({ timeline, rangeHours, selectedIncident, onSelectIncident, selectedChange, onSelectChange }) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const { d3 } = useD3();
  const theme = useTheme();
  useEffect(() => {
    const wrap = wrapRef.current;
    const svgEl = svgRef.current;
    if (!d3 || !wrap || !svgEl || !timeline || !Array.isArray(timeline.samples)) return;
    const all = timeline.samples;
    if (!all.length) return;
    const maxT = d3.max(all, (d) => Number(d.t)) || Date.now();
    const minT = d3.min(all, (d) => Number(d.t)) || maxT;
    const endT = maxT;
    const startT = rangeHours > 0 ? Math.max(minT, endT - rangeHours * 3600 * 1000) : minT;
    const samples = all.filter((d) => d.t >= startT && d.t <= endT);
    const incidents = (timeline.incidents || []).filter((i) => i.end >= startT && i.start <= endT);
    const changes = (timeline.config_changes || []).filter((c) => c.t >= startT && c.t <= endT);
    const width = Math.max(760, wrap.clientWidth || 760);
    const left = 86;
    const right = 18;
    const top = 18;
    const laneH = 46;
    const plotW = Math.max(120, width - left - right);
    const plotH = LANES.length * laneH;
    const height = top + plotH + 30;
    const svg = d3.select(svgEl);
    svg.selectAll("*").remove();
    svg.attr("viewBox", `0 0 ${width} ${height}`).attr("width", width).attr("height", height)
      .attr("role", "img").attr("aria-label", "Incident swimlane timeline of IO, D-state, load, memory, swap, events and config changes");
    const x = d3.scaleUtc().domain([new Date(startT), new Date(Math.max(endT, startT + 1000))]).range([left, left + plotW]);
    // Incident spans behind lanes.
    incidents.forEach((inc) => {
      const x0 = x(new Date(Math.max(inc.start, startT)));
      const x1 = x(new Date(Math.min(inc.end, endT)));
      if (x1 <= x0) return;
      const g = svg.append("g").attr("class", "timeline-incident").attr("tabindex", 0).attr("role", "button")
        .attr("aria-label", `Incident: ${inc.title}. ${inc.summary}`).style("cursor", "pointer");
      g.append("title").text(`${inc.title}\n${inc.summary}`);
      g.append("rect").attr("x", x0).attr("y", top).attr("width", Math.max(2, x1 - x0)).attr("height", plotH)
        .attr("fill", selectedIncident === inc.id ? "#ff7b72" : "#ffa657")
        .attr("fill-opacity", selectedIncident === inc.id ? 0.22 : 0.10)
        .attr("stroke", selectedIncident === inc.id ? "#ff7b72" : "none").attr("stroke-width", 1);
      g.on("click", () => onSelectIncident(inc.id))
        .on("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelectIncident(inc.id); } });
    });
    LANES.forEach((lane, li) => {
      const yTop = top + li * laneH;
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
      g.append("line").attr("x1", cx).attr("x2", cx).attr("y1", top).attr("y2", top + plotH)
        .attr("stroke", "#ffa657").attr("stroke-width", selectedChange === c.t ? 2.2 : 1).attr("stroke-dasharray", "3 3");
      g.append("circle").attr("cx", cx).attr("cy", top + 5).attr("r", selectedChange === c.t ? 4.5 : 3)
        .attr("fill", "#ffa657");
      g.on("click", () => onSelectChange(c))
        .on("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelectChange(c); } });
    }
    const axis = d3.axisBottom(x).ticks(width < 560 ? 4 : 7)
      .tickFormat(d3.timeFormat(rangeHours > 0 && rangeHours <= 48 ? "%H:%M" : "%b %d")).tickSizeOuter(0);
    svg.append("g").attr("transform", `translate(0,${top + plotH + 2})`).call(axis)
      .attr("color", theme.palette.text.secondary);
  }, [d3, timeline, rangeHours, selectedIncident, onSelectIncident, selectedChange, onSelectChange, theme]);
  return (
    <Box ref={wrapRef} sx={{ overflowX: "auto", width: "100%" }}>
      <svg ref={svgRef} className="incident-timeline-chart" style={{ display: "block", minHeight: 220 }} />
    </Box>
  );
}

export default function IncidentExplorer() {
  const [index, setIndex] = useState(null);
  const [timeline, setTimeline] = useState(null);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [showNoise, setShowNoise] = useState(false);
  const [rangeHours, setRangeHours] = useState(48);
  const [selectedNode, setSelectedNode] = useState("");
  const [selectedIncident, setSelectedIncident] = useState("");
  const [selectedChange, setSelectedChange] = useState(null);
  const [selectedClusterId, setSelectedClusterId] = useState("");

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
  const filtered = useMemo(() => clusters.filter((c) => {
    if (c.noise && !showNoise) return false;
    if (selectedNode && !(c.entities || []).includes(selectedNode)) return false;
    if (!terms.length) return true;
    const hay = [c.signature, ...(c.entities || []), ...(c.solutions || []).map((s) => `${s.title} ${s.root_cause} ${s.id}`)].join(" ").toLowerCase();
    return terms.every((t) => hay.includes(t));
  }), [clusters, showNoise, selectedNode, terms]);
  const selectedCluster = clusters.find((c) => c.signature_hash === selectedClusterId) || filtered[0] || null;
  const selectedNodeObj = nodes.find((n) => n.id === selectedNode) || null;
  const selectedIncidentObj = incidents.find((i) => i.id === selectedIncident) || null;
  const selectedChangeObj = selectedChange || null;

  const onSelectCluster = useCallback((id) => setSelectedClusterId(id), []);
  const handleNode = useCallback((id) => setSelectedNode((prev) => (prev === id ? "" : id)), []);
  const handleIncident = useCallback((id) => setSelectedIncident((prev) => (prev === id ? "" : id)), []);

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
              solid = explicit config/topology · dashed = inferred · click node to filter clusters
            </Typography>
          </Stack>
          <EvidenceGraph graph={index.graph} selectedNode={selectedNode} onSelectNode={handleNode} />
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
          <Stack direction={{ xs: "column", sm: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", sm: "center" }} spacing={1} sx={{ mb: 0.5 }}>
            <Typography component="h2" variant="h6">Stall / blocker / config-change timeline</Typography>
            <Stack direction="row" spacing={0.5}>
              {[[24, "24h"], [48, "48h"], [168, "7d"], [0, "All"]].map(([h, label]) => (
                <Button key={label} size="small" variant={rangeHours === h ? "contained" : "outlined"}
                  onClick={() => setRangeHours(h)}>{label}</Button>
              ))}
            </Stack>
          </Stack>
          {timelineUnavailable ? (
            <Alert severity="warning">
              Timeline data is unavailable: <code>data/observability/incident-timeline.json</code> is missing or unreadable.
              Rebuild it with <code>python3 scripts/maintenance/collect-error-evidence.py --build</code>.
            </Alert>
          ) : (
            <TimelineChart timeline={timeline} rangeHours={rangeHours} selectedIncident={selectedIncident}
              onSelectIncident={handleIncident} selectedChange={selectedChangeObj?.t}
              onSelectChange={(c) => setSelectedChange((prev) => (prev?.t === c.t ? null : c))} />
          )}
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
        <Card variant="outlined">
          <CardContent>
            <Stack direction={{ xs: "column", md: "row" }} spacing={1} alignItems={{ xs: "stretch", md: "center" }} sx={{ mb: 1 }}>
              <TextField size="small" type="search" fullWidth label="Search error signature, entity, or fix"
                placeholder="e.g. docker, btrfs, sdb, wifi, remount" value={query}
                onChange={(e) => setQuery(e.target.value)} />
              <FormControlLabel control={<Checkbox size="small" checked={showNoise} onChange={(e) => setShowNoise(e.target.checked)} />}
                label={<Typography variant="caption">Show benign/noise</Typography>} />
            </Stack>
            <Stack direction="row" spacing={0.75} useFlexGap sx={{ mb: 1, flexWrap: "wrap" }}>
              <Chip size="small" variant="outlined" label={`${fmtInt(filtered.length)} of ${fmtInt(clusters.length)} clusters`} />
              {selectedNode && <Chip size="small" color="info" label={`entity: ${selectedNode}`} onDelete={() => setSelectedNode("")} />}
            </Stack>
            <Box sx={{ maxHeight: 470, overflow: "auto", pr: 0.5 }}>
              {filtered.length === 0 && <Typography variant="body2" color="text.secondary">No matching clusters.</Typography>}
              {filtered.slice(0, 80).map((c) => (
                <ButtonBase key={c.signature_hash} onClick={() => onSelectCluster(c.signature_hash)}
                  sx={{
                    display: "block", width: "100%", textAlign: "left", p: 1, mb: 0.75, borderRadius: 1,
                    border: "1px solid", borderColor: selectedCluster?.signature_hash === c.signature_hash ? "primary.main" : "divider",
                    bgcolor: selectedCluster?.signature_hash === c.signature_hash ? "action.selected" : "transparent",
                  }}>
                  <Stack direction="row" spacing={0.75} alignItems="center" sx={{ flexWrap: "wrap", mb: 0.3 }}>
                    <Chip size="small" color={c.severity === "error" ? "error" : "warning"} variant="outlined"
                      label={`${fmtInt(c.count)}×`} sx={{ height: 18, fontSize: 9 }} />
                    <Typography variant="caption" color="text.secondary">
                      {dateStr(Date.parse(c.first_seen))} → {dateStr(Date.parse(c.last_seen))}
                    </Typography>
                    {c.noise && <Chip size="small" label="noise" sx={{ height: 18, fontSize: 9 }} />}
                  </Stack>
                  <Typography variant="body2" sx={{ fontFamily: "monospace", wordBreak: "break-word" }}>
                    {shortText(c.signature, 150)}
                  </Typography>
                  <Typography variant="caption" color="text.secondary" component="div">
                    {c.entities?.length ? `entities: ${c.entities.join(", ")}` : "entities: none"}
                    {c.solutions?.length ? ` · top fix: ${shortText(c.solutions[0].title, 42)}` : ""}
                  </Typography>
                </ButtonBase>
              ))}
            </Box>
          </CardContent>
        </Card>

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
