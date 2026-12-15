import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Box,
  Button,
  Chip,
  Divider,
  Drawer,
  FormControl,
  IconButton,
  InputLabel,
  Link,
  MenuItem,
  Paper,
  Select,
  Skeleton,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Tooltip,
  Typography,
  useMediaQuery,
  useTheme,
} from "@mui/material";
import CloseIcon from "@mui/icons-material/Close";
import OpenInNewIcon from "@mui/icons-material/OpenInNew";
import RefreshIcon from "@mui/icons-material/Refresh";
import { copyText, dateStr, fetchJSON, sessionHref } from "../lib.js";
import DiagnosticsMap from "./DiagnosticsMap.jsx";

const SOURCES = ["all", "guard", "ledger", "chat", "rules", "diagnostics"];
const SOURCE_LINK_SX = {
  display: "inline-flex", alignItems: "center", minHeight: 44, minWidth: 44, px: 1, py: 0.5,
  borderRadius: 1, "&:focus-visible": { outline: "2px solid", outlineColor: "primary.main", outlineOffset: 2 },
};
// The API keeps stable status keys for tooling. The UI must never show the
// internal verbs "caught"/"accepted": "Blocked by guard" says who stopped it,
// and "Archived (monitor/test)" says why it is not a backlog item.
const STATUS_LABEL = {
  open: "Unresolved",
  caught: "Blocked by guard",
  accepted: "Archived — monitor/test",
  fixed: "Resolved later",
};
// Reason labels explain the reducer decision next to each signature.
const REASON_LABEL = {
  "guard blocked": "blocked by guard",
  "later win": "resolved by a later win",
  "monitor advisory": "monitor advisory (archived)",
  "test/agent path or stale": "test/agent path or stale (archived)",
  "stale ledger FAIL": "stale gate record (archived)",
  "stale advisory": "stale advisory (archived)",
  "learned avoidance rule": "learned rule — no recent recurrence",
  "guard advisory": "guard advisory — agent output needs a command",
  "gate failure": "gate failure — run the harness gate",
  "win only": "resolved (win only)",
};

function nodeColor(node, theme) {
  if (node.kind === "diag") {
    if (node.status === "FAIL") return theme.palette.error.main;
    if (node.status === "WARN") return theme.palette.warning.main;
    if (node.status === "PASS") return theme.palette.success.main;
    if (node.status === "SKIP") return theme.palette.text.disabled;
    return theme.palette.info.main;
  }
  if (node.kind === "win") return theme.palette.success.main;
  if (node.status === "open") return theme.palette.error.main;
  if (node.status === "caught") return theme.palette.warning.main;
  if (node.status === "accepted") return theme.palette.text.disabled;
  return theme.palette.success.main;
}

function nodeRadius(node) {
  if (node.kind === "diag") return node.role === "layer" ? 10 : 6;
  if (node.kind === "win") return 7;
  const base = node.severity === "high" ? 9 : node.severity === "medium" ? 7 : 5;
  return Math.min(18, base + Math.sqrt(Number(node.count) || 0) * 1.5);
}

function kindChipColor(node) {
  if (node.kind === "win") return "success";
  if (node.kind === "diag") {
    if (node.status === "FAIL") return "error";
    if (node.status === "WARN") return "warning";
    if (node.status === "PASS") return "success";
    return "default";
  }
  return "error";
}

