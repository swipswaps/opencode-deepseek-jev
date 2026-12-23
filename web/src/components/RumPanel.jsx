import { useEffect, useMemo, useRef, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Tooltip,
  Typography,
  useTheme,
} from "@mui/material";
import { dateStr, timeStr } from "../lib.js";
import { useRemote } from "../useLive.js";
import { loadPlot } from "../plotLoader.js";

const METRICS = {
  lcp: {
    field: "lcp_ms",
    label: "LCP (Largest Contentful Paint) p75",
    short: "LCP p75",
    unit: "ms",
    good: 2500,
    improve: 4000,
    digits: 0,
    percentile: 0.75,
  },
  inp: {
    field: "inp_ms",
    label: "INP (Interaction to Next Paint) p75 from web-vitals",
    short: "INP p75",
    unit: "ms",
    good: 200,
    improve: 500,
    digits: 0,
    percentile: 0.75,
  },
  cls: {
    field: "cls",
    label: "CLS (Cumulative Layout Shift) p75",
    short: "CLS p75",
    unit: "",
    good: 0.1,
    improve: 0.25,
    digits: 3,
    percentile: 0.75,
  },
  fcp: {
    field: "fcp_ms",
    label: "FCP (First Contentful Paint) p50",
    short: "FCP p50",
    unit: "ms",
    good: 1800,
    improve: 3000,
    digits: 0,
    percentile: 0.5,
  },
  ttfb: {
    field: "ttfb_ms",
    label: "TTFB (Time To First Byte) p50",
    short: "TTFB p50",
    unit: "ms",
    good: 800,
    improve: 1800,
    digits: 0,
    percentile: 0.5,
  },
  loaf: {
    field: "loa_f_max_ms",
    label: "LoAF (Long Animation Frame) max",
    short: "LoAF max",
    unit: "ms",
    good: 200,
    improve: 500,
    digits: 0,
    percentile: 0.95,
  },
};

const ROUTE_LABELS = {
  "#overview": "Overview",
  "#network": "Network",
  "#activity": "Activity",
  "#sessions": "Sessions",
  "#lineage": "Lineage",
  "#todos": "Todos",
  "#usability": "Usability",
  "#settings": "Settings",
};

