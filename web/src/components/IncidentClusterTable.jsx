import { useMemo, useRef } from "react";
import {
  Box,
  Button,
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
import {
  flexRender,
  getCoreRowModel,
  useReactTable,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import { dateStr, fmtInt } from "../lib.js";

const ROW_HEIGHT = 72;

function shortText(text, n = 150) {
  const s = String(text || "");
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

function download(filename, text, type = "application/json") {
  try {
    const blob = new Blob([text], { type });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch {
    /* download unavailable */
  }
}

export default function IncidentClusterTable({
  rows,
  total,
  facets,
  state,
  onPatch,
  selectedId,
  onSelect,
  selectedNode,
  onClearNode,
}) {
  const scrollRef = useRef(null);
  const columns = useMemo(() => [
    {
      id: "count",
      accessorKey: "count",
      header: "Hits",
      size: 76,
      cell: ({ row }) => (
        <Chip
          size="small"
          color={row.original.severity === "error" ? "error" : "warning"}
          variant="outlined"
          label={`${fmtInt(row.original.count)}×`}
          sx={{ height: 20, fontSize: 11 }}
        />
      ),
    },
    {
      id: "severity",
      accessorKey: "severity",
      header: "Severity",
      size: 92,
      cell: ({ row }) => (
        <Typography variant="caption" color="text.secondary">
          {row.original.severity || "?"}
          {row.original.noise ? " · noise" : ""}
        </Typography>
      ),
    },
    {
      id: "signature",
      accessorKey: "signature",
      header: "Signature",
      cell: ({ row }) => (
        <Box sx={{ minWidth: 0 }}>
          <Typography
            variant="body2"
            sx={{
              fontFamily: "monospace",
              fontSize: 12,
              lineHeight: 1.25,
              display: "-webkit-box",
              WebkitLineClamp: 2,
              WebkitBoxOrient: "vertical",
              overflow: "hidden",
            }}
          >
            {shortText(row.original.signature, 150)}
          </Typography>
          <Typography variant="caption" color="text.secondary" component="div" noWrap>
            {row.original.entities?.length ? `entities: ${row.original.entities.join(", ")}` : "entities: none"}
          </Typography>
        </Box>
      ),
    },
    {
      id: "last_seen",
      accessorFn: (row) => Date.parse(row.last_seen || "") || 0,
      header: "Last seen",
      size: 150,
      cell: ({ row }) => (
        <Typography variant="caption" color="text.secondary">
          {dateStr(Date.parse(row.original.last_seen))}
        </Typography>
      ),
    },
    {
      id: "top_fix",
      accessorFn: (row) => row.solutions?.[0]?.title || "",
      header: "Top fix",
      size: 190,
      cell: ({ row }) => {
        const sol = row.original.solutions?.[0];
        if (!sol) return <Typography variant="caption" color="text.secondary">no matched fix</Typography>;
        return (
          <Stack spacing={0.25} sx={{ minWidth: 0 }}>
            <Chip
              size="small"
              color={sol.verified ? "success" : "warning"}
              variant="outlined"
              label={sol.verified ? "verified" : "proposed"}
              sx={{ height: 18, fontSize: 10, alignSelf: "flex-start" }}
            />
            <Typography variant="caption" noWrap>{shortText(sol.title, 42)}</Typography>
          </Stack>
        );
      },
    },
  ], []);

  const sorting = useMemo(() => {
    if (!state.sort || state.sort === "count" && state.dir === "desc" && !state._sortTouched) {
      return state.sort ? [{ id: state.sort, desc: state.dir !== "asc" }] : [];
    }
    return [{ id: state.sort, desc: state.dir !== "asc" }];
  }, [state.sort, state.dir, state._sortTouched]);

  const table = useReactTable({
    data: rows,
    columns,
    getCoreRowModel: getCoreRowModel(),
    manualSorting: true,
    manualFiltering: true,
    state: { sorting },
    onSortingChange: (updater) => {
      const next = typeof updater === "function" ? updater(sorting) : updater;
      const first = next && next[0];
      onPatch({
        sort: first ? first.id : "count",
        dir: first ? (first.desc ? "desc" : "asc") : "desc",
        _sortTouched: true,
      });
    },
  });

  const tableRows = table.getRowModel().rows;
  const rowVirtualizer = useVirtualizer({
    count: tableRows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 10,
  });
  const virtualRows = rowVirtualizer.getVirtualItems();
  const padTop = virtualRows.length ? virtualRows[0].start : 0;
  const padBottom = virtualRows.length
    ? rowVirtualizer.getTotalSize() - virtualRows[virtualRows.length - 1].end
    : 0;

  const exportRows = () => download("incident-clusters.json", JSON.stringify(rows, null, 2));

  return (
    <Card variant="outlined">
      <CardContent>
        <Stack direction={{ xs: "column", md: "row" }} spacing={1} alignItems={{ xs: "stretch", md: "center" }} sx={{ mb: 1 }}>
          <TextField
            size="small"
            type="search"
            fullWidth
            label="Search error signature, entity, or fix"
            placeholder="e.g. docker, btrfs, sdb, wifi, remount"
            value={state.q}
            onChange={(e) => onPatch({ q: e.target.value })}
            slotProps={{
              htmlInput: { "aria-label": "Search error signature, entity, or fix" },
            }}
          />
          <FormControlLabel
            control={<Checkbox size="small" checked={state.noise} onChange={(e) => onPatch({ noise: e.target.checked })} />}
            label={<Typography variant="caption">Show benign/noise</Typography>}
          />
        </Stack>

        <Stack direction="row" spacing={0.75} useFlexGap sx={{ mb: 1, flexWrap: "wrap", alignItems: "center" }}>
          <Chip size="small" variant="outlined" label={`${fmtInt(rows.length)} of ${fmtInt(total)} clusters`} />
          {[["all", "All"], ["error", "Error"], ["warning", "Warning"]].map(([value, label]) => (
            <Chip
              key={value}
              size="small"
              clickable
              color={state.sev === value ? "primary" : "default"}
              variant={state.sev === value ? "filled" : "outlined"}
              aria-pressed={state.sev === value}
              label={`${label}${value !== "all" && facets?.severity?.[value] != null ? ` (${fmtInt(facets.severity[value])})` : ""}`}
              onClick={() => onPatch({ sev: value })}
              sx={{ minHeight: 44 }}
            />
          ))}
          {selectedNode && (
            <Chip size="small" color="info" label={`entity: ${selectedNode}`} onDelete={onClearNode} />
          )}
          <Button size="small" variant="text" onClick={exportRows} sx={{ minHeight: 44 }}>
            Export JSON
          </Button>
        </Stack>

        {rows.length === 0 ? (
          <Typography variant="body2" color="text.secondary">No matching clusters.</Typography>
        ) : (
          <TableContainer
            ref={scrollRef}
            sx={{ maxHeight: 470, overflow: "auto", border: "1px solid", borderColor: "divider", borderRadius: 1 }}
          >
            <Table size="small" aria-label="Incident clusters" aria-rowcount={tableRows.length} sx={{ tableLayout: "fixed" }}>
              <TableHead>
                {table.getHeaderGroups().map((hg) => (
                  <TableRow key={hg.id}>
                    {hg.headers.map((header) => {
                      const sortable = ["count", "severity", "signature", "last_seen"].includes(header.id);
                      const active = sorting[0]?.id === header.id;
                      const sortValue = active ? (sorting[0].desc ? "descending" : "ascending") : "none";
                      return (
                        <TableCell
                          key={header.id}
                          aria-sort={sortable ? sortValue : undefined}
                          sx={{ width: header.getSize(), bgcolor: "background.paper", position: "sticky", top: 0, zIndex: 1 }}
                        >
                          {sortable ? (
                            <Button
                              size="small"
                              variant="text"
                              onClick={() => header.column.toggleSorting(header.column.getIsSorted() === "desc")}
                              aria-label={`Sort by ${header.column.id}`}
                              sx={{ minHeight: 44, px: 0.5, justifyContent: "flex-start" }}
                            >
                              {flexRender(header.column.columnDef.header, header.getContext())}
                              {active ? (sorting[0].desc ? " ↓" : " ↑") : ""}
                            </Button>
                          ) : (
                            flexRender(header.column.columnDef.header, header.getContext())
                          )}
                        </TableCell>
                      );
                    })}
                  </TableRow>
                ))}
              </TableHead>
              <TableBody>
                {padTop > 0 && (
                  <TableRow aria-hidden="true"><TableCell colSpan={columns.length} sx={{ p: 0, border: 0, height: padTop }} /></TableRow>
                )}
                {virtualRows.map((virtualRow) => {
                  const row = tableRows[virtualRow.index];
                  if (!row) return null;
                  const cluster = row.original;
                  const selected = cluster.signature_hash === selectedId;
                  return (
                    <TableRow
                      key={row.id}
                      hover
                      selected={selected}
                      tabIndex={0}
                      aria-selected={selected}
                      aria-rowindex={virtualRow.index + 1}
                      onClick={() => onSelect(cluster.signature_hash)}
                      onKeyDown={(ev) => {
                        if (ev.key === "Enter" || ev.key === " ") {
                          ev.preventDefault();
                          onSelect(cluster.signature_hash);
                        }
                      }}
                      sx={{ height: ROW_HEIGHT, cursor: "pointer", "& .MuiTableCell-root": { py: 0.75, overflow: "hidden" } }}
                    >
                      {row.getVisibleCells().map((cell) => (
                        <TableCell key={cell.id}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</TableCell>
                      ))}
                    </TableRow>
                  );
                })}
                {padBottom > 0 && (
                  <TableRow aria-hidden="true"><TableCell colSpan={columns.length} sx={{ p: 0, border: 0, height: padBottom }} /></TableRow>
                )}
              </TableBody>
            </Table>
          </TableContainer>
        )}
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.75 }}>
          Virtualised grid: only visible rows are mounted. Click a row (or focus + Enter) to inspect the signature and fixes.
        </Typography>
      </CardContent>
    </Card>
  );
}
