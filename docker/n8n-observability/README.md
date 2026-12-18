# Internal n8n observability stack (Prometheus + Grafana)

Self-contained, loopback-only stack for the n8n Prometheus metrics endpoint and
the official [n8n-io/n8n-observability](https://github.com/n8n-io/n8n-observability)
Grafana dashboards.

## Security boundary

- n8n is started by the `n8n-metrics` user service with
  `N8N_METRICS=true`, `N8N_PORT=5678`, `N8N_LISTEN_ADDRESS=127.0.0.1`, and
  `N8N_HOST=127.0.0.1`. `/metrics`, `/healthz`, and the editor listen on
  loopback only; the editor is not exposed by the dashboard or Caddy.
- Prometheus listens on `127.0.0.1:19090`; Grafana listens on
  `127.0.0.1:3001` with anonymous **Viewer** access only. Both use Docker host
  networking so they can scrape/query loopback without exposing ports.
- Do not change these bindings to `0.0.0.0` or publish `tcp/5678`, `19090`, or
  `3001` on an untrusted network. `/metrics` can reveal operational details.
- Reach them through an SSH tunnel when working remotely, for example:
  `ssh -L 3001:127.0.0.1:3001 -L 19090:127.0.0.1:19090 owner@10.100.0.24`.

## Run

From the repo root on ws24 (Docker and the local images are already present):

```bash
python3 scripts/maintenance/n8n-observability.py --up
python3 scripts/maintenance/n8n-observability.py --status
# optional cleanup:
# python3 scripts/maintenance/n8n-observability.py --down
```

Direct commands:

```bash
docker compose -f docker/docker-compose.n8n-observability.yml up -d
# n8n metrics service (installed/enabled by --up)
systemctl --user status n8n-metrics.service --no-pager
# loopback-only checks
curl -fsS http://127.0.0.1:5678/healthz
curl -fsS http://127.0.0.1:5678/healthz/readiness
curl -fsS http://127.0.0.1:19090/api/v1/targets
curl -fsS http://127.0.0.1:3001/api/health
```

Expected: `/healthz` and `/healthz/readiness` return `{"status":"ok"}`;
Prometheus target `n8n` is `UP`; Grafana reports `database: ok` and provisions
the n8n dashboards. Read-only Prometheus alert rules in `alerts.yml` are loaded
and visible at `http://127.0.0.1:19090/api/v1/rules` (`N8nMetricsTargetDown`,
`N8nMetricsAbsent`, `N8nEventLoopLagHigh`). No Alertmanager/notification
receiver is configured; alert state is read-only. After editing Prometheus
config/alerts, recreate the container:
`docker compose -f docker/docker-compose.n8n-observability.yml up -d --force-recreate prometheus`.

## Dashboards and version note

`grafana/dashboards/` vendors the JSON dashboards from
`n8n-io/n8n-observability` at commit
`9c70d438a83f040a8cd3a48213d4e0f9f950bc23` (MIT license in `LICENSE.md`).
They were authored against newer n8n metrics (the upstream README references
n8n 2.49). This host runs n8n **1.95.3**, so base metrics such as Node.js
process/event-loop/heap, workflow execution counters/duration, and active
workflow count are available, while newer metrics (DB pool, webhook/form
histograms, workflow info, system tasks, queue/scheduler) may be absent and
their panels will be empty. The dashboards are still provisioned read-only for
the metrics this version exposes; upgrade n8n deliberately before depending on
the newer dashboard panels. Community n8n add-ons were evaluated but not installed: the curated
`n8n-nodes-observability` package adds Prometheus/Loki/Grafana query/metric
push nodes, and `n8n-nodes-local-hardware-monitor` adds local hardware trigger
nodes; both are third-party packages with install/restart/trust/version
implications. The built-in metrics + official dashboards + Prometheus rules are
the default; revisit the community observability node after a deliberate n8n
upgrade and trust review. The canonical docs and sources are in the root
[`README.md`](../../README.md#how-to-use).
