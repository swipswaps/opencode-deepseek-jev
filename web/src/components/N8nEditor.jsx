import { useEffect, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  Stack,
  Typography,
} from "@mui/material";

export default function N8nEditor() {
  const [doc, setDoc] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let stop = false;
    const load = async () => {
      try {
        const res = await fetch("/api/n8n", { cache: "no-store" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json = await res.json();
        if (!stop) { setDoc(json); setError(""); }
      } catch (e) {
        if (!stop) setError(String(e?.message || e));
      }
    };
    load();
    const timer = setInterval(load, 30000);
    return () => { stop = true; clearInterval(timer); };
  }, []);

  const running = Boolean(doc?.running);
  const scope = doc?.listen_scope || "unknown";
  return (
    <Box>
      <Stack direction={{ xs: "column", md: "row" }} justifyContent="space-between" alignItems={{ xs: "flex-start", md: "center" }} spacing={1} sx={{ mb: 2 }}>
        <Box>
          <Typography component="h1" variant="h5" sx={{ fontWeight: 800 }}>n8n editor</Typography>
          <Typography variant="body2" color="text.secondary">
            Same-origin authenticated proxy to the loopback n8n editor. Uses your existing n8n login after the dashboard auth.
          </Typography>
        </Box>
        <Stack direction="row" spacing={0.75} useFlexGap sx={{ flexWrap: "wrap" }}>
          <Chip size="small" color={running ? "success" : "default"} label={running ? "n8n running" : "n8n stopped"} />
          <Chip size="small" variant="outlined" label={`scope ${scope}`} />
          <Button size="small" variant="contained" component="a" href="/n8n/" target="_blank" rel="noopener">Open in new tab</Button>
        </Stack>
      </Stack>
      {error && <Alert severity="warning" sx={{ mb: 2 }}>Status refresh issue: {error}</Alert>}
      {!running && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          n8n is not currently listening on loopback. Start the local service with
          <code> python3 scripts/maintenance/n8n-observability.py --up</code>.
        </Alert>
      )}
      {running && scope !== "loopback" && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          n8n is listening outside loopback-only mode; check firewall/bind address before using the editor.
        </Alert>
      )}
      <Card variant="outlined">
        <CardContent sx={{ p: 1, "&:last-child": { pb: 1 } }}>
          <Box
            component="iframe"
            title="n8n editor"
            src="/n8n/"
            allow="clipboard-read; clipboard-write"
            sx={{ display: "block", width: "100%", height: { xs: "calc(100vh - 250px)", md: "calc(100vh - 210px)" }, minHeight: 680, border: 0, borderRadius: 1, bgcolor: "background.paper", "&:focus-visible": { outline: "2px solid", outlineColor: "primary.main", outlineOffset: 2 } }}
          />
        </CardContent>
      </Card>
    </Box>
  );
}
