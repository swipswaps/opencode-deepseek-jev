import { useEffect, useRef } from "react";
import { Box } from "@mui/material";
import { useD3 } from "../d3Loader.js";

const ORDER = ["host", "tailnet", "edge", "app", "guard", "agent", "chat_db", "gates"];

function short(text, n = 22) {
  const s = String(text || "");
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

function statusColor(status, theme) {
  if (status === "FAIL") return theme.palette.error.main;
  if (status === "WARN") return theme.palette.warning.main;
  if (status === "PASS") return theme.palette.success.main;
  if (status === "SKIP") return theme.palette.text.disabled;
  return theme.palette.info.main;
}

/**
 * Stable, layer-first D3 diagnostics map. No force simulation, no zoom/pan, no
 * nodes moving under the pointer: each column is a layer and each cell is a
 * check. Hover shows the full why/source card; click opens the evidence drawer.
 */
export default function DiagnosticsMap({ nodes, theme, selectedId, onSelect, onHover, onLeave }) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const { d3 } = useD3();

  useEffect(() => {
    const wrap = wrapRef.current;
    const svgEl = svgRef.current;
    if (!d3 || !wrap || !svgEl) return;
    const checks = (nodes || []).filter((n) => n.role === "check" && n.layer);
    const layers = ORDER.filter((layer) => checks.some((n) => n.layer === layer))
      .concat([...new Set(checks.map((n) => n.layer))].filter((layer) => !ORDER.includes(layer)));
    const rows = {};
    for (const layer of layers) {
      rows[layer] = checks.filter((n) => n.layer === layer)
        .sort((a, b) => String(a.check).localeCompare(String(b.check)));
    }
    const maxRows = Math.max(1, ...layers.map((layer) => rows[layer].length));
    const width = Math.max(900, wrap.clientWidth || 900);
    const colW = Math.max(120, Math.floor(width / Math.max(1, layers.length)));
    const rowH = 36;
    const headerH = 58;
    const height = headerH + maxRows * rowH + 18;

    const svg = d3.select(svgEl);
    svg.selectAll("*").remove();
    svg.attr("viewBox", `0 0 ${colW * layers.length} ${height}`)
      .attr("width", colW * layers.length)
      .attr("height", height)
      .attr("role", "img")
      .attr("aria-label", "Stack diagnostics map: layers are columns, checks are cells");
    const g = svg.append("g");

    layers.forEach((layer, index) => {
      const x = index * colW;
      const layerNode = (nodes || []).find((n) => n.layer === layer && n.role === "layer");
      const status = layerNode?.status || "INFO";
      const color = statusColor(status, theme);
      g.append("rect").attr("x", x + 5).attr("y", 6)
        .attr("width", colW - 10).attr("height", headerH - 14).attr("rx", 6)
        .attr("fill", color).attr("fill-opacity", 0.14)
        .attr("stroke", color).attr("stroke-width", 1);
      g.append("text").attr("x", x + 12).attr("y", 22)
        .attr("font-size", 12).attr("font-weight", 700)
        .attr("fill", theme.palette.text.primary).text(layer);
      g.append("text").attr("x", x + 12).attr("y", 38)
        .attr("font-size", 9.5).attr("fill", theme.palette.text.secondary)
        .text(`${status} · ${rows[layer].length} checks`);

      rows[layer].forEach((node, rowIndex) => {
        const y = headerH + rowIndex * rowH;
        const cellColor = statusColor(node.status, theme);
        const cell = g.append("g")
          .attr("class", "diag-cell")
          .attr("data-id", node.id)
          .attr("data-layer", layer)
          .attr("tabindex", 0)
          .attr("role", "button")
          .attr("aria-label", `${layer} ${node.check} ${node.status}: ${node.value}. ${node.why || ""}`)
          .style("cursor", "pointer");
        cell.append("rect")
          .attr("x", x + 5).attr("y", y).attr("width", colW - 10).attr("height", rowH - 6)
          .attr("rx", 4).attr("fill", cellColor)
          .attr("fill-opacity", node.status === "FAIL" ? 0.24 : 0.13)
          .attr("stroke", node.id === selectedId ? theme.palette.text.primary : cellColor)
          .attr("stroke-width", node.id === selectedId ? 2.5 : 1);
        cell.append("rect").attr("x", x + 5).attr("y", y)
          .attr("width", 3).attr("height", rowH - 6).attr("rx", 1.5)
          .attr("fill", cellColor);
        cell.append("text").attr("x", x + 14).attr("y", y + 14)
          .attr("font-size", 10.5).attr("font-weight", 600)
          .attr("fill", theme.palette.text.primary)
          .text(short(node.check, 20));
        cell.append("text").attr("x", x + 14).attr("y", y + 26)
          .attr("font-size", 9).attr("fill", theme.palette.text.secondary)
          .text(short(node.value, 26));
        cell
          .on("click", () => onSelect(node))
          .on("keydown", (ev) => {
            if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelect(node); }
          })
          .on("pointerenter", (ev) => {
            g.selectAll(".diag-cell").attr("opacity", function dim() {
              return this.getAttribute("data-layer") === layer ? 1 : 0.35;
            });
            onHover(node, ev);
          })
          .on("pointermove", (ev) => onHover(node, ev))
          .on("pointerleave", () => {
            g.selectAll(".diag-cell").attr("opacity", 1);
            onLeave();
          });
      });
    });
  }, [d3, nodes, theme, selectedId, onSelect, onHover, onLeave]);

  return (
    <Box ref={wrapRef} className="diagnostics-map" sx={{ width: "100%", overflowX: "auto", p: 1 }}>
      <svg ref={svgRef} style={{ display: "block" }} />
    </Box>
  );
}
