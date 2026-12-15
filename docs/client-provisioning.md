# Fedora mesh/observability client provisioning

## One command in this clone

The onboarding/minting/joining logic lives in this repo now; no separate
`proxmox-dual-plane-mesh` clone is required.

On ws24 or the Lighthouse (starts on the host with the clone):

```bash
cd ~/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo
sudo ./scripts/onboard-client.py
```

The wizard shows known/reserved mesh addresses (`10.100.0.1` lighthouse,
`10.100.0.24` ws24), suggests the next free address (`.25`, `.26`, ...), asks
for node name/groups, mints the signed bundle (locally on the Lighthouse or
via SSH to `10.100.0.1`), copies it to the invoking user's home with mode
`0600`, then offers to **find the laptop on the LAN and provision it
automatically**:

- scans local LAN neighbors plus port 22 (SSH) and lists reachable devices;
- lets you choose a numbered device or enter its IP/hostname;
- copies your SSH key with `ssh-copy-id` when needed (prompts for the laptop password once);
- transfers the bundle, `/usr/local/bin/nebula`, and the provisioning kit over SCP;
- extracts the kit persistently to `/opt/opencode-deepseek-jev` and runs `provision-fedora-client.py` remotely over SSH with sudo (prompts on the laptop if needed);
- verifies ping and SSH over the new mesh IP.

To provision an already-minted bundle later (for example `Darkhouse`):

```bash
sudo ./scripts/onboard-client.py --provision-bundle /home/owner/Darkhouse.tar.gz
```

On a new Fedora laptop after cloning this repo:

```bash
git clone https://github.com/swipswaps/opencode-deepseek-jev.git
cd opencode-deepseek-jev
sudo ./scripts/onboard-client.py
# choose "2) Join and provision this laptop from an existing bundle"
```

The wizard finds the bundle offer, shows its node/IP, asks for the Wi-Fi PSK
file (or skips Wi-Fi when already connected), then runs the one-shot
provisioner: targeted package updates, optional dual-radio Wi-Fi profiles,
self-contained Nebula join (no mesh repo), user `net-live.service` and
`host-autoheal.timer`, and verification (`nebula0`, ping lighthouse/ws24).

Non-interactive automation remains available:

```bash
sudo ./scripts/onboard-client.py --role lighthouse \
  --node-name laptop-new1 --mesh-ip 10.100.0.25 --groups agents,telemetry
sudo ./scripts/onboard-client.py --role client \
  --bundle ~/laptop-new1.tar.gz --wifi-psk-file ~/wifi.psk
```

The underlying `provision-fedora-client.py` flags remain available for
scripted use (`--skip-wifi`, `--skip-mesh`, `--skip-packages`, `--skip-agents`,
`--owner USER`).

## Notes

- Wi-Fi PSK is read from a root-readable file and never printed; profiles are
  `belkin2-<iface>` with 2.4 GHz band and power save disabled.
- New clients receive `device-manager.py` with a generic `--host client` policy
  so all detected onboard/USB radios are managed; provisioning also detects
  unbound Broadcom PCI Wi-Fi controllers and installs `akmod-wl` when available.
- For an existing client:
  `sudo ./scripts/onboard-client.py --repair-client --target 10.100.0.25 --ssh-user owner`
  installs the Broadcom `wl` driver, detects if a reboot is required, prompts
  and executes the reboot itself, waits for SSH to return, refreshes
  `/opt/opencode-deepseek-jev`, reinstalls agents including device-manager,
  and verifies both Wi-Fi radios — no manual reboot/rerun commands.
- Bundles contain the private host key: keep mode `0600`, transfer securely.
  Successful provisioning automatically wipes the local bundle, Lighthouse
  offer/b64, and remote `/tmp/opencode-onboard-*` copies unless
  `--keep-bundle` is passed. Manual cleanup is also scripted:
  `sudo ./scripts/onboard-client.py --cleanup-bundle /path/to/bundle.tar.gz`.
  If the local bundle is already gone but a Lighthouse offer remains, use
  `sudo ./scripts/onboard-client.py --cleanup-node <name> --mesh-ip <ip> --target <ip>`.
- `host-autoheal.py` skips units that are not installed on the client and
  restarts installed failed units with a 3/10 min limit and 15 min circuit
  breaker.
