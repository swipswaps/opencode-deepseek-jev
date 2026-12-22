# Security audit — 2026-12-15

## Scope

Tracked repository files (776 at audit start), onboarding scripts
(`scripts/onboard-client.py`, `scripts/maintenance/device_transfer.py`,
`fedora_mesh.py`, `provision-fedora-client.py`, `host-autoheal.py`,
`device-manager.py`), container build files, `.gitignore`, and bundle/key
handling in the mesh onboarding flow.

## Findings and fixes

1. **Wi-Fi PSK echoed by provisioner logging.** `provision-fedora-client.py`
   `run()` printed full argv, which included `wifi-sec.psk` on the nmcli
   command line. Fixed by redacting the value after `wifi-sec.psk` in logs.
2. **Shell interpolation of bundle `NODE_NAME`.** Cleanup/remote commands
   used `NODE_NAME` from `offer.env` inside shell/Python snippets. Added strict
   node-name validation in `cleanup_artifacts()` and `fedora_mesh.join_bundle()`;
   offer fields (`NODE_IP`, lighthouse addresses) are validated before writing
   Nebula configuration.
3. **SSH argument injection through target/user inputs.** Added target/user
   validation (`valid_target`, `valid_user`, `validate_ssh_target`) and reject
   leading-dash SSH targets before invoking ssh/scp.
4. **World-writable container home/config directories.** `docker/Dockerfile`
   chmodded `/home/node`, `.config`, and `.cache` to `777`. Changed to `0755`
   for `/home/node`, ownership `node:node`, and `go-w` on `.config`/`.cache`.
5. **Private-key cleanup was manual.** Onboarding now performs scripted secure
   wipe of local bundles, Lighthouse offers/b64, and remote temp copies after
   verified join (unless `--keep-bundle`), and exposes `--cleanup-bundle` /
   `--cleanup-node`.

## Checks performed

- Zero tracked private-key markers, AWS keys, GitHub tokens, or OpenAI-style
  keys in non-doc tracked files (`776` tracked files scanned at start).
- Zero sensitive tracked filenames (`.env*`, `*.pem`, `*.key`, `*.p12`,
  `*.pfx`); `.gitignore` covers `.env`, `.env.local`, backup env files,
  `docker/certs/*`, `data/observability/`, `logs/`, and `__pycache__/`.
- No world-writable tracked file modes (`100666`/`100777`).
- Existing `pipe-to-shell` and `chmod 777` examples in historical
  `scripts/archive/`, docs, and guard detection tests are not active
  onboarding/library code; active Docker build was fixed above.

## Remaining recommendations

- Keep bundle private keys off shared storage; transfer over SSH/USB and rely
  on the script's wipe on verified join.
- Treat `docker/certs/ca.key` and `/etc/nebula/ca.key` as host-only secrets
  (already ignored/not tracked); never copy them into the provisioning kit
  (only the public `ca.crt` is included).
- Re-run this scan when adding new scripts; use `scripts/onboard-client.py
  --cleanup-node` rather than ad-hoc key deletion.
