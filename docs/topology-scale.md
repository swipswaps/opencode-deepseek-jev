# Topology scale plan

## Current decision

- **Now:** single-host view only. The Network hero reads one host's `live.json` and
  `syswatch.db`, showing host → radios → access point → gateway → mesh target.
- **Target envelope from the user:** 100+ nodes and 32+ radios across the fleet.
  No multi-node ingestion or shared graph is implemented yet; this file records the
  contract to use when that work starts.

## Scale trigger

Move from the single-host React SVG + D3 transform map when any of these is true:

- more than one host needs to appear in the same view;
- a host has more than ~8 radios or the map exceeds ~20 visible nodes;
- users need search, cluster collapse/expand, path tracing, or multi-hop mesh links.

## Proposed data contract

Agents on each host publish observations with a stable identity:

- `nodes(id, hostname, role, site, labels, last_seen)`
- `radios(permanent_mac, node_id, iface, driver, kind, state, last_seen)`
- `links(id, source_type, source_id, target_type, target_id, kind, state, metric, rtt_ms, signal_dbm, updated_at)`
- `mesh_peers(node_id, target, port, method, up, rtt_ms, fallback, checked_at)`
- `service_checks(node_id, unit, scope, ok, detail, action, checked_at)`

Writers should be local agents (the existing `net-live.py` + `host-autoheal.py`
pattern), not dashboard browser requests. The dashboard API should return
aggregated snapshots (`/api/topology`) with counts and last-seen timestamps so one
unreachable node cannot block the page.

## Renderer path

| Envelope | Renderer | Interaction strategy |
|---|---|---|
| ≤10 nodes, single host | Current React SVG + D3 zoom | Hover/click/zoom/detail panel |
| 11–100 nodes | React Flow or ELK-layered graph | cluster/expand, search, filters, minimap, lazy detail |
| 100+ nodes / 32+ radios | Sigma.js + Graphology (WebGL) or Canvas edge-bundled view | server-side aggregation, viewport culling, metric aggregation, search-to-node |

For 100+ nodes, never send every sample to the browser: return node/edge status
summaries plus bounded recent events; fetch per-node details on selection. Keep
the existing URL/hash state and accessible fallback list for keyboard/screen-reader
users.

## Hardening

- Each node runs bounded probes (ICMP with TCP fallback) and records probe method,
  fallback reason, timestamps, and freshness.
- Host self-heal stays local and allowlisted; the dashboard queues requests rather
  than executing arbitrary commands.
- Rate-limit restarts with a persisted circuit breaker; surface degraded checks
  separately from healthy ones.
