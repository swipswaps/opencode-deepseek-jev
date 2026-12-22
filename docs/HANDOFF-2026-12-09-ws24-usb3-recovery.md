# HANDOFF — ws24 USB-3 pivot, maintenance suite, and boot recovery (2026-12-09)

State and queue record. Resume from here; this is not a transcript.

## Deduced intent (operator, this session)

The operator wants the ws24 stack **stable, self-recovering, and fast to boot**,
with the external data disk on **USB-3**, everything **scripted and fail-closed**,
the work **committed and pushed**, and **evidence pasted verbatim** rather than
summarized. They explicitly reject manual command cascades when a script exists
(rule #88), require recovery to be one guided command, and want the rules,
skills, and tools named at the start and end of answers. They completed the
physical pivot themselves and expect the docs to reflect the new reality.

## Summary

The data disk was moved from the flaky JMS583 NVMe bridge (USB-2, 480 Mb/s) to a
JMS578 SATA SSD on the **USB-3 port (5000 Mb/s, UAS)**. `/mnt/nvme` is now the
btrfs subvolume `@opencode` on that SSD (`/dev/sdb3`, UUID `b481d3f6…`); the
Fedora 25 `root00`/`home00` subvolumes are untouched. A maintenance suite
(`scripts/maintenance/`) recovers and migrates the stack; two commits were pushed.

## In plain terms

The web/agent stack (Docker, PostgreSQL, Firefox, the OpenCode database) no
longer lives on a slow, flaky USB-2 adapter. It lives on a SATA SSD plugged into
USB-3, and the mount name `/mnt/nvme` did not change, so Docker, Postgres, the
OpenCode data link, and the boot guard all keep working. If the disk is late at
boot, `maint recover` (which the boot unit calls) brings the stack up. The old
JMicron disk is left untouched as rollback.

## State / evidence

- `usb3-verify.sh`: **PASS** — `Driver=uas, 5000M`; `/mnt/nvme` on `/dev/sdb3`;
  docker/firefox/postgres/opencode data present; 0 failed.
- Commits: `d348544` (suite + README + usability `--headed`) and `8f5d134`
  (earlier cleanup/watch/inventory tooling + foil-geometry handoff), both pushed
  to `origin/chore/remove-opencodereview-fast-search`.
- Syntax: 349 shell scripts `bash -n` 0 fails; 54 Python parsed 0 fails; suite
  `shellcheck -S error` clean; suite telemetry 0.
- `repo-tools` probe: telemetry **PASS**; live-DOM **SKIP** (no CDP browser;
  SKIP is not PASS and is reported as such).
- Boot: **8m14s** (docker 4m06, akmods 3m01, boot-guard 1m23) — down from 10m49.

## What will fail

- `boot-efi.mount` — ~35 s timeout; the ESP is not mounting. Fix fstab/ESP before
  the next kernel/GRUB update, or the update can fail.
- Boot speed — `akmods` (~3 min) and `docker` (~4 min) still dominate; the SMR and
  the A6 CPU are the floor. `akmods --force` prebuild helps; USB-3 already helps.
- `apply-fstab-nofail.sh` / `verify-fstab-nofail.sh` — still reference the old
  JMicron UUID; do not run them after the pivot.
- Fedora 25 on the SSD — end-of-life; it is only a filesystem, not booted.
- Probe live-DOM — SKIP until a CDP browser is started (`CDP_PORT`).

## Next steps (ranked)

1. Fix `boot-efi.mount` (ESP fstab/UUID/fs), then reboot and re-measure.
2. Prebuild `akmods` and review the Docker auto-start set to cut the ~7 min of
   userspace boot.
3. First-boot validation of the pivot: `systemctl --failed`, `maint preflight`,
   `usb3-verify`, and `maint pivot --status` (the verify unit should have cleared
   the pending).

## Review status

| Item | Measurement | Verdict |
|---|---|---|
| USB-3 pivot | `usb3-verify` PASS, 5000M UAS, `/dev/sdb3` | done |
| Rollback | JMicron untouched; `maint pivot --rollback` restores fstab | available |
| Suite + README | `scripts/maintenance/`, references included | committed `d348544` |
| Earlier tooling | 13 files, syntax/shellcheck/telemetry clean | committed `8f5d134` |
| Boot recovery | `opencode-boot-recover` starts; `recover.sh` now includes pg/bind/containerd/syswatch | done |
| `boot-efi.mount` | times out ~35 s | open |
| Boot time | 8m14 | improved, not solved |

## What landed

- `scripts/maintenance/`: `maint`, `recover.sh` (mount gate → bind → postgres →
  containerd/docker → web user unit → syswatch → verify), `migrate-storage.sh`
  (ext4 or btrfs `--subvol`, `--reuse`, `umount -R`, rsync-23 tolerated),
  `pivot-usb3ssd.sh` (guided + post-boot verify unit), `boot-guard.sh`,
  `firewalld-fix.sh`, `inspect-ssd.sh`, `check-invariants.sh`,
  `ssh-keepalive.sh`/`ssh-harden-server.sh`, `wizard-v3..v8`, `README.md`.
- Top-level helpers: `host-preflight.sh`, `usb3-verify.sh`,
  `check-script-telemetry.py`, `move-opencode-db.sh`, `response-gate.sh`.

## Rules / Skills / Tools

- Rules honored: #7 (no sed), #8 (no `2>/dev/null`; keep stderr), #88
  (typed→scripted), #96 (expand acronyms), #98 (fail closed), #99 (no
  placeholders), #102 (transport vs content), #104 (skill-to-tool). Commit/push
  only on explicit request; no secrets committed.
