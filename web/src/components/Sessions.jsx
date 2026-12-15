import { useEffect, useMemo, useState } from "react";
import {
  Alert,
  Box,
  Card,
  Chip,
  IconButton,
  InputAdornment,
  MenuItem,
  Skeleton,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TablePagination,
  TableRow,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import OpenInNewIcon from "@mui/icons-material/OpenInNew";
import SearchIcon from "@mui/icons-material/Search";
import { useRemote } from "../useLive.js";
import {
  dateStr,
  fmtCompact,
  fmtDur,
  fmtUsd,
  parseModel,
  sessionDuration,
  sessionHref,
} from "../lib.js";

export default function Sessions({ isMobile }) {
  const { data: sessions, error } = useRemote("/api/sessions?limit=200", 60000);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState("recent");
  const [page, setPage] = useState(0);
  const [rowsPerPage, setRowsPerPage] = useState(50);
  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (Array.isArray(sessions) ? sessions : [])
      .filter((s) => {
        if (!q) return true;
        return [s.title, s.id, s.directory, s.agent, s.model].join(" ").toLowerCase().includes(q);
      })
      .slice()
      .sort((a, b) => {
        if (sort === "cost") return (Number(b.cost) || 0) - (Number(a.cost) || 0);
        if (sort === "tokens") return ((Number(b.tokens_input) || 0) + (Number(b.tokens_output) || 0)) - ((Number(a.tokens_input) || 0) + (Number(a.tokens_output) || 0));
        if (sort === "duration") return sessionDuration(b) - sessionDuration(a);
        return Number(b.time_updated) - Number(a.time_updated);
      });
  }, [sessions, query, sort]);
  useEffect(() => { setPage(0); }, [query, sort, rowsPerPage]);
  const pageCount = Math.max(1, Math.ceil(rows.length / Math.max(1, rowsPerPage)));
  const safePage = Math.min(page, pageCount - 1);
  const pagedRows = useMemo(
    () => rows.slice(safePage * rowsPerPage, safePage * rowsPerPage + rowsPerPage),
    [rows, safePage, rowsPerPage],
  );
  const totalCost = rows.reduce((sum, s) => sum + (Number(s.cost) || 0), 0);

  return (
    <Box>
      <Stack direction={{ xs: "column", sm: "row" }} justifyContent="space-between" alignItems={{ xs: "stretch", sm: "center" }} spacing={1} sx={{ mb: 2 }}>
        <Box>
          <Typography component="h1" variant="h4">Sessions</Typography>
          <Typography variant="body2" color="text.secondary">
            {rows.length} sessions · {fmtUsd(totalCost)} · cost, tokens, model, and last update
          </Typography>
        </Box>
        <Stack direction={{ xs: "column", sm: "row" }} spacing={1}>
          <TextField
            select
            size="small"
            label="Sort"
            value={sort}
            onChange={(e) => setSort(e.target.value)}
            sx={{ minWidth: 140 }}
          >
            <MenuItem value="recent">Recent</MenuItem>
            <MenuItem value="cost">Cost</MenuItem>
            <MenuItem value="tokens">Tokens</MenuItem>
            <MenuItem value="duration">Duration</MenuItem>
          </TextField>
          <TextField
            size="small"
            placeholder="Search title, model, directory…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            sx={{ minWidth: { sm: 300 } }}
            slotProps={{
              input: {
                startAdornment: (
                  <InputAdornment position="start">
                    <SearchIcon fontSize="small" />
                  </InputAdornment>
                ),
              },
              htmlInput: { "aria-label": "Search sessions" },
            }}
          />
        </Stack>
      </Stack>

      {error && <Alert severity="warning" sx={{ mb: 1 }}>{error}</Alert>}
      {!sessions && !error && <Skeleton variant="rounded" height={320} />}

      {sessions && isMobile && (
        <Stack spacing={1}>
          {pagedRows.map((s) => (
            <Card key={s.id} sx={{ p: 1.5 }}>
              <Stack direction="row" spacing={1} justifyContent="space-between" alignItems="flex-start">
                <Box sx={{ minWidth: 0 }}>
                  <Typography variant="body2" sx={{ fontWeight: 700 }} noWrap>
                    {s.title || s.id}
                  </Typography>
                  <Typography variant="caption" color="text.secondary" component="div" noWrap>
                    {parseModel(s.model)} · {s.agent || "?"}
                  </Typography>
                </Box>
                <IconButton size="small" component="a" href={sessionHref(s.id)} target="_blank" rel="noopener" aria-label="Open session">
                  <OpenInNewIcon fontSize="small" />
                </IconButton>
              </Stack>
              <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" sx={{ mt: 1 }}>
                <Chip size="small" label={fmtUsd(s.cost)} color={Number(s.cost) >= 0.1 ? "error" : "default"} variant={Number(s.cost) >= 0.1 ? "filled" : "outlined"} />
                <Chip size="small" label={`${fmtCompact(s.tokens_input)} in`} variant="outlined" />
                <Chip size="small" label={`${fmtCompact(s.tokens_output)} out`} variant="outlined" />
                <Chip size="small" label={fmtDur(sessionDuration(s))} variant="outlined" />
              </Stack>
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1 }} noWrap>
                {s.directory} · {dateStr(s.time_updated)}
              </Typography>
            </Card>
          ))}
        </Stack>
      )}

      {sessions && !isMobile && (
        <TableContainer component={Card}>
          <Table size="small" aria-label="Sessions">
            <TableHead>
              <TableRow>
                <TableCell>Session</TableCell>
                <TableCell>Model</TableCell>
                <TableCell>Updated</TableCell>
                <TableCell align="right">Duration</TableCell>
                <TableCell align="right">Tokens</TableCell>
                <TableCell align="right">Cost</TableCell>
                <TableCell align="right">Open</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {pagedRows.map((s) => (
                <TableRow key={s.id} hover>
                  <TableCell sx={{ maxWidth: 380 }}>
                    <Typography variant="body2" noWrap sx={{ fontWeight: 600 }}>
                      {s.title || s.id}
                    </Typography>
                    <Typography variant="caption" color="text.secondary" component="div" noWrap>
                      {s.directory}
                    </Typography>
                  </TableCell>
                  <TableCell>
                    <Typography variant="caption">{parseModel(s.model)}</Typography>
                    <Typography variant="caption" color="text.secondary" component="div">
                      {s.agent || "?"}
                    </Typography>
                  </TableCell>
                  <TableCell>
                    <Typography variant="caption">{dateStr(s.time_updated)}</Typography>
                  </TableCell>
                  <TableCell align="right">
                    <Typography variant="caption">{fmtDur(sessionDuration(s))}</Typography>
                  </TableCell>
                  <TableCell align="right">
                    <Typography variant="caption">
                      {fmtCompact(s.tokens_input)} / {fmtCompact(s.tokens_output)}
                    </Typography>
                  </TableCell>
                  <TableCell align="right">
                    <Typography variant="body2" color={Number(s.cost) >= 0.1 ? "error.main" : "text.primary"}>
                      {fmtUsd(s.cost)}
                    </Typography>
                  </TableCell>
                  <TableCell align="right">
                    <Tooltip title="Open session">
                      <IconButton size="small" component="a" href={sessionHref(s.id)} target="_blank" rel="noopener" aria-label="Open session">
                        <OpenInNewIcon fontSize="small" />
                      </IconButton>
                    </Tooltip>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}
      {sessions && (
        <TablePagination
          component="div"
          count={rows.length}
          page={safePage}
          onPageChange={(_e, next) => setPage(next)}
          rowsPerPage={rowsPerPage}
          onRowsPerPageChange={(e) => { setRowsPerPage(Number(e.target.value) || 50); setPage(0); }}
          rowsPerPageOptions={[25, 50, 100, 200]}
          labelRowsPerPage="Sessions per page"
          sx={{ ".MuiTablePagination-toolbar": { minHeight: 52 }, ".MuiTablePagination-select": { minHeight: 44 } }}
        />
      )}
    </Box>
  );
}
