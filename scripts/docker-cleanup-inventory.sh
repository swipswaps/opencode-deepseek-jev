#!/usr/bin/env bash
# docker-cleanup-inventory.sh — read-only inventory of reclaimable Docker state,
# classified into a decision tree + selectable candidates, written as JSON for
# the :5099 cleanup panel. Does not delete anything.
set -u

SELF_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO="$(cd "$SELF_DIR/.." && pwd)"
OUT="${CLEANUP_JSON:-$REPO/data/observability/docker-cleanup.json}"
TMP="$(mktemp -d)"
cleanup() { rm -f "$TMP/df" "$TMP/images" "$TMP/ps" "$TMP/used" "$TMP/vols"; rmdir "$TMP" 2>&1 || true; }
trap cleanup EXIT

command -v docker >/dev/null || { printf 'no docker\n' >&2; exit 1; }
mkdir -p "$(dirname "$OUT")" || exit 1

docker system df --format '{{.Type}}|{{.TotalCount}}|{{.Active}}|{{.Size}}|{{.Reclaimable}}' > "$TMP/df" || exit 1
docker images --format '{{.ID}}|{{.Repository}}:{{.Tag}}|{{.Size}}|{{.CreatedAt}}' > "$TMP/images" || exit 1
docker ps -a --format '{{.ID}}|{{.Names}}|{{.Status}}|{{.Image}}' > "$TMP/ps" || exit 1
docker inspect -f '{{.Image}}' $(docker ps -aq) > "$TMP/used" 2>&1 || true
docker volume ls -qf dangling=true > "$TMP/vols" 2>&1 || true

python3 - "$TMP" "$OUT" "$(hostname)" "$(date -Iseconds)" <<'PY'
import sys, os, json, re
from datetime import datetime, timezone

tmp, out, host, now = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]

def rd(name):
    p = os.path.join(tmp, name)
    try:
        return open(p, encoding="utf-8", errors="replace").read().splitlines()
    except FileNotFoundError:
        return []

def size_bytes(s):
    m = re.match(r"\s*([0-9.]+)\s*([kKMGTP]?B?)", s or "")
    if not m:
        return 0
    v = float(m.group(1)); u = m.group(2).upper()
    mult = {"B":1,"KB":1e3,"MB":1e6,"GB":1e9,"TB":1e12,"":1,"K":1e3,"M":1e6,"G":1e9,"T":1e12}.get(u, 1)
    return int(v * mult)

df = {}
for line in rd("df"):
    parts = line.split("|")
    if len(parts) >= 5:
        df[parts[0].strip()] = {
            "total": parts[1].strip(), "active": parts[2].strip(),
            "size": parts[3].strip(), "reclaimable": parts[4].strip(),
        }

used = set()
for line in rd("used"):
    line = line.strip()
    if line.startswith("sha256:"):
        used.add(line[7:19])

def parse_created(s):
    s = (s or "").strip()
    for tz in (" EST", " EDT", " UTC", " CST", " CDT"):
        if s.endswith(tz):
            s = s[: -len(tz)]
            break
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S %z").astimezone(timezone.utc)
    except Exception:
        return None

now_dt = datetime.fromisoformat(now)
images = []
for line in rd("images"):
    parts = line.split("|")
    if len(parts) < 4:
        continue
    iid, ref, size, created = parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip()
    dangling = ref.startswith("<none>")
    in_use = iid in used
    if in_use:
        decision, category = "KEEP", None
    elif dangling:
        decision, category = "PRUNE (dangling)", "dangling"
    else:
        decision, category = "PRUNE (unused; re-pullable)", "unused"
    cdt = parse_created(created)
    age_h = round((now_dt - cdt).total_seconds() / 3600, 1) if cdt else None
    images.append({
        "kind": "image", "id": iid, "ref": ref, "size": size,
        "size_bytes": size_bytes(size), "created": created,
        "created_epoch": int(cdt.timestamp()) if cdt else 0,
        "age_hours": age_h, "dangling": dangling, "in_use": in_use,
        "decision": decision, "category": category,
    })

stopped = []
for line in rd("ps"):
    parts = line.split("|")
    if len(parts) < 4:
        continue
    cid, name, status, image = parts[0], parts[1], parts[2], parts[3]
    low = status.lower()
    if low.startswith(("exited", "created", "dead")):
        stopped.append({"kind": "container", "id": cid, "name": name, "status": status, "image": image,
                        "decision": "PRUNE (stopped)", "category": "stopped"})

vols = [v.strip() for v in rd("vols") if v.strip()]

bc = df.get("Build Cache", {})
decision_tree = [
    {"id": "dangling", "condition": "image has no tag (<none>) and is not used by any container",
     "action": "docker image prune -f", "reclaim": df.get("Images", {}).get("reclaimable", ""),
     "risk": "low", "recoverable": "no (already untagged)"},
    {"id": "unused", "condition": "image is tagged but no container references it",
     "action": "docker image prune -a -f", "reclaim": df.get("Images", {}).get("size", ""),
     "risk": "medium", "recoverable": "yes if tagged (re-pull from manifest)"},
    {"id": "buildcache", "condition": "builder cache not used by a running build",
     "action": "docker builder prune -f --filter until=24h", "reclaim": bc.get("reclaimable", ""),
     "risk": "low", "recoverable": "no (rebuild)"},
    {"id": "stopped", "condition": "container state is exited/created/dead",
     "action": "docker container prune -f", "reclaim": df.get("Containers", {}).get("reclaimable", ""),
     "risk": "low", "recoverable": "no (recreate from compose)"},
    {"id": "volumes", "condition": "named/anonymous volume not attached to any container",
     "action": "docker volume prune -f", "reclaim": df.get("Local Volumes", {}).get("reclaimable", ""),
     "risk": "high", "recoverable": "no (data loss possible)"},
]

doc = {
    "generated": now, "host": host,
    "summary": {
        "images": df.get("Images", {}), "containers": df.get("Containers", {}),
        "volumes": df.get("Local Volumes", {}), "buildcache": bc,
        "dangling_images": sum(1 for i in images if i["dangling"]),
        "unused_images": sum(1 for i in images if (not i["in_use"] and not i["dangling"])),
        "stopped_containers": len(stopped), "dangling_volumes": len(vols),
    },
    "decisionTree": decision_tree,
    "images": images,
    "stopped": stopped,
    "danglingVolumes": vols[:200],
}
open(out, "w", encoding="utf-8").write(json.dumps(doc, indent=2) + "\n")
print("wrote", out)
print("images total=%s reclaimable=%s | dangling=%d unused=%d" % (
    df.get("Images", {}).get("total", "?"), df.get("Images", {}).get("reclaimable", "?"),
    doc["summary"]["dangling_images"], doc["summary"]["unused_images"]))
print("build cache reclaimable=%s | stopped containers=%d | dangling volumes=%d" % (
    bc.get("reclaimable", "?"), len(stopped), len(vols)))
PY
