import { Alert, Box, Button, Card, CardContent, Chip, Stack, Typography } from "@mui/material";
import { useRemote } from "../useLive.js";
import { dateStr, fmtInt } from "../lib.js";

function topEntries(map, n = 6) {
  if (!map || typeof map !== "object") return [];
  return Object.entries(map)
    .map(([key, value]) => [key, Number(value) || 0])
    .sort((a, b) => b[1] - a[1] || String(a[0]).localeCompare(String(b[0])))
    .slice(0, n);
}

function shortText(text, n = 28) {
  const s = String(text || "");
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

function baseName(path) {
  const parts = String(path || "").split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || String(path || "");
}

function patchFiles(patch) {
  const raw = patch?.files;
  if (Array.isArray(raw)) return raw;
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : [raw];
    } catch {
      return [raw];
    }
  }
  return [];
}

export default function TopSignalsCard() {
  const remote = useRemote("/api/signals", 60000);
  const data = remote.data;
  const signatures = topEntries(data?.signatures);
  const ruleMentions = topEntries(data?.ruleMentions, 4);
  const errors = Array.isArray(data?.errors) ? data.errors.slice(0, 5) : [];
  const patches = Array.isArray(data?.patches) ? data.patches.slice(0, 4) : [];

  return (
    <Card variant="outlined" sx={{ mb: 2 }} id="top-error-signatures">
      <CardContent>
        <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1} sx={{ mb: 0.75 }}>
          <Box>
            <Typography component="h2" variant="h6">Top error signatures</Typography>
            <Typography variant="body2" color="text.secondary">
              Compact guard/error signal summary. Full deduplicated clusters, graph, timeline, and runbooks live in Incident Evidence.
            </Typography>
          </Box>
          <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
            <Chip size="small" variant="outlined" label={`${fmtInt(data?.errorCount || 0)} recent errors`} />
            <Chip size="small" variant="outlined" label={`${signatures.length} signatures`} />
            <Chip size="small" variant="outlined" label={`${fmtInt(data?.patches?.length || 0)} patches`} />
          </Stack>
        </Stack>

        {remote.error && <Alert severity="warning" sx={{ mb: 1 }}>Signals unavailable: {remote.error}</Alert>}
        {!data && !remote.error && <Typography variant="body2" color="text.secondary">Loading error signals…</Typography>}
        {data && !signatures.length && !errors.length && (
          <Alert severity="info">No recent error signatures in the current window.</Alert>
        )}

        {data && (
          <>
            {signatures.length > 0 && (
              <>
                <Typography variant="body2" sx={{ fontWeight: 600, mt: 0.5 }}>Signatures</Typography>
                <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 0.5, flexWrap: "wrap" }}>
                  {signatures.map(([sig, count]) => (
                    <Chip
                      key={sig}
                      size="small"
                      clickable
                      color="warning"
                      variant="outlined"
                      label={`${shortText(sig, 34)} ×${fmtInt(count)}`}
                      component="a"
                      href={`/app/#evidence?q=${encodeURIComponent(sig)}`}
                      sx={{ minHeight: 44 }}
                    />
                  ))}
                </Stack>
              </>
            )}

            {errors.length > 0 && (
              <Box sx={{ mt: 1.25 }}>
                <Typography variant="body2" sx={{ fontWeight: 600 }}>Recent errors</Typography>
                <Stack spacing={0.5} sx={{ mt: 0.5 }}>
                  {errors.map((e, i) => (
                    <Typography key={`${e.sid || "err"}-${e.ts || i}`} variant="caption" color="text.secondary" component="div" noWrap>
                      {dateStr(e.ts)} · {e.tool || "?"} · {shortText(e.title || e.sid || "error", 90)}
                    </Typography>
                  ))}
                </Stack>
              </Box>
            )}

            {ruleMentions.length > 0 && (
              <Box sx={{ mt: 1.25 }}>
                <Typography variant="body2" sx={{ fontWeight: 600 }}>Rule mentions</Typography>
                <Stack direction="row" spacing={0.75} useFlexGap sx={{ mt: 0.5, flexWrap: "wrap" }}>
                  {ruleMentions.map(([rule, count]) => (
                    <Chip key={rule} size="small" variant="outlined" label={`${shortText(rule, 28)} ×${fmtInt(count)}`} sx={{ minHeight: 44 }} />
                  ))}
                </Stack>
              </Box>
            )}

            {patches.length > 0 && (
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1 }}>
                Most patched: {patches.map((p) => `${patchFiles(p).map(baseName).join(", ") || "files"} (${fmtInt(p.n || 0)})`).join(" · ")}
              </Typography>
            )}

            <Stack direction="row" spacing={0.75} sx={{ mt: 1.25 }}>
              <Button size="small" variant="outlined" component="a" href="/app/#evidence" sx={{ minHeight: 44 }}>
                Open full Incident Evidence
              </Button>
            </Stack>
          </>
        )}
      </CardContent>
    </Card>
  );
}
