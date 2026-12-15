import { useMemo, useState } from "react";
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

const METRICS = {
  lcp: {
    field: "lcp_ms",
    label: "LCP (Largest Contentful Paint) p95",
    short: "LCP p95",
    unit: "ms",
    good: 2500,
    improve: 4000,
    digits: 0,
  },
  inp: {
    field: "inp_ms",
    label: "INP proxy (maximum interaction duration) p95",
    short: "INP proxy p95",
    unit: "ms",
    good: 200,
    improve: 500,
    digits: 0,
  },
  cls: {
    field: "cls",
    label: "CLS (Cumulative Layout Shift) p95",
    short: "CLS p95",
    unit: "",
    good: 0.1,
    improve: 0.25,
    digits: 3,
  },
  fcp: {
    field: "fcp_ms",
    label: "FCP (First Contentful Paint) p50",
    short: "FCP p50",
    unit: "ms",
    good: 1800,
    improve: 3000,
    digits: 0,
  },
  ttfb: {
    field: "ttfb_ms",
    label: "TTFB (Time To First Byte) p50",
    short: "TTFB p50",
    unit: "ms",
    good: 800,
    improve: 1800,
    digits: 0,
  },
  loaf: {
    field: "loa_f_max_ms",
    label: "LoAF (Long Animation Frame) max",
    short: "LoAF max",
    unit: "ms",
    good: 200,
    improve: 500,
    digits: 0,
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

function tsMs(ts) {
  if (typeof ts === "number" && Number.isFinite(ts)) return ts;
  const parsed = Date.parse(ts || "");
  return Number.isFinite(parsed) ? parsed : null;
}

function summarize(entries) {
  const filtered = entries || [];
  const recent = filtered.slice().sort((a, b) => (tsMs(b.ts) || 0) - (tsMs(a.ts) || 0));
  const lcp = metricValues(filtered, "lcp_ms");
  const inp = metricValues(filtered, "inp_ms");
  const cls = metricValues(filtered, "cls");
  const fcp = metricValues(filtered, "fcp_ms");
  const ttfb = metricValues(filtered, "ttfb_ms");
  const loaf = metricValues(filtered, "loa_f_max_ms");
  const inps = metricValues(filtered, "inp_ms");
  return {
    count: filtered.length,
    lcpP50: percentile(lcp, 0.5),
    lcpP95: percentile(lcp, 0.95),
    inpP95: percentile(inps, 0.95),
    inpMax: inp.length ? Math.max(...inp) : null,
    clsP95: percentile(cls, 0.95),
    fcpP50: percentile(fcp, 0.5),
    ttfbP50: percentile(ttfb, 0.5),
    loafMax: loaf.length ? Math.max(...loaf) : null,
    last: tsMs(recent[0]?.ts),
    lcpSeries: recent.slice(0, 30).reverse().map((e) => Number(e.lcp_ms)).filter(Number.isFinite),
    inpSeries: recent.slice(0, 30).reverse().map((e) => Number(e.inp_ms)).filter(Number.isFinite),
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
        <Typography variant="h6" sx={{ mt: 0.5, color: colorFor(status), fontVariantNumeric: "tabular-nums" }}>
          {fmtMetric(metric, value)}
        </Typography>
        <Box sx={{ mt: 0.5 }}>
          <Sparkline values={series} color={theme.palette[status === "good" ? "success" : status === "improve" ? "warning" : status === "poor" ? "error" : "primary"].main} theme={theme} />
        </Box>
      </Box>
    </Tooltip>
  );
}

export default function RumPanel() {
  const theme = useTheme();
  const remote = useRemote("/api/rum?limit=500", 60000);
  const [route, setRoute] = useState("all");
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

  return (
    <Card sx={{ mt: 2 }}>
      <CardContent sx={{ p: 2, "&:last-child": { pb: 2 } }}>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1}>
          <Box sx={{ minWidth: 0 }}>
            <Typography component="h2" variant="h6">Real User Monitoring (RUM)</Typography>
            <Typography variant="caption" color="text.secondary" component="div">
              Browser field samples from real page loads: LCP (Largest Contentful Paint), FCP (First Contentful Paint), CLS (Cumulative Layout Shift), INP proxy (Interaction to Next Paint max-event duration), TTFB (Time To First Byte), LoAF (Long Animation Frames).
            </Typography>
            <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.25 }}>
              Source: data/observability/rum.jsonl via /api/rum · refreshed {latest ? `${dateStr(latest)} (${timeStr(latest)})` : "—"}
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Chip size="small" color={summary.count ? "success" : "default"} label={`${summary.count} samples`} />
            <Chip size="small" variant="outlined" label={`${grouped.length} routes`} />
          </Stack>
        </Stack>

        {remote.error && <Alert severity="warning" sx={{ mt: 1.25 }}>RUM unavailable: {remote.error}</Alert>}
        {!remote.data && !remote.error && <Typography variant="body2" color="text.secondary" sx={{ mt: 1.25 }}>Loading RUM samples…</Typography>}
        {remote.data && !entries.length && (
          <Alert severity="info" sx={{ mt: 1.25 }}>
            No RUM samples yet. Open pages in a browser; the client RUM hook posts aggregated LCP/FCP/CLS/INP-proxy/TTFB/LoAF samples to <code>/api/rum</code> automatically.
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
              <MetricTile metric={METRICS.lcp} value={summary.lcpP95} series={summary.lcpSeries} theme={theme} />
              <MetricTile metric={METRICS.inp} value={summary.inpP95} series={summary.inpSeries} theme={theme} />
              <MetricTile metric={METRICS.cls} value={summary.clsP95} series={summary.clsSeries} theme={theme} />
              <Box sx={{ p: 1.5, border: "1px solid", borderColor: "divider", borderRadius: 2, minWidth: 0 }}>
                <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600 }}>Field context</Typography>
                <Stack spacing={0.35} sx={{ mt: 0.75 }}>
                  <Typography variant="body2">FCP p50 <strong>{fmtMetric(METRICS.fcp, summary.fcpP50)}</strong></Typography>
                  <Typography variant="body2">TTFB p50 <strong>{fmtMetric(METRICS.ttfb, summary.ttfbP50)}</strong></Typography>
                  <Typography variant="body2">LoAF max <strong>{fmtMetric(METRICS.loaf, summary.loafMax)}</strong></Typography>
                  <Typography variant="body2">INP max <strong>{fmtMetric(METRICS.inp, summary.inpMax)}</strong></Typography>
                </Stack>
              </Box>
            </Box>

            <TableContainer sx={{ mt: 1.5, overflowX: "auto", border: "1px solid", borderColor: "divider", borderRadius: 1.5 }}>
              <Table size="small" aria-label="Real User Monitoring route table">
                <TableHead>
                  <TableRow>
                    <TableCell>Page</TableCell>
                    <TableCell align="right">Samples</TableCell>
                    <TableCell align="right">LCP p95</TableCell>
                    <TableCell align="right">CLS p95</TableCell>
                    <TableCell align="right">INP proxy p95</TableCell>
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
                        <TableCell align="right" sx={{ color: colorFor(statusFor(METRICS.lcp, s.lcpP95)), fontVariantNumeric: "tabular-nums" }}>{fmtMetric(METRICS.lcp, s.lcpP95)}</TableCell>
                        <TableCell align="right" sx={{ color: colorFor(statusFor(METRICS.cls, s.clsP95)), fontVariantNumeric: "tabular-nums" }}>{fmtMetric(METRICS.cls, s.clsP95)}</TableCell>
                        <TableCell align="right" sx={{ color: colorFor(statusFor(METRICS.inp, s.inpP95)), fontVariantNumeric: "tabular-nums" }}>{fmtMetric(METRICS.inp, s.inpP95)}</TableCell>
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
          </>
        )}
      </CardContent>
    </Card>
  );
}