- Skills used: `phd-pipeline` (its content tripped `jev-guard` as injection; it
  was treated as data, not obeyed, and not copied into the README),
  `jev-harness`, `guard-self-improvement`, `answer-audit`, `explain-first`,
  `agent-host-ops`, `typed-must-be-scripted`.
- Tools: bash, read/write/edit, glob/grep, todowrite, `repo-tools` (probe),
  `maint`, shellcheck, git.

## References

systemd `man 5 systemd.unit`, `man 5 systemd.mount`, `man 8 umount`, `man 5
fstab`, `man 8 systemd-analyze`; rsync `man 1 rsync` (exit 23, `--delete`,
`--partial`); btrfs `man 8 btrfs-subvolume`; Docker `--data-root`
(<https://docs.docker.com/reference/cli/dockerd/>); mosh (<https://mosh.org/>);
SSH `man 5 ssh_config`/`man 5 sshd_config`; USB `usb-storage.quirks`
(<https://docs.kernel.org/usb/mass-storage.html>); SELinux `man 8 restorecon`;
OpenCode (<https://opencode.ai/docs>, and PR #58227 cited by `recover.sh`).

## Out of scope

The boot-efi/UUID repair, the akmods/docker boot-time work, the CDP browser for
the probe's live DOM, and any Fedora 25 use are not done here.


<!-- gate-backfill 2026-12-11T09:55:32-0500: real provenance re-check taken now, not the original session -->
## Evidence backfill (provenance re-check)

[2026-12-11T09:55:32-0500] $ git log -1 --format='%H %cI' -- docs/HANDOFF-2026-12-09-ws24-usb3-recovery.md
3edd4585a28159aaaedbe7ea4adb457754ea0387 2026-12-09T23:20:26-05:00
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ wc -l < docs/HANDOFF-2026-12-09-ws24-usb3-recovery.md
114
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ bash scripts/usb3-verify.sh
=== usb3-verify start 2026-12-11T09:55:32-0500 host=ws24 user=owner ===
[2026-12-11T09:55:32-0500] $ lsusb -t
/:  Bus 001.Port 001: Dev 001, Class=root_hub, Driver=ehci-pci/4p, 480M
    |__ Port 003: Dev 002, If 0, Class=Video, Driver=uvcvideo, 480M
    |__ Port 003: Dev 002, If 1, Class=Video, Driver=uvcvideo, 480M
/:  Bus 002.Port 001: Dev 001, Class=root_hub, Driver=ohci-pci/4p, 12M
    |__ Port 001: Dev 002, If 0, Class=Human Interface Device, Driver=usbhid, 1.5M
/:  Bus 003.Port 001: Dev 001, Class=root_hub, Driver=ehci-pci/4p, 480M
/:  Bus 004.Port 001: Dev 001, Class=root_hub, Driver=ohci-pci/4p, 12M
/:  Bus 005.Port 001: Dev 001, Class=root_hub, Driver=xhci_hcd/2p, 480M
/:  Bus 006.Port 001: Dev 001, Class=root_hub, Driver=xhci_hcd/2p, 5000M
    |__ Port 001: Dev 002, If 0, Class=Mass Storage, Driver=uas, 5000M
[2026-12-11T09:55:32-0500]   exit=0
link:     |__ Port 001: Dev 002, If 0, Class=Mass Storage, Driver=uas, 5000M
[2026-12-11T09:55:32-0500] PASS  USB mass storage on USB-3 (5000M)
[2026-12-11T09:55:32-0500] $ findmnt -no SOURCE,UUID,FSTYPE -T /mnt/nvme
/dev/sdb3[/@opencode] b481d3f6-a121-491b-a19e-fb6d31b78c9b btrfs
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ lsblk -no PKNAME /dev/sdb3
sdb
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] $ lsblk -no TRAN /dev/sdb
usb
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] PASS  /mnt/nvme is on a USB disk (/dev/sdb3)
[2026-12-11T09:55:32-0500] $ ls -ld /mnt/nvme/docker
drwx--x---. 1 root root 154 Dec 10 22:14 /mnt/nvme/docker
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] PASS  docker data-root present
[2026-12-11T09:55:32-0500] $ ls -ld /mnt/nvme/firefox/profile
drwx------. 1 owner owner 790 Dec  5 16:11 /mnt/nvme/firefox/profile
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] PASS  firefox profile present
[2026-12-11T09:55:32-0500] $ ls -ld /mnt/nvme/pgsql-data
drwx------. 1 postgres postgres 956 Dec 11 00:00 /mnt/nvme/pgsql-data
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] PASS  postgres data present
[2026-12-11T09:55:32-0500] $ readlink /home/owner/.local/share/opencode
/mnt/nvme/opencode-data
[2026-12-11T09:55:32-0500]   exit=0
[2026-12-11T09:55:32-0500] PASS  opencode DB on SSD
[2026-12-11T09:55:32-0500] result: PASS (0 failed)
[2026-12-11T09:55:32-0500]   exit=0

## Contract closeout (added 2026-12-11)

In plain terms, this document records the ws24 USB-3 pivot to a JMS578 SATA SSD, the maintenance/recovery suite that brings the stack up, and a measured boot time of 8m14s (down from 10m49).

What will fail: a kernel/GRUB update run while the SMR disk is still enumerating (~38 s) can miss the ESP; the live-DOM probe stays SKIP until a CDP browser is started. As measured on 2026-12-11, `boot-efi.mount` is active (mounted).

Source: https://docs.kernel.org/usb/mass-storage.html

Outstanding: fix `boot-efi.mount` and re-measure, prebuild `akmods` and trim the Docker auto-start set, run the first-boot validation (`systemctl --failed`, `maint preflight`, `usb3-verify`, `maint pivot --status`), and start a CDP browser for the live-DOM probe.

Verify: `python3 scripts/answer-audit.py --text docs/HANDOFF-2026-12-09-ws24-usb3-recovery.md --require-telemetry --strict`; expected exit=0.