function routeLabel(route) {
  const raw = String(route || "#overview");
  if (ROUTE_LABELS[raw]) return ROUTE_LABELS[raw];
  return raw.replace(/^#/, "").replace(/[-_]/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

function tsMs(ts) {
  if (typeof ts === "number" && Number.isFinite(ts)) return ts;
  const parsed = Date.parse(ts || "");
  return Number.isFinite(parsed) ? parsed : null;
}

function percentile(values, p) {
  const clean = values.filter((v) => typeof v === "number" && Number.isFinite(v)).sort((a, b) => a - b);
  if (!clean.length) return null;
  const pos = (clean.length - 1) * p;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return clean[lo] + (clean[hi] - clean[lo]) * (pos - lo);
}

function metricValues(entries, field) {
  return entries.map((entry) => Number(entry[field])).filter((v) => Number.isFinite(v));
}

function statusFor(metric, value) {
  if (value == null || !Number.isFinite(value)) return "na";
  if (value <= metric.good) return "good";
  if (value <= metric.improve) return "improve";
  return "poor";
}

function colorFor(status) {
  if (status === "good") return "success.main";
  if (status === "improve") return "warning.main";
  if (status === "poor") return "error.main";
  return "text.disabled";
}

function fmtMetric(metric, value) {
  if (value == null || !Number.isFinite(value)) return "—";
  const text = Number(value).toFixed(metric.digits);
  return metric.unit ? `${text} ${metric.unit}` : text;
}

function summarize(entries) {
  const filtered = entries || [];
  const recent = filtered.slice().sort((a, b) => (tsMs(b.ts) || 0) - (tsMs(a.ts) || 0));
  const modern = filtered.filter((entry) => Number(entry.schema || 1) >= 2);
  const modernRecent = modern.slice().sort((a, b) => (tsMs(b.ts) || 0) - (tsMs(a.ts) || 0));
  const lcp = metricValues(filtered, "lcp_ms");
  const inp = metricValues(modern, "inp_ms");
  const cls = metricValues(filtered, "cls");
  const fcp = metricValues(filtered, "fcp_ms");
  const ttfb = metricValues(filtered, "ttfb_ms");
  const loaf = metricValues(filtered, "loa_f_max_ms");
  const lastInp = modernRecent.find((entry) => Number.isFinite(Number(entry.inp_ms))) || null;
  return {
    count: filtered.length,
    modernCount: modern.length,
    lcpP75: percentile(lcp, 0.75),
    inpP75: percentile(inp, 0.75),
    inpMax: inp.length ? Math.max(...inp) : null,
    clsP75: percentile(cls, 0.75),
    fcpP50: percentile(fcp, 0.5),
    ttfbP50: percentile(ttfb, 0.5),
    loafMax: loaf.length ? Math.max(...loaf) : null,
    last: tsMs(recent[0]?.ts),
    lastInp,
    lcpSeries: recent.slice(0, 30).reverse().map((e) => Number(e.lcp_ms)).filter(Number.isFinite),
    inpSeries: modernRecent.slice(0, 30).reverse().map((e) => Number(e.inp_ms)).filter(Number.isFinite),
    clsSeries: recent.slice(0, 30).reverse().map((e) => Number(e.cls)).filter(Number.isFinite),
  };
}

function Sparkline({ values, color, theme }) {
  if (!values || values.length < 2) return null;
  const w = 180;
  const h = 34;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const points = values.map((v, i) => {
    const x = (i / (values.length - 1)) * w;
    const y = h - 3 - ((v - min) / span) * (h - 8);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(" ");
  return (
    <svg viewBox={`0 0 ${w} ${h}`} width="100%" height={h} role="img" aria-label="Recent samples sparkline" style={{ display: "block" }}>
      <polyline points={points} fill="none" stroke={color || theme.palette.primary.main} strokeWidth={1.8} strokeLinejoin="round" />
    </svg>
  );
}

function MetricTile({ metric, value, series, theme }) {
  const status = statusFor(metric, value);
  return (
    <Tooltip title={`${metric.label} · good ≤ ${metric.good}${metric.unit ? " " + metric.unit : ""}, needs improvement ≤ ${metric.improve}${metric.unit ? " " + metric.unit : ""}, poor > ${metric.improve}${metric.unit ? " " + metric.unit : ""}`}>
      <Box sx={{ p: 1.5, border: "1px solid", borderColor: "divider", borderRadius: 2, minWidth: 0 }}>
        <Stack direction="row" justifyContent="space-between" spacing={0.75} alignItems="center">
          <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600 }}>{metric.short}</Typography>
          <Chip size="small" label={status === "na" ? "n/a" : status} color={status === "good" ? "success" : status === "improve" ? "warning" : status === "poor" ? "error" : "default"} variant={status === "good" ? "outlined" : "filled"} sx={{ height: 20, fontSize: 10 }} />
        </Stack>
        <Typography variant="h6" component="div" sx={{ mt: 0.5, color: colorFor(status), fontVariantNumeric: "tabular-nums" }}>
          {fmtMetric(metric, value)}
        </Typography>
        <Box sx={{ mt: 0.5 }}>
          <Sparkline values={series} color={theme.palette[status === "good" ? "success" : status === "improve" ? "warning" : status === "poor" ? "error" : "primary"].main} theme={theme} />
        </Box>
      </Box>
    </Tooltip>
  );
}

function RouteHistoryPlot({ entries, metric, theme }) {
  const hostRef = useRef(null);
  const [Plot, setPlot] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    loadPlot()
      .then((lib) => { if (alive) setPlot(lib); })
      .catch((err) => { if (alive) setError(err.message || String(err)); });
    return () => { alive = false; };
  }, []);
  const rows = useMemo(() => entries
    .map((entry) => {
      const ts = tsMs(entry.ts);
      const value = Number(entry[metric.field]);
      if (ts == null || !Number.isFinite(value)) return null;
      return { date: new Date(ts), value, route: routeLabel(entry.route || "#overview") };
    })
    .filter(Boolean)
    .sort((a, b) => a.date - b.date), [entries, metric]);
  useEffect(() => {
    if (!Plot || !hostRef.current) return undefined;
    const host = hostRef.current;
    host.replaceChildren();
    if (!rows.length) {
      const p = document.createElement("p");
      p.textContent = "No samples for this route and metric yet.";
      host.appendChild(p);
      return undefined;
    }
    const width = Math.max(300, Math.min(1100, window.innerWidth - 120));
    let chart;
    try {
      chart = Plot.plot({
        width,
        height: 250,
        marginLeft: 54,
        marginBottom: 36,
        style: { background: "transparent", color: theme.palette.text.secondary, fontSize: "11px" },
        x: { type: "utc", label: null },
        y: { label: metric.short, grid: true },
        color: { legend: true },
        marks: [
          Plot.ruleY([metric.good], { stroke: theme.palette.text.disabled, strokeDasharray: "4 4", strokeOpacity: 0.5 }),
          Plot.line(rows, { x: "date", y: "value", stroke: "route", strokeWidth: 1.6 }),
          Plot.dot(rows, { x: "date", y: "value", stroke: "route", r: 2.6, fill: "transparent", tip: true }),
        ],
      });
    } catch (err) {
      setError(err.message || String(err));
      return undefined;
    }
    host.appendChild(chart);
    return () => { try { chart.remove(); } catch {} };
  }, [Plot, rows, metric, theme]);
  return (
    <Box sx={{ mt: 1.5 }}>
      {error && <Alert severity="warning">Route history chart unavailable: {error}</Alert>}
      {!Plot && !error && <Typography variant="caption" color="text.secondary">Loading Observable Plot chart…</Typography>}
      <Box ref={hostRef} sx={{ width: "100%", overflowX: "auto" }} aria-label="RUM route history chart" />
    </Box>
  );
}

