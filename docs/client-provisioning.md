# Fedora mesh/observability client provisioning

## Prepare on the lighthouse (mesh repo)

Mint one bundle per laptop with a unique address in `10.100.0.0/24`.
Existing nodes: `10.100.0.1` lighthouse and `10.100.0.24` ws24. Use `.25`,
`.26`, etc. for the two new laptops.

```bash
sudo ./scripts/mesh.sh onboard laptop-new1 10.100.0.25/24 "agents,telemetry"
sudo ./scripts/mesh.sh onboard laptop-new2 10.100.0.26/24 "agents,telemetry"
```

Copy the bundle and the repo to each laptop (or use the mesh repo's
`join-from` form). Do not paste private keys into chat.

## One-shot on each Fedora laptop

```bash
git clone https://github.com/swipswaps/opencode-deepseek-jev.git
cd opencode-deepseek-jev
sudo python3 scripts/maintenance/provision-fedora-client.py \
  --node-name laptop-new1 --mesh-ip 10.100.0.25 \
  --bundle ~/laptop-new1.tar.gz --wifi-psk-file ~/wifi.psk --dry-run
sudo python3 scripts/maintenance/provision-fedora-client.py \
  --node-name laptop-new1 --mesh-ip 10.100.0.25 \
  --bundle ~/laptop-new1.tar.gz --wifi-psk-file ~/wifi.psk
```

The tool is idempotent: package baseline install plus targeted networking
updates (`NetworkManager`, `network-manager-applet`, `libnma`, `p11-kit`,
`p11-kit-trust`, `opensc`, `pcsc-lite`), optional dual-radio Wi-Fi profiles,
`mesh.sh join`, user `net-live.service` + `host-autoheal.timer` installation,
then verification (`nebula` active, `nebula0` has the requested IP, pings to
`10.100.0.1` and `10.100.0.24`, user timers active).

Options: `--skip-wifi` (Ethernet/already connected), `--skip-mesh` (only
packages/Wi-Fi/agents), `--skip-packages`, `--skip-agents`, `--owner USER`.

## Notes

- `mesh.sh` is provided by the sibling `proxmox-dual-plane-mesh` repo; pass
  `--mesh-dir /path/to/proxmox-dual-plane-mesh` if it is not beside this repo.
- Wi-Fi PSK is read from a root-readable file and never printed; create profiles
  `belkin2-<iface>` with 2.4 GHz band and power save disabled.
- `host-autoheal.py` skips units that are not installed on the client and
  restarts installed failed units with a 3/10 min limit and 15 min circuit
  breaker.
