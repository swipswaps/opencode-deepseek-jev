import { Button, Stack, TextField, Typography } from "@mui/material";
import { dateStr } from "../lib.js";

function toInputValue(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  if (!Number.isFinite(d.getTime())) return "";
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function fromInputValue(value) {
  if (!value) return 0;
  const t = Date.parse(value);
  return Number.isFinite(t) ? t : 0;
}

export default function TimeRangeControl({ from = 0, to = 0, presetHours = 48, onPreset, onChange, onReset }) {
  const presets = [[24, "24h"], [48, "48h"], [168, "7d"], [0, "All"]];
  const explicit = Boolean(from || to);
  return (
    <Stack direction={{ xs: "column", md: "row" }} spacing={1} alignItems={{ xs: "stretch", md: "center" }} sx={{ width: "100%" }}>
      <Stack direction="row" spacing={0.5} useFlexGap sx={{ flexWrap: "wrap" }} aria-label="Time range presets">
        {presets.map(([h, label]) => (
          <Button
            key={label}
            size="small"
            variant={!explicit && presetHours === h ? "contained" : "outlined"}
            aria-pressed={!explicit && presetHours === h}
            onClick={() => onPreset && onPreset(h)}
            sx={{ minHeight: 44 }}
          >
            {label}
          </Button>
        ))}
        <Button
          size="small"
          variant={explicit ? "contained" : "outlined"}
          aria-pressed={explicit}
          onClick={() => onReset && onReset()}
          disabled={!explicit && presetHours === 48}
          sx={{ minHeight: 44 }}
        >
          Reset brush
        </Button>
      </Stack>
      <Stack direction="row" spacing={1} alignItems="center" useFlexGap sx={{ flexWrap: "wrap" }}>
        <TextField
          size="small"
          type="datetime-local"
          label="Start"
          value={toInputValue(from)}
          onChange={(e) => onChange && onChange({ from: fromInputValue(e.target.value), to })}
          slotProps={{ inputLabel: { shrink: true }, htmlInput: { "aria-label": "Timeline start time" } }}
          sx={{ minWidth: 190 }}
        />
        <TextField
          size="small"
          type="datetime-local"
          label="End"
          value={toInputValue(to)}
          onChange={(e) => onChange && onChange({ from, to: fromInputValue(e.target.value) })}
          slotProps={{ inputLabel: { shrink: true }, htmlInput: { "aria-label": "Timeline end time" } }}
          sx={{ minWidth: 190 }}
        />
        <Typography variant="caption" color="text.secondary" component="div">
          {explicit
            ? `${from ? dateStr(from) : "open start"} → ${to ? dateStr(to) : "open end"}`
            : presetHours > 0 ? `last ${presetHours}h` : "full range"}
        </Typography>
      </Stack>
    </Stack>
  );
}