export default function RumPanel() {
  const theme = useTheme();
  const remote = useRemote("/api/rum?limit=500", 60000);
  const [route, setRoute] = useState("all");
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyMetric, setHistoryMetric] = useState("lcp");
  const entries = remote.data?.entries || [];
  const grouped = useMemo(() => {
    const map = new Map();
    for (const entry of entries) {
      const key = entry.route || "#overview";
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(entry);
    }
    return [...map.entries()]
      .map(([key, rows]) => ({ key, label: routeLabel(key), rows, summary: summarize(rows) }))
      .sort((a, b) => b.summary.count - a.summary.count || a.label.localeCompare(b.label));
  }, [entries]);
  const filtered = route === "all" ? entries : entries.filter((entry) => (entry.route || "#overview") === route);
  const summary = useMemo(() => summarize(filtered), [filtered]);
  const latest = summary.last || (typeof remote.updated === "number" ? remote.updated : null);
  const routeButtons = [{ key: "all", label: "All", count: entries.length }, ...grouped.map((g) => ({ key: g.key, label: g.label, count: g.summary.count }))];
  const selectedLabel = route === "all" ? "All routes" : routeLabel(route);
  const inpTarget = summary.lastInp?.inp_target || null;
  const inpParts = summary.lastInp && summary.lastInp.inp_input_delay_ms != null
    ? `input ${fmtMetric(METRICS.inp, summary.lastInp.inp_input_delay_ms)} · processing ${fmtMetric(METRICS.inp, summary.lastInp.inp_processing_ms)} · presentation ${fmtMetric(METRICS.inp, summary.lastInp.inp_presentation_ms)}`
    : "no attributed interaction yet";

  return (
    <Card sx={{ mt: 2 }}>
      <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1}>
          <Box sx={{ minWidth: 0 }}>
            <Typography component="h2" variant="h6">Real User Monitoring (RUM)</Typography>
            <Typography variant="caption" color="text.secondary" component="div">
              Browser field samples from real page loads: LCP (Largest Contentful Paint), FCP (First Contentful Paint), CLS (Cumulative Layout Shift), INP (Interaction to Next Paint from web-vitals), TTFB (Time To First Byte), LoAF (Long Animation Frames). Field scores use p75 for LCP/CLS/INP and p50 for FCP/TTFB.
            </Typography>
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.25 }}>
              Source: data/observability/rum.jsonl via /api/rum · refreshed {latest ? `${dateStr(latest)} (${timeStr(latest)})` : "—"}
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Chip size="small" color={summary.count ? "success" : "default"} label={`${summary.count} samples`} />
            <Chip size="small" variant="outlined" label={`${summary.modernCount} web-vitals`} />
            <Chip size="small" variant="outlined" label={`${grouped.length} routes`} />
          </Stack>
        </Stack>

        {remote.error && <Alert severity="warning" sx={{ mt: 1.25 }}>RUM unavailable: {remote.error}</Alert>}
        {!remote.data && !remote.error && <Typography variant="body2" color="text.secondary" sx={{ mt: 1.25 }}>Loading RUM samples…</Typography>}
        {remote.data && !entries.length && (
          <Alert severity="info" sx={{ mt: 1.25 }}>
            No RUM samples yet. Open pages in a browser; the client RUM hook posts aggregated LCP/FCP/CLS/INP/TTFB/LoAF samples from web-vitals to <code>/api/rum</code> automatically.
          </Alert>
        )}

        {entries.length > 0 && (
          <>
            <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 1.5, flexWrap: "wrap" }} aria-label="RUM route filter">
              {routeButtons.map((item) => (
                <Button key={item.key} size="small" variant={route === item.key ? "contained" : "outlined"}
                  aria-pressed={route === item.key} onClick={() => setRoute(item.key)}
                  sx={{ minHeight: 44 }}>
                  {item.label} ({item.count})
                </Button>
              ))}
            </Stack>

            <Box sx={{ display: "grid", gridTemplateColumns: { xs: "repeat(2,minmax(0,1fr))", md: "repeat(4,minmax(0,1fr))" }, gap: 1.5, mt: 1.5 }}>
              <MetricTile metric={METRICS.lcp} value={summary.lcpP75} series={summary.lcpSeries} theme={theme} />
              <MetricTile metric={METRICS.inp} value={summary.inpP75} series={summary.inpSeries} theme={theme} />
              <MetricTile metric={METRICS.cls} value={summary.clsP75} series={summary.clsSeries} theme={theme} />
              <Box sx={{ p: 1.5, border: "1px solid", borderColor: "divider", borderRadius: 2, minWidth: 0 }}>
                <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600 }}>Field context · {selectedLabel}</Typography>
                <Stack spacing={0.35} sx={{ mt: 0.75 }}>
                  <Typography variant="body2">FCP p50 <strong>{fmtMetric(METRICS.fcp, summary.fcpP50)}</strong></Typography>
                  <Typography variant="body2">TTFB p50 <strong>{fmtMetric(METRICS.ttfb, summary.ttfbP50)}</strong></Typography>
                  <Typography variant="body2">LoAF max <strong>{fmtMetric(METRICS.loaf, summary.loafMax)}</strong></Typography>
                  <Typography variant="body2">INP max <strong>{fmtMetric(METRICS.inp, summary.inpMax)}</strong></Typography>
                  <Typography variant="caption" color="text.secondary" sx={{ overflowWrap: "anywhere" }}>
                    INP attribution: {inpParts}{inpTarget ? ` · target ${inpTarget}` : ""}
                  </Typography>
                </Stack>
              </Box>
            </Box>

            <Stack direction="row" spacing={1} useFlexGap sx={{ mt: 1.5, flexWrap: "wrap", alignItems: "center" }}>
              <Button size="small" variant="outlined" onClick={() => setHistoryOpen((v) => !v)}
                aria-expanded={historyOpen} sx={{ minHeight: 44 }}>
                {historyOpen ? "Hide route history chart" : "Show route history chart (Observable Plot)"}
              </Button>
              {historyOpen && (
                <Stack direction="row" spacing={0.5} useFlexGap sx={{ flexWrap: "wrap" }} aria-label="RUM history metric">
                  {[
                    ["lcp", "LCP p75"],
                    ["inp", "INP p75"],
                    ["cls", "CLS p75"],
                  ].map(([id, label]) => (
                    <Button key={id} size="small" variant={historyMetric === id ? "contained" : "outlined"}
                      aria-pressed={historyMetric === id} onClick={() => setHistoryMetric(id)}
                      sx={{ minHeight: 44 }}>
                      {label}
                    </Button>
                  ))}
                </Stack>
              )}
            </Stack>
            {historyOpen && (
              <RouteHistoryPlot entries={filtered} metric={METRICS[historyMetric]} theme={theme} />
            )}

            <TableContainer sx={{ mt: 1.5, overflowX: "auto", border: "1px solid", borderColor: "divider", borderRadius: 1.5 }}>
              <Table size="small" aria-label="Real User Monitoring route table">
                <TableHead>
                  <TableRow>
                    <TableCell>Page</TableCell>
                    <TableCell align="right">Samples</TableCell>
                    <TableCell align="right">LCP p75</TableCell>
                    <TableCell align="right">CLS p75</TableCell>
                    <TableCell align="right">INP p75</TableCell>
                    <TableCell align="right">FCP p50</TableCell>
                    <TableCell align="right">TTFB p50</TableCell>
                    <TableCell align="right">LoAF max</TableCell>
                    <TableCell>Last sample</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {grouped.map((group) => {
                    const s = group.summary;
                    return (
                      <TableRow key={group.key} selected={route === group.key} hover>
                        <TableCell>
                          <Button size="small" variant="text" onClick={() => setRoute(group.key)} aria-pressed={route === group.key}
                            sx={{ minHeight: 44, justifyContent: "flex-start", px: 0.75 }}>
                            {group.label}
                          </Button>
                        </TableCell>
                        <TableCell align="right">{s.count}</TableCell>
                        <TableCell align="right" sx={{ color: colorFor(statusFor(METRICS.lcp, s.lcpP75)), fontVariantNumeric: "tabular-nums" }}>{fmtMetric(METRICS.lcp, s.lcpP75)}</TableCell>
                        <TableCell align="right" sx={{ color: colorFor(statusFor(METRICS.cls, s.clsP75)), fontVariantNumeric: "tabular-nums" }}>{fmtMetric(METRICS.cls, s.clsP75)}</TableCell>
                        <TableCell align="right" sx={{ color: colorFor(statusFor(METRICS.inp, s.inpP75)), fontVariantNumeric: "tabular-nums" }}>{fmtMetric(METRICS.inp, s.inpP75)}</TableCell>
                        <TableCell align="right" sx={{ fontVariantNumeric: "tabular-nums" }}>{fmtMetric(METRICS.fcp, s.fcpP50)}</TableCell>
                        <TableCell align="right" sx={{ fontVariantNumeric: "tabular-nums" }}>{fmtMetric(METRICS.ttfb, s.ttfbP50)}</TableCell>
                        <TableCell align="right" sx={{ color: colorFor(statusFor(METRICS.loaf, s.loafMax)), fontVariantNumeric: "tabular-nums" }}>{fmtMetric(METRICS.loaf, s.loafMax)}</TableCell>
                        <TableCell sx={{ whiteSpace: "nowrap" }}>{s.last ? dateStr(s.last) : "—"}</TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </TableContainer>
            {summary.modernCount === 0 && (
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.75 }}>
                Legacy entries without web-vitals schema are excluded from true INP values; new page loads will populate this metric.
              </Typography>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