function short(text, n = 42) {
  const s = String(text || "");
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

function HoverCard({ hover, theme }) {
  const n = hover.node;
  const color = nodeColor(n, theme);
  return (
    <Paper elevation={8} className="lineage-hover-card" sx={{ position: "absolute", left: hover.x, top: hover.y, width: 300,
      maxWidth: "calc(100% - 16px)", p: 1.5, zIndex: 20, pointerEvents: "none",
      borderLeft: 4, borderColor: color, bgcolor: "background.paper" }}>
      <Stack direction="row" spacing={1} alignItems="center">
        <Chip size="small" label={n.status || n.kind}
          sx={{ bgcolor: color, color: "#04101D", fontWeight: 700 }} />
        <Typography variant="caption" color="text.secondary">
          {n.kind}{n.layer ? ` · ${n.layer}` : ""}
        </Typography>
      </Stack>
      <Typography variant="subtitle2" sx={{ mt: 0.5 }}>
        {short(n.sig || n.check || n.kind, 48)}
      </Typography>
      <Typography variant="caption" component="p" sx={{ mt: 0.25 }}>
        {short(n.summary || n.value, 120)}
      </Typography>
      {n.why ? <Typography variant="caption" component="p" color="text.secondary" sx={{ mt: 0.25 }}>
        why: {short(n.why, 120)}
      </Typography> : null}
      {n.evidence ? <Typography variant="caption" component="p" color="text.secondary">
        source: {short(n.evidence, 80)}
      </Typography> : null}
      {n.latency ? <Typography variant="caption" component="p" color="text.secondary">{n.latency} ms</Typography> : null}
      {n.session ? <Typography variant="caption" component="p" color="text.secondary">session: {n.session}</Typography> : null}
    </Paper>
  );
}

export default function Lineage({ lineageRev }) {
  const theme = useTheme();
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [selected, setSelected] = useState(null);
  const [kind, setKind] = useState("all");
  const [status, setStatus] = useState("all");
  const [source, setSource] = useState("all");
  const [query, setQuery] = useState("");
  const isMobile = useMediaQuery(theme.breakpoints.down("md"));
  const [view, setView] = useState("graph");
  const [limit, setLimit] = useState(200);
  const [updated, setUpdated] = useState(0);
  const mobileDefaulted = useRef(false);
  const svgRef = useRef(null);
  const wrapRef = useRef(null);
  const positions = useRef(new Map());
  const zoomRef = useRef(null);
  const [hover, setHover] = useState(null);

  const showHover = useCallback((node, ev) => {
    const el = wrapRef.current;
    if (!el || !ev) return;
    const r = el.getBoundingClientRect();
    const x = Math.max(8, Math.min(ev.clientX - r.left + 14, Math.max(8, r.width - 310)));
    const y = Math.max(8, Math.min(ev.clientY - r.top + 14, Math.max(8, r.height - 200)));
    setHover({ node, x, y });
  }, []);
  const hideHover = useCallback(() => setHover(null), []);
  const resetZoom = useCallback(() => {
    const d3 = window.d3;
    if (!d3 || !svgRef.current || !zoomRef.current) return;
    d3.select(svgRef.current).transition().duration(250).call(zoomRef.current.transform, d3.zoomIdentity);
  }, []);

  const load = useCallback(async () => {
    try {
      const next = await fetchJSON("/api/lineage");
      setData(next);
      setError(null);
      setUpdated(Date.now());
    } catch (e) {
      setError(e.message || String(e));
    }
  }, []);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (isMobile && !mobileDefaulted.current) {
      mobileDefaulted.current = true;
      setView("table");
    }
  }, [isMobile]);
  useEffect(() => { if (lineageRev) load(); }, [lineageRev, load]);
  useEffect(() => { setHover(null); }, [kind, view, source, status, query]);
  useEffect(() => {
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [load]);

  const allNodes = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.nodes || []).filter((n) => {
      if (kind !== "all" && n.kind !== kind) return false;
      if (status !== "all" && n.status !== status) return false;
      if (source !== "all" && n.source !== source) return false;
      if (!q) return true;
      return [n.summary, n.sig, n.file, n.path, n.command].some((v) => String(v || "").toLowerCase().includes(q));
    });
  }, [data, kind, status, source, query]);
  const nodes = useMemo(() => allNodes.slice(0, limit), [allNodes, limit]);

  const edges = useMemo(() => {
    const ids = new Set(nodes.map((n) => n.id));
    return (data?.edges || []).filter((e) => ids.has(e.source) && ids.has(e.target));
  }, [data, nodes]);

  const idsKey = useMemo(() => nodes.map((n) => n.id).sort().join("|") + "#" + edges.length, [nodes, edges]);

  useEffect(() => {
    const d3 = window.d3;
    const svgEl = svgRef.current;
    const wrap = wrapRef.current;
    if (!d3 || !svgEl || !wrap) return;
    const width = Math.max(320, wrap.clientWidth || 900);
    const height = Math.max(460, Math.min(760, Math.round(window.innerHeight * 0.62)));
    const cached = positions.current;
    const haveAll = nodes.every((n) => cached.has(n.id));
    const simNodes = nodes.map((n) => {
      const p = cached.get(n.id) || {};
      return { ...n, x: p.x, y: p.y, fx: p.x, fy: p.y };
    });
    const simEdges = edges.map((e) => ({ ...e }));
    const labelIds = new Set(nodes.slice(0, isMobile ? 24 : 60).map((n) => n.id));
    const svg = d3.select(svgEl);
    svg.selectAll("*").remove();
    svg.attr("viewBox", `0 0 ${width} ${height}`).attr("width", "100%").attr("height", height);
    const g = svg.append("g");
    svg.on(".zoom", null);
    const zoom = d3.zoom().scaleExtent([0.6, 1.8]).on("zoom", (ev) => g.attr("transform", ev.transform));
    svg.call(zoom);
    svg.on("dblclick.zoom", null);
    zoomRef.current = zoom;

    const link = g.append("g").attr("stroke", theme.palette.text.disabled)
      .attr("stroke-opacity", 0.55).selectAll("line").data(simEdges).join("line")
      .attr("stroke-width", (e) => (e.relation === "fixes" ? 2 : 1))
      .attr("stroke", (e) => (e.relation === "fixes" ? theme.palette.success.main : theme.palette.text.disabled));

    const node = g.append("g").selectAll("g").data(simNodes).join("g")
      .attr("class", "lineage-node").attr("data-id", (d) => d.id)
      .attr("tabindex", 0).attr("role", "button")
      .attr("aria-label", (d) => `${d.kind} ${d.status}: ${d.summary}`)
      .style("cursor", "pointer")
      .on("click", (_ev, d) => setSelected(d))
      .on("keydown", (ev, d) => {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); setSelected(d); }
      })
      .on("pointerenter", (ev, d) => { sim.stop(); highlight(d.id); showHover(d, ev); })
      .on("pointermove", (ev, d) => showHover(d, ev))
      .on("pointerleave", () => { highlight(null); hideHover(); })
      .on("pointerdown", () => sim.stop());

    node.each(function (d) {
      const el = d3.select(this);
      const r = nodeRadius(d);
      el.append("rect").attr("class", "hit")
        .attr("x", -r - 6).attr("y", -r - 12)
        .attr("width", 2 * r + 150).attr("height", 2 * r + 24)
        .attr("rx", 4).attr("fill", "transparent").attr("pointer-events", "all");
      const shape = el.append(d.kind === "win" ? "circle" : "rect").attr("class", "node-shape");
      if (d.kind === "win") {
        shape.attr("r", r);
      } else {
        shape.attr("x", -r).attr("y", -r).attr("width", 2 * r).attr("height", 2 * r)
          .attr("rx", 2).attr("transform", "rotate(45)");
      }
      shape.attr("fill", nodeColor(d, theme))
        .attr("stroke", d.source === "ledger" ? theme.palette.text.primary : theme.palette.background.paper)
        .attr("stroke-width", 1.5)
        .attr("stroke-dasharray", d.source === "ledger" ? "3 2" : null);
    });
    node.append("title").text((d) => `${d.kind} ${d.status}: ${d.summary || d.sig}`);

    node.append("text")
      .text((d) => (labelIds.has(d.id) ? short(d.sig, 26) : ""))
      .attr("x", (d) => nodeRadius(d) + 4)
      .attr("y", 3)
      .attr("font-size", 10)
      .attr("fill", theme.palette.text.secondary)
      .style("pointer-events", "none");

    // A click must not restart the layout. Only actual drag movement reheats
    // the simulation, and a dragged node stays where the user dropped it.
    node.call(d3.drag()
      .on("start", (_ev, d) => { d.fx = d.x; d.fy = d.y; sim.stop(); })
      .on("drag", (ev, d) => { d.fx = ev.x; d.fy = ev.y; sim.alpha(0.12).restart(); })
      .on("end", (_ev, d) => {
        d.fx = d.x; d.fy = d.y;
        positions.current.set(d.id, { x: d.x, y: d.y });
        sim.stop();
      }));

    const sim = d3.forceSimulation(simNodes)
      .alpha(haveAll ? 0.05 : 0.8)
      .alphaDecay(0.06)
      .force("link", d3.forceLink(simEdges).id((d) => d.id).distance(86).strength(0.5))
      .force("charge", d3.forceManyBody().strength(-210))
      .force("center", d3.forceCenter(width / 2, height / 2))
      .force("collide", d3.forceCollide().radius((d) => nodeRadius(d) + 14))
      .on("tick", () => {
        for (const d of simNodes) positions.current.set(d.id, { x: d.x, y: d.y });
        link.attr("x1", (d) => d.source.x).attr("y1", (d) => d.source.y)
          .attr("x2", (d) => d.target.x).attr("y2", (d) => d.target.y);
        node.attr("transform", (d) => `translate(${d.x},${d.y})`);
      });
    sim.on("end", () => sim.stop());

    function highlight(id) {
      node.select(".node-shape").attr("stroke-width", (d) => (d.id === id ? 4 : 1.5));
      node.attr("opacity", (d) => (!id || d.id === id ? 1 : 0.3));
      link.attr("stroke-opacity", (e) => {
        if (!id) return 0.55;
        const s = e.source && e.source.id ? e.source.id : e.source;
        const t = e.target && e.target.id ? e.target.id : e.target;
        return s === id || t === id ? 0.95 : 0.12;
      });
    }
    return () => { sim.stop(); };
  }, [idsKey, theme, isMobile]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const d3 = window.d3;
    if (!d3 || !svgRef.current) return;
    d3.select(svgRef.current).selectAll("g.lineage-node .node-shape")
      .attr("stroke-width", (d) => (d.id === selected?.id ? 4 : 1.5));
  }, [selected, idsKey]);

  const related = useMemo(() => {
    if (!selected || !data) return [];
    const byId = new Map(data.nodes.map((n) => [n.id, n]));
    const ids = new Set();
    for (const e of data.edges) {
      if (e.source === selected.id) ids.add(e.target);
      if (e.target === selected.id) ids.add(e.source);
    }
    return [...ids].map((id) => byId.get(id)).filter(Boolean)
      .sort((a, b) => (a.kind === "failure" ? -1 : 1) - (b.kind === "failure" ? -1 : 1) || b.tsMs - a.tsMs)
      .slice(0, 20);
  }, [selected, data]);

  const counts = data?.counts || { failure: 0, win: 0, open: 0, fixed: 0 };
  const triage = data?.triage || { open: [], groups: [] };
  const outstanding = Number(counts.outstanding ?? counts.open ?? 0);
  // Clicking a triage row selects the first matching graph node so the drawer
  // shows the evidence. If the node fell outside the 500-node graph cap, filter
  // the graph to the signature instead of leaving a dead click.
  const selectGroup = (g) => {
    const n = (data?.nodes || []).find((x) => x.source === g.source && x.sig === g.sig);
    if (n) setSelected(n);
    else { setKind("all"); setStatus("all"); setQuery(g.sig); }
  };
  const tableRows = nodes.slice(0, 200);
  const d3Missing = typeof window !== "undefined" && !window.d3;

  return (
    <Box>
      <Stack direction={{ xs: "column", md: "row" }} spacing={2} alignItems={{ md: "center" }} sx={{ mb: 2, width: "100%" }}>
        <Box sx={{ flexGrow: 1 }}>
          <Typography variant="h4" component="h1" sx={{ fontWeight: 700 }}>Failure / win lineage</Typography>
          <Typography variant="body2" color="text.secondary">
            Derived from the chat DB, guard log, ledger, and learned rules. Open failures and exemplary wins are the same graph.
            {updated ? ` Updated ${dateStr(updated)}.` : ""}
          </Typography>
        </Box>
        <Stack direction="row" spacing={1} useFlexGap
          sx={{ width: { xs: "100%", md: "auto" }, minWidth: 0, maxWidth: "100%", flexWrap: "wrap" }}>
          <Chip size="small" color={lineageRev ? "success" : "default"} label="live" />
          <Chip color="error" label={`${outstanding} unresolved signatures`} />
          <Chip variant="outlined" label={`${counts.failure || 0} raw failure records`} />
          <Chip color="success" label={`${counts.win || 0} wins`} />
          <Chip variant="outlined" label={`${nodes.length}/${allNodes.length} nodes`} />
          <Chip variant="outlined" label={`${edges.length} links`} />
          {allNodes.length > limit && (
            <Button size="small" variant="outlined" onClick={() => setLimit(500)} sx={{ minHeight: 44 }}>
              Show all {allNodes.length}
            </Button>
          )}
          <Tooltip title="Refresh now"><IconButton onClick={load} aria-label="Refresh lineage"><RefreshIcon /></IconButton></Tooltip>
        </Stack>
      </Stack>

      <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
        <Stack direction={{ xs: "column", md: "row" }} spacing={2} alignItems={{ md: "center" }}>
          <ToggleButtonGroup size="small" exclusive value={kind}
            onChange={(_e, v) => { if (v) { setKind(v); if (v === "diag") setStatus("all"); } }}
            aria-label="Kind" sx={{ "& .MuiToggleButton-root": { minHeight: 44, minWidth: 44 } }}>
            <ToggleButton value="all">All</ToggleButton>
            <ToggleButton value="failure">Failures</ToggleButton>
            <ToggleButton value="win">Wins</ToggleButton>
            <ToggleButton value="diag">Diagnostics</ToggleButton>
          </ToggleButtonGroup>
          <ToggleButtonGroup size="small" exclusive value={status} onChange={(_e, v) => v && setStatus(v)} aria-label="Status"
            sx={{ "& .MuiToggleButton-root": { minHeight: 44, minWidth: 44 } }}>
            <ToggleButton value="all">Any status</ToggleButton>
            <ToggleButton value="open">Unresolved</ToggleButton>
            <ToggleButton value="fixed">Resolved</ToggleButton>
          </ToggleButtonGroup>
          <FormControl size="small" sx={{ minWidth: 130, "& .MuiInputBase-root": { minHeight: 44 } }}>
            <InputLabel id="lineage-source">Source</InputLabel>
            <Select labelId="lineage-source" label="Source" value={source} onChange={(e) => setSource(e.target.value)}>
              {SOURCES.map((s) => <MenuItem key={s} value={s}>{s}</MenuItem>)}
            </Select>
          </FormControl>
          <TextField size="small" label="Search" value={query} onChange={(e) => setQuery(e.target.value)}
            sx={{ minWidth: 180, "& .MuiInputBase-root": { minHeight: 44 } }} />
          <Box sx={{ flexGrow: 1 }} />
          <ToggleButtonGroup size="small" exclusive value={view} onChange={(_e, v) => v && setView(v)} aria-label="View"
            sx={{ "& .MuiToggleButton-root": { minHeight: 44, minWidth: 44 } }}>
            <ToggleButton value="graph">{kind === "diag" ? "Map" : "Graph"}</ToggleButton>
            <ToggleButton value="table">Table</ToggleButton>
          </ToggleButtonGroup>
        </Stack>
      </Paper>

      <Stack direction="row" spacing={2} useFlexGap sx={{ mb: 2, flexWrap: "wrap" }}>
        <Legend color={theme.palette.error.main} label="Unresolved" square />
        <Legend color={theme.palette.success.main} label="Resolved later" />
        <Legend color={theme.palette.warning.main} label="Blocked by guard" square />
        <Legend color={theme.palette.text.disabled} label="Archived (monitor/test)" square />
        <Legend color={theme.palette.info.main} label="Diagnostics (status color)" square />
        <Legend color={theme.palette.success.main} label="Resolution link" line />
      </Stack>

      <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
        <Stack direction="row" justifyContent="space-between" alignItems="flex-start" spacing={2}>
          <Box sx={{ minWidth: 0 }}>
            <Typography component="h2" variant="h6">Unresolved issue signatures</Typography>
            <Typography variant="caption" color="text.secondary">
              {outstanding} unresolved from {counts.failure || 0} raw failure records; {counts.openEvents || 0} occurrences in unresolved signatures; {counts.caught || 0} blocked by guard; {counts.accepted || 0} archived (monitor/test); {counts.fixedEvents || 0} resolved later.
            </Typography>
          </Box>
          <Chip size="small" color={outstanding ? "error" : "success"} label={outstanding ? `${outstanding} unresolved` : "none"} />
        </Stack>
        {triage.open.length === 0 ? (
          <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>No unresolved signatures.</Typography>
        ) : (
          <Stack spacing={0.5} sx={{ mt: 1, minWidth: 0, maxWidth: "100%" }}>
            {triage.open.slice(0, 8).map((g) => (
              <Button key={g.key} size="small" variant="text"
                sx={{ justifyContent: "flex-start", textAlign: "left", minHeight: 48, width: "100%", maxWidth: "100%", minWidth: 0, alignItems: "flex-start", py: 0.75, px: 1 }}
                onClick={() => selectGroup(g)}>
                <Chip size="small" color="error" label={`${g.events}×`} sx={{ mr: 1, flexShrink: 0 }} />
                <Box sx={{ minWidth: 0, flex: 1 }}>
                  <Typography variant="body2" sx={{ overflowWrap: "anywhere", lineHeight: 1.3 }}>{short(g.sig || "(unnamed)", 56)}</Typography>
                  <Typography variant="caption" color="text.secondary" component="div" sx={{ overflowWrap: "anywhere", lineHeight: 1.3 }}>
                    {g.source} · {g.last ? dateStr(g.last) : "no timestamp"} · {REASON_LABEL[g.reason] || g.reason}
                  </Typography>
                </Box>
              </Button>
            ))}
          </Stack>
        )}
      </Paper>

      {/* Keep the method auditable in the UI: every count has a code path and
          an official reference, and the raw DB rows remain the source of truth. */}
      <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
        <Typography component="h2" variant="h6">Method &amp; sources</Typography>
        <Typography variant="caption" color="text.secondary" component="p" sx={{ mt: 0.5 }}>
          Counts are computed before the 500-node graph cap; a 7-day staleness window marks stale advisories as archived.
          Code: scripts/lineage.mjs (triageNodes, RECENT_MS), scripts/learn-paths.py, .opencode/plugins/blacklist-guard.js.
        </Typography>
        <Stack direction="row" spacing={2} useFlexGap sx={{ flexWrap: "wrap", mt: 1 }}>
          <Link variant="caption" href="https://sqlite.org/lang_select.html" target="_blank" rel="noopener" sx={SOURCE_LINK_SX}>SQLite SELECT / rowid</Link>
          <Link variant="caption" href="https://sqlite.org/wal.html" target="_blank" rel="noopener" sx={SOURCE_LINK_SX}>SQLite WAL</Link>
          <Link variant="caption" href="https://opencode.ai/docs" target="_blank" rel="noopener" sx={SOURCE_LINK_SX}>OpenCode docs</Link>
          <Link variant="caption" href="https://d3js.org/d3-force" target="_blank" rel="noopener" sx={SOURCE_LINK_SX}>D3 force</Link>
          <Link variant="caption" href="https://mui.com/material-ui/react-stack/" target="_blank" rel="noopener" sx={SOURCE_LINK_SX}>MUI Stack</Link>
          <Link variant="caption" href="https://www.w3.org/WAI/ARIA/apg/" target="_blank" rel="noopener" sx={SOURCE_LINK_SX}>WAI-ARIA APG</Link>
          <Link variant="caption" href="https://m3.material.io/components/navigation-bar/guidelines" target="_blank" rel="noopener" sx={SOURCE_LINK_SX}>Material navigation bar</Link>
          <Link variant="caption" href="https://www.nngroup.com/articles/dashboard-design/" target="_blank" rel="noopener" sx={SOURCE_LINK_SX}>NN/g dashboards</Link>
        </Stack>
        <Typography variant="caption" color="text.secondary" component="p" sx={{ mt: 1 }}>
          Books: Designing Data-Intensive Applications (ISBN 978-1449373320); The Visual Display of Quantitative Information (ISBN 978-0961392147).
        </Typography>
      </Paper>
      {error && <Paper variant="outlined" sx={{ p: 2, mb: 1.5, color: "error.main" }}>lineage unavailable: {error}</Paper>}
      {d3Missing && <Paper variant="outlined" sx={{ p: 2, mb: 1.5, color: "warning.main" }}>d3 failed to load (/vendor/d3.min.js); use the table view.</Paper>}

      {!data && !error ? (
        <Paper variant="outlined" sx={{ p: 2 }}><Skeleton variant="rounded" height={460} /></Paper>
      ) : data && data.nodes.length === 0 ? (
        <Paper variant="outlined" sx={{ p: 3 }}>
          <Typography variant="body2" color="text.secondary">
            No failures or wins yet. The graph fills as the guard, ledger, and tests record them.
          </Typography>
        </Paper>
      ) : view === "graph" ? (
        <Paper variant="outlined" sx={{ p: 0, overflow: "hidden", position: "relative" }}>
          <Box ref={wrapRef} sx={{ position: "relative", width: "100%", minHeight: 460,
            overflow: kind === "diag" ? "auto" : "hidden" }}>
            {kind === "diag" ? (
              <DiagnosticsMap nodes={allNodes} theme={theme} selectedId={selected?.id}
                onSelect={setSelected} onHover={showHover} onLeave={hideHover} />
            ) : (
              <svg ref={svgRef} className="lineage-graph" role="img" aria-label="Failure and win relationship graph"
                style={{ display: "block", width: "100%", maxWidth: "100%", overflow: "hidden" }} />
            )}
            {hover && <HoverCard hover={hover} theme={theme} />}
            {kind !== "diag" && (
              <Button size="small" variant="outlined" onClick={resetZoom}
                sx={{ position: "absolute", top: 8, right: 8, zIndex: 6, minHeight: 36 }}>
                Reset view
              </Button>
            )}
          </Box>
        </Paper>
      ) : (
        <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 560 }}>
          <Table size="small" stickyHeader>
            <TableHead>
              <TableRow>
                <TableCell>kind</TableCell><TableCell>status</TableCell><TableCell>source</TableCell>
                <TableCell>signature</TableCell><TableCell>summary</TableCell><TableCell>when</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {tableRows.map((n) => (
                <TableRow key={n.id} hover sx={{ cursor: "pointer" }} onClick={() => setSelected(n)}>
                  <TableCell><Chip size="small" color={kindChipColor(n)} label={n.kind} /></TableCell>
                  <TableCell>
                    <Chip size="small" variant="outlined"
                      color={n.status === "open" ? "error" : n.status === "caught" ? "warning" : n.status === "accepted" ? "default" : "success"}
                      label={STATUS_LABEL[n.status] || n.status} />
                  </TableCell>
                  <TableCell>{n.source}</TableCell>
                  <TableCell sx={{ maxWidth: 220, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{n.sig}</TableCell>
                  <TableCell>{short(n.summary, 80)}</TableCell>
                  <TableCell>{n.tsMs ? dateStr(n.tsMs) : ""}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}
      <Typography variant="caption" color="text.secondary" sx={{ display: "block", mt: 1 }}>
        Showing {nodes.length} of {allNodes.length} filtered nodes ({data?.total || data?.nodes?.length || 0} total); click a node or row for evidence and related issues.
      </Typography>

      <Drawer anchor="right" open={Boolean(selected)} onClose={() => setSelected(null)}>
        <Box sx={{ width: { xs: "100vw", sm: 440 }, p: 2 }} role="dialog" aria-label="Lineage node detail">
          {selected && (
            <Stack spacing={1.5}>
              <Stack direction="row" alignItems="center" spacing={1}>
                <Chip size="small" color={kindChipColor(selected)} label={selected.kind} />
                <Chip size="small" variant="outlined" label={selected.status} />
                <Chip size="small" variant="outlined" label={selected.source} />
                <Box sx={{ flexGrow: 1 }} />
                <IconButton onClick={() => setSelected(null)} aria-label="Close"><CloseIcon /></IconButton>
              </Stack>
              <Typography variant="h6">{selected.sig || selected.kind}</Typography>
              <Typography variant="body2" color="text.secondary">{selected.summary}</Typography>
              <Divider />
              <Stack spacing={0.5} component="dl" sx={{ m: 0 }}>
                {selected.tsMs ? <Row k="when" v={dateStr(selected.tsMs)} /> : null}
                {selected.value ? <Row k="value" v={selected.value} /> : null}
                {selected.why ? <Row k="why" v={selected.why} /> : null}
                {selected.evidence ? <Row k="source" v={selected.evidence} /> : null}
                {selected.latency ? <Row k="latency" v={`${selected.latency}ms`} /> : null}
                {selected.file ? <Row k="file" v={selected.file} /> : null}
                {selected.path ? <Row k="path" v={selected.path} /> : null}
                {selected.root ? <Row k="root" v={selected.root} /> : null}
                {selected.count ? <Row k="count" v={String(selected.count)} /> : null}
                {selected.rev ? <Row k="rev" v={selected.rev} /> : null}
                {selected.session ? <Row k="session" v={selected.session} /> : null}
                {selected.part ? <Row k="part" v={selected.part} /> : null}
              </Stack>
              {selected.command ? (
                <>
                  <Typography variant="subtitle2">Evidence</Typography>
                  <Paper variant="outlined" sx={{ p: 1, fontFamily: "monospace", fontSize: 12, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                    {selected.command}
                  </Paper>
                </>
              ) : null}
              <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: "wrap" }}>
                {/* The legacy /session?id= route is not served by the app.
                    sessionHref() builds the real opencode server URL
                    (host:4096/server/<b64>/session/<id>), the same helper the
                    Sessions view uses. The part ID has no deep-link, so the
                    secondary action copies it. */}
                {selected.session ? (
                  <Button size="small" variant="outlined" endIcon={<OpenInNewIcon />}
                    href={sessionHref(selected.session)} target="_blank" rel="noopener">
                    Open session
                  </Button>
                ) : null}
                {selected.part ? (
                  <Button size="small" variant="outlined"
                    onClick={() => copyText(selected.part)}
                    title={selected.part}>
                    Copy part ID
                  </Button>
                ) : null}
              </Stack>
              <Divider />
              <Typography variant="subtitle2">Related unresolved</Typography>
              {related.length === 0 && <Typography variant="body2" color="text.secondary">No related nodes.</Typography>}
              <Stack spacing={0.5}>
                {related.map((n) => (
                  <Button key={n.id} size="small" variant="text" sx={{ justifyContent: "flex-start", textAlign: "left" }}
                    onClick={() => setSelected(n)}>
                    <Chip size="small" color={kindChipColor(n)} label={n.kind} sx={{ mr: 1 }} />
                    {short(n.sig || n.summary, 46)}
                  </Button>
                ))}
              </Stack>
            </Stack>
          )}
        </Box>
      </Drawer>
    </Box>
  );
}

function Legend({ color, label, line, square }) {
  return (
    <Stack direction="row" spacing={0.75} alignItems="center">
      <Box sx={{
        width: line ? 14 : 9,
        height: line ? 2 : 9,
        borderRadius: line ? 0 : square ? 1 : "50%",
        bgcolor: color,
        transform: square && !line ? "rotate(45deg)" : "none",
      }} />
      <Typography variant="caption" color="text.secondary">{label}</Typography>
    </Stack>
  );
}

function Row({ k, v }) {
  return (
    <Box component="div" sx={{ display: "flex", gap: 1 }}>
      <Typography component="dt" variant="caption" color="text.secondary" sx={{ minWidth: 64 }}>{k}</Typography>
      <Typography component="dd" variant="caption" sx={{ m: 0, wordBreak: "break-all" }}>{v}</Typography>
    </Box>
  );
}
