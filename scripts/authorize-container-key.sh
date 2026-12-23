#!/usr/bin/env bash
#
# authorize-container-key.sh — RUN ON THE HOST.
#
# The web container writes its current public key to <repo>/container-key.pub.
# This appends it to ~/.ssh/authorized_keys (0600) so the container can SSH
# back to the host after a recreate. Only the public key is read; nothing is
# printed except its fingerprint.
#
# Usage:
#   ./scripts/authorize-container-key.sh
#   ./scripts/authorize-container-key.sh /path/to/key.pub
#   RESTRICT=0 ./scripts/authorize-container-key.sh /path/to/key.pub
#   ./scripts/authorize-container-key.sh --tighten /path/to/key.pub
#   ./scripts/authorize-container-key.sh --tighten-unrestricted
#   ./scripts/authorize-container-key.sh --audit-unrestricted
#   ./scripts/authorize-container-key.sh --tighten-comment opencode-container --yes
#   ./scripts/authorize-container-key.sh --tighten-all --yes
#   ./scripts/authorize-container-key.sh --audit-duplicates
#   ./scripts/authorize-container-key.sh --dedupe-duplicates --yes
#   ./scripts/authorize-container-key.sh --self-test
#
# Default is RESTRICT=1: OpenSSH `restrict` disables port/agent/X11/pty
# forwarding, user rc files, and tunnels for this key. Set RESTRICT=0 only for
# a trusted, local-only key. `--tighten` adds `restrict` to an existing entry
# (OPS-6): the old script skipped a key it had already appended.

set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AUTH="$HOME/.ssh/authorized_keys"
RESTRICT="${RESTRICT:-1}"
WANT=add
ASSUME_YES=0
TARGET=""
while [ $# -gt 0 ]; do
  case "$1" in
    --tighten) WANT=tighten; shift ;;
    --tighten-unrestricted) WANT=tightenall; shift ;;
    --audit-unrestricted) WANT=auditall; shift ;;
    --tighten-comment) WANT=tightencomment; TARGET="${2:-}"; shift; shift ;;
    --tighten-all) WANT=tightenallmany; shift ;;
    --audit-duplicates) WANT=auditdupes; shift ;;
    --dedupe-duplicates) WANT=dedupe; shift ;;
    --yes) ASSUME_YES=1; shift ;;
    --self-test) WANT=selftest; shift ;;
    *) break ;;
  esac
done
KEY="${1:-$REPO/container-key.pub}"

tighten_key() {
  python3 - "$AUTH" "$KEY" <<'PY'
import sys
auth, key = sys.argv[1], sys.argv[2]
parts = open(key, encoding="utf-8").read().split()
if len(parts) < 2:
    sys.stderr.write("key file is not a public key (need type + base64)\n")
    raise SystemExit(3)
blob = parts[0] + " " + parts[1]
lines = open(auth, encoding="utf-8").read().splitlines(keepends=True)
hits = [i for i, line in enumerate(lines) if blob in line]
if not hits:
    sys.stderr.write("key not found in authorized_keys\n")
    raise SystemExit(3)
loose = [i for i in hits if not lines[i].lstrip().split()[0].startswith("restrict")]
if not loose:
    raise SystemExit(4)
for i in loose:
    stripped = lines[i].lstrip()
    prefix = lines[i][:len(lines[i]) - len(stripped)]
    if stripped.split()[0].startswith(("ssh-", "ecdsa-", "sk-")):
        lines[i] = prefix + "restrict " + stripped
    else:
        lines[i] = prefix + "restrict," + stripped
with open(auth, "w", encoding="utf-8") as fh:
    fh.writelines(lines)
PY
}

verify_tight() {
  python3 - "$AUTH" "$KEY" <<'PY'
import sys
parts = open(sys.argv[2], encoding="utf-8").read().split()
blob = parts[0] + " " + parts[1]
hits = [l for l in open(sys.argv[1], encoding="utf-8").read().splitlines() if blob in l]
assert hits and all(l.lstrip().split()[0].startswith("restrict") for l in hits), "verification failed"
PY
}

tighten_unrestricted() {
  python3 - "$AUTH" <<'PY'
import sys
auth = sys.argv[1]
lines = open(auth, encoding="utf-8").read().splitlines(keepends=True)
def loose(line):
    s = line.lstrip()
    return bool(s) and not s.startswith("#") and not s.split()[0].startswith("restrict")
hits = [i for i, line in enumerate(lines) if loose(line)]
if len(hits) != 1:
    sys.stderr.write("expected exactly one unrestricted key line, found %d\n" % len(hits))
    raise SystemExit(3)
i = hits[0]
stripped = lines[i].lstrip()
prefix = lines[i][:len(lines[i]) - len(stripped)]
if stripped.split()[0].startswith(("ssh-", "ecdsa-", "sk-")):
    lines[i] = prefix + "restrict " + stripped
else:
    lines[i] = prefix + "restrict," + stripped
with open(auth, "w", encoding="utf-8") as fh:
    fh.writelines(lines)
PY
}

audit_unrestricted() {
  python3 - "$AUTH" <<'PY'
import hashlib
import sys
auth = sys.argv[1]
lines = open(auth, encoding="utf-8").read().splitlines()
def info(line):
    parts = line.strip().split()
    idx = next((i for i, t in enumerate(parts) if t.startswith(("ssh-", "ecdsa-", "sk-"))), None)
    if idx is None or len(parts) <= idx + 1:
        return None
    return {"type": parts[idx], "opts": parts[:idx],
            "comment": " ".join(parts[idx + 2:]) or "-",
            "digest": hashlib.sha256(parts[idx + 1].encode("ascii", "replace")).hexdigest()[:16]}
loose = restricted = comments = 0
for n, line in enumerate(lines, 1):
    s = line.strip()
    if not s:
        continue
    if s.startswith("#"):
        comments += 1
        continue
    row = info(line)
    if row is None:
        print("line %d: UNPARSED" % n)
        continue
    opts = ",".join(row["opts"]) or "(none)"
    if row["opts"] and row["opts"][0].startswith("restrict"):
        restricted += 1
        state = "restricted"
    else:
        loose += 1
        state = "UNRESTRICTED"
    print("line %d: %s type=%s options=%s comment=%s blob_sha256=%s" %
          (n, state, row["type"], opts, row["comment"], row["digest"]))
print("summary: unrestricted=%d restricted=%d comments=%d" % (loose, restricted, comments))
PY
}

audit_duplicates() {
  python3 - "$AUTH" <<'PY'
import collections
import hashlib
import sys
lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
groups = collections.OrderedDict()
for n, line in enumerate(lines, 1):
    parts = line.strip().split()
    idx = next((i for i, t in enumerate(parts) if t.startswith(("ssh-", "ecdsa-", "sk-"))), None)
    if idx is None or len(parts) <= idx + 1:
        continue
    key = (tuple(parts[:idx]), parts[idx], parts[idx + 1])
    groups.setdefault(key, []).append((n, " ".join(parts[idx + 2:]) or "-"))
dupes = [(k, v) for k, v in groups.items() if len(v) > 1]
removed = sum(len(v) - 1 for _, v in dupes)
for i, (k, v) in enumerate(dupes, 1):
    opts = ",".join(k[0]) or "(none)"
    digest = hashlib.sha256(k[2].encode("ascii", "replace")).hexdigest()[:16]
    print("group %d: count=%d lines=%s type=%s options=%s comment=%s blob_sha256=%s" %
          (i, len(v), ",".join(str(n) for n, _ in v), k[1], opts, v[0][1], digest))
print("summary: duplicate_lines=%d groups=%d key_lines=%d unique_key_lines=%d" %
      (removed, len(dupes), sum(len(v) for v in groups.values()), len(groups)))
PY
}

dedupe_duplicates() {
  python3 - "$AUTH" <<'PY'
import sys
auth = sys.argv[1]
lines = open(auth, encoding="utf-8").read().splitlines(keepends=True)
seen = set()
out = []
removed = 0
for line in lines:
    s = line.strip()
    if not s or s.startswith("#"):
        out.append(line)
        continue
    if s in seen:
        removed += 1
        continue
    seen.add(s)
    out.append(line)
if not removed:
    raise SystemExit(4)
with open(auth, "w", encoding="utf-8") as fh:
    fh.writelines(out)
print("removed %d exact duplicate line(s)" % removed)
PY
}

verify_dedupe() {
  python3 - "$AUTH" "$1" <<'PY'
import sys
def keys(path):
    return [l.strip() for l in open(path, encoding="utf-8").read().splitlines()
            if l.strip() and not l.lstrip().startswith("#")]
after = keys(sys.argv[1])
before = keys(sys.argv[2])
assert set(after) == set(before), "verification failed: key set changed"
assert len(after) == len(set(after)), "verification failed: duplicates remain"
PY
}

tighten_unrestricted_all() {
  python3 - "$AUTH" <<'PY'
import sys
auth = sys.argv[1]
lines = open(auth, encoding="utf-8").read().splitlines(keepends=True)
def loose(line):
    s = line.lstrip()
    return bool(s) and not s.startswith("#") and not s.split()[0].startswith("restrict")
hits = [i for i, line in enumerate(lines) if loose(line)]
if not hits:
    raise SystemExit(4)
for i in hits:
    stripped = lines[i].lstrip()
    prefix = lines[i][:len(lines[i]) - len(stripped)]
    if stripped.split()[0].startswith(("ssh-", "ecdsa-", "sk-")):
        lines[i] = prefix + "restrict " + stripped
    else:
        lines[i] = prefix + "restrict," + stripped
with open(auth, "w", encoding="utf-8") as fh:
    fh.writelines(lines)
print("tightened %d line(s)" % len(hits))
PY
}

tighten_comment() {
  python3 - "$AUTH" "$TARGET" <<'PY'
import sys
auth, target = sys.argv[1], sys.argv[2]
lines = open(auth, encoding="utf-8").read().splitlines(keepends=True)
def loose(line):
    s = line.lstrip()
    return bool(s) and not s.startswith("#") and not s.split()[0].startswith("restrict")
def comment(line):
    parts = line.strip().split()
    idx = next((i for i, t in enumerate(parts) if t.startswith(("ssh-", "ecdsa-", "sk-"))), None)
    return " ".join(parts[idx + 2:]) if idx is not None else ""
matched = [i for i, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#") and comment(line).startswith(target)]
if not matched:
    sys.stderr.write("no authorized_keys line has comment prefix %s\n" % target)
    raise SystemExit(3)
hits = [i for i in matched if loose(lines[i])]
if not hits:
    raise SystemExit(4)
for i in hits:
    stripped = lines[i].lstrip()
    prefix = lines[i][:len(lines[i]) - len(stripped)]
    if stripped.split()[0].startswith(("ssh-", "ecdsa-", "sk-")):
        lines[i] = prefix + "restrict " + stripped
    else:
        lines[i] = prefix + "restrict," + stripped
with open(auth, "w", encoding="utf-8") as fh:
    fh.writelines(lines)
print("tightened %d line(s) matching comment prefix %s" % (len(hits), target))
PY
}

verify_comment_restricted() {
  python3 - "$AUTH" "$TARGET" <<'PY'
import sys
auth, target = sys.argv[1], sys.argv[2]
lines = open(auth, encoding="utf-8").read().splitlines()
def comment(line):
    parts = line.strip().split()
    idx = next((i for i, t in enumerate(parts) if t.startswith(("ssh-", "ecdsa-", "sk-"))), None)
    return " ".join(parts[idx + 2:]) if idx is not None else ""
hits = [l for l in lines if l.strip() and not l.lstrip().startswith("#") and comment(l).startswith(target)]
assert hits and all(l.lstrip().split()[0].startswith("restrict") for l in hits), "verification failed"
PY
}

verify_no_unrestricted() {
  python3 - "$AUTH" <<'PY'
import sys
lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
bad = [l for l in lines if l.strip() and not l.lstrip().startswith("#")
       and not l.lstrip().split()[0].startswith("restrict")]
assert not bad, "verification failed: %d unrestricted line(s)" % len(bad)
PY
}

guarded_tighten() {
  local fn="$1" vfn="$2" bak ts trc
  [ -f "$AUTH" ] || { printf 'no authorized_keys at %s\n' "$AUTH" >&2; return 2; }
  ts=$(date -u +%Y%m%dT%H%M%SZ)
  bak="$AUTH.$ts.bak"
  cp -a "$AUTH" "$bak" || return 2
  "$fn"
  trc=$?
  if [ "$trc" -eq 4 ]; then
    printf 'already restricted: %s\n' "$AUTH"
    rm -f "$bak"
    return 0
  fi
  if [ "$trc" -ne 0 ]; then
    printf 'no change (backup %s); audit: ./scripts/authorize-container-key.sh --audit-unrestricted\n' "$bak" >&2
    rm -f "$bak"
    return 2
  fi
  chmod 600 "$AUTH"
  if "$vfn"; then
    printf 'tightened: %s (backup %s)\n' "$AUTH" "$bak"
  else
    printf 'verification failed; restored %s\n' "$AUTH" >&2
    cp -a "$bak" "$AUTH"
    rm -f "$bak"
    return 2
  fi
  return 0
}

do_tighten_all() {
  guarded_tighten tighten_unrestricted verify_no_unrestricted
}

do_tighten_all_many() {
  if [ "$ASSUME_YES" -ne 1 ]; then
    printf 'refusing without --yes: audit first with --audit-unrestricted, then rerun --tighten-all --yes\n' >&2
    return 2
  fi
  guarded_tighten tighten_unrestricted_all verify_no_unrestricted
}

do_tighten_comment() {
  if [ -z "$TARGET" ]; then
    printf 'refusing: --tighten-comment needs a comment prefix\n' >&2
    return 2
  fi
  if [ "$ASSUME_YES" -ne 1 ]; then
    printf 'refusing without --yes: audit first with --audit-unrestricted, then rerun --tighten-comment %s --yes\n' "$TARGET" >&2
    return 2
  fi
  guarded_tighten tighten_comment verify_comment_restricted
}

do_dedupe() {
  local bak ts trc
  if [ "$ASSUME_YES" -ne 1 ]; then
    printf 'refusing without --yes: audit first with --audit-duplicates, then rerun --dedupe-duplicates --yes\n' >&2
    return 2
  fi
  [ -f "$AUTH" ] || { printf 'no authorized_keys at %s\n' "$AUTH" >&2; return 2; }
  ts=$(date -u +%Y%m%dT%H%M%SZ)
  bak="$AUTH.$ts.bak"
  cp -a "$AUTH" "$bak" || return 2
  dedupe_duplicates
  trc=$?
  if [ "$trc" -eq 4 ]; then
    printf 'no exact duplicate key lines: %s\n' "$AUTH"
    rm -f "$bak"
    return 0
  fi
  if [ "$trc" -ne 0 ]; then
    printf 'no change (backup %s)\n' "$bak" >&2
    rm -f "$bak"
    return 2
  fi
  chmod 600 "$AUTH"
  if verify_dedupe "$bak"; then
    printf 'deduped: %s (backup %s)\n' "$AUTH" "$bak"
  else
    printf 'verification failed; restored %s\n' "$AUTH" >&2
    cp -a "$bak" "$AUTH"
    rm -f "$bak"
    return 2
  fi
  return 0
}

do_tighten() {
  local bak ts trc
  [ -f "$KEY" ] || { printf 'missing public key: %s\n' "$KEY" >&2; return 2; }
  [ -f "$AUTH" ] || { printf 'no authorized_keys at %s\n' "$AUTH" >&2; return 2; }
  ts=$(date -u +%Y%m%dT%H%M%SZ)
  bak="$AUTH.$ts.bak"
  cp -a "$AUTH" "$bak" || return 2
  tighten_key
  trc=$?
  if [ "$trc" -eq 4 ]; then
    printf 'already restricted: %s\n' "$AUTH"
    rm -f "$bak"
    return 0
  fi
  if [ "$trc" -ne 0 ]; then
    printf 'key not found exactly once in %s; no change\n' "$AUTH" >&2
    cp -a "$bak" "$AUTH"
    rm -f "$bak"
    return 2
  fi
  chmod 600 "$AUTH"
  if verify_tight; then
    printf 'tightened: %s (backup %s)\n' "$AUTH" "$bak"
    ssh-keygen -lf "$KEY" 2>&1
  else
    printf 'verification failed; restored %s\n' "$AUTH" >&2
    cp -a "$bak" "$AUTH"
    rm -f "$bak"
    return 2
  fi
  return 0
}

do_selftest() {
  local tmp trc rc=0 out
  tmp=$(mktemp -d) || return 2
  printf 'ssh-ed25519 AAAAfromrepo owner@host\n' > "$tmp/key.pub"
  printf '# keep\nssh-ed25519 AAAAold old@host\nssh-ed25519 AAAAfromrepo owner@renamed\n' > "$tmp/authorized_keys"
  AUTH="$tmp/authorized_keys"
  KEY="$tmp/key.pub"
  out=$(tighten_key 2>&1)
  trc=$?
  if [ "$trc" -eq 0 ] && verify_tight && grep -q '^ssh-ed25519 AAAAold old@host$' "$AUTH"; then
    printf 'PASS tighten adds restrict, preserves other lines\n'
  else
    printf 'FAIL tighten (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  out=$(tighten_key 2>&1)
  trc=$?
  if [ "$trc" -eq 4 ]; then
    printf 'PASS tighten idempotent\n'
  else
    printf 'FAIL tighten idempotent (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  printf '# no key here\n' > "$tmp/empty"
  AUTH="$tmp/empty"
  out=$(tighten_key 2>&1)
  trc=$?
  if [ "$trc" -eq 3 ]; then
    printf 'PASS tighten fails closed on missing key\n'
  else
    printf 'FAIL tighten missing (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  printf '# keep\nrestrict ssh-ed25519 AAAArestricted ok@host\nssh-ed25519 AAAAloose loose@host\n' > "$tmp/loose"
  AUTH="$tmp/loose"
  out=$(tighten_unrestricted 2>&1)
  trc=$?
  if [ "$trc" -eq 0 ] && verify_no_unrestricted && grep -q '^restrict ssh-ed25519 AAAAloose' "$AUTH"; then
    printf 'PASS tighten-unrestricted targets the loose line\n'
  else
    printf 'FAIL tighten-unrestricted (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  printf 'ssh-ed25519 AAAAa a@host\nssh-ed25519 AAAAb b@host\n' > "$tmp/two"
  AUTH="$tmp/two"
  out=$(tighten_unrestricted 2>&1)
  trc=$?
  if [ "$trc" -eq 3 ] && grep -q '^ssh-ed25519 AAAAa a@host$' "$AUTH"; then
    printf 'PASS tighten-unrestricted fails closed on ambiguity\n'
  else
    printf 'FAIL tighten-unrestricted ambiguity (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  printf '# keep\nssh-ed25519 AAAAone one@host\nssh-ed25519 AAAAtwo two@host\nrestrict ssh-ed25519 AAAAthree three@host\n' > "$tmp/many"
  AUTH="$tmp/many"
  out=$(audit_unrestricted 2>&1)
  trc=$?
  if [ "$trc" -eq 0 ] && printf '%s\n' "$out" | grep -q 'summary: unrestricted=2 restricted=1 comments=1' \
      && ! printf '%s\n' "$out" | grep -q 'AAAAone'; then
    printf 'PASS audit summarises without key material\n'
  else
    printf 'FAIL audit (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  out=$(do_tighten_all_many 2>&1)
  trc=$?
  if [ "$trc" -eq 2 ] && grep -q '^ssh-ed25519 AAAAone' "$AUTH"; then
    printf 'PASS tighten-all refuses without --yes\n'
  else
    printf 'FAIL tighten-all refusal (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  ASSUME_YES=1
  out=$(do_tighten_all_many 2>&1)
  trc=$?
  ASSUME_YES=0
  if [ "$trc" -eq 0 ] && verify_no_unrestricted && grep -q '^# keep' "$AUTH"; then
    printf 'PASS tighten-all restricts every loose line\n'
  else
    printf 'FAIL tighten-all (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  printf 'ssh-ed25519 AAAAcont opencode-container\nssh-ed25519 AAAAowner owner@fedora\nrestrict ssh-ed25519 AAAApersist opencode-container-persistent\n' > "$tmp/comment"
  AUTH="$tmp/comment"
  TARGET=opencode-container
  ASSUME_YES=1
  out=$(do_tighten_comment 2>&1)
  trc=$?
  if [ "$trc" -eq 0 ] && verify_comment_restricted && grep -q '^ssh-ed25519 AAAAowner owner@fedora$' "$AUTH"; then
    printf 'PASS tighten-comment targets only the matching loose lines\n'
  else
    printf 'FAIL tighten-comment (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  out=$(do_tighten_comment 2>&1)
  trc=$?
  if [ "$trc" -eq 0 ]; then
    printf 'PASS tighten-comment idempotent\n'
  else
    printf 'FAIL tighten-comment idempotent (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  TARGET=no-such-comment
  out=$(do_tighten_comment 2>&1)
  trc=$?
  if [ "$trc" -eq 2 ]; then
    printf 'PASS tighten-comment fails closed on no match\n'
  else
    printf 'FAIL tighten-comment no match (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  TARGET=""
  ASSUME_YES=0
  printf '# keep\nssh-ed25519 AAAAa a@host\nssh-ed25519 AAAAa a@host\nssh-ed25519 AAAAb b@host\nrestrict ssh-ed25519 AAAAa a@host\n' > "$tmp/dupes"
  AUTH="$tmp/dupes"
  out=$(audit_duplicates 2>&1)
  trc=$?
  if [ "$trc" -eq 0 ] && printf '%s\n' "$out" | grep -q 'summary: duplicate_lines=1 groups=1' \
      && ! printf '%s\n' "$out" | grep -q 'AAAAa'; then
    printf 'PASS duplicate audit summarises without key material\n'
  else
    printf 'FAIL duplicate audit (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  out=$(do_dedupe 2>&1)
  trc=$?
  if [ "$trc" -eq 2 ]; then
    printf 'PASS dedupe refuses without --yes\n'
  else
    printf 'FAIL dedupe refusal (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  ASSUME_YES=1
  out=$(do_dedupe 2>&1)
  trc=$?
  if [ "$trc" -eq 0 ] && [ "$(grep -c '^ssh-ed25519 AAAAa a@host$' "$AUTH")" -eq 1 ] \
      && grep -q '^restrict ssh-ed25519 AAAAa' "$AUTH"; then
    printf 'PASS dedupe removes exact duplicates and keeps the restricted copy\n'
  else
    printf 'FAIL dedupe (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  out=$(do_dedupe 2>&1)
  trc=$?
  if [ "$trc" -eq 0 ]; then
    printf 'PASS dedupe idempotent\n'
  else
    printf 'FAIL dedupe idempotent (%s %s)\n' "$trc" "$out"
    rc=1
  fi
  ASSUME_YES=0
  find "$tmp" -name 'dupes.*.bak' -delete
  find "$tmp" -name 'many.*.bak' -delete
  find "$tmp" -name 'comment.*.bak' -delete
  rm -f "$tmp/key.pub" "$tmp/authorized_keys" "$tmp/empty" "$tmp/loose" "$tmp/two" "$tmp/many" "$tmp/comment" "$tmp/dupes"
  rmdir "$tmp"
  return "$rc"
}

if [ "$WANT" = selftest ]; then do_selftest; exit $?; fi
if [ "$WANT" = tighten ]; then do_tighten; exit $?; fi
if [ "$WANT" = tightenall ]; then do_tighten_all; exit $?; fi
if [ "$WANT" = auditall ]; then audit_unrestricted; exit $?; fi
if [ "$WANT" = tightenallmany ]; then do_tighten_all_many; exit $?; fi
if [ "$WANT" = tightencomment ]; then do_tighten_comment; exit $?; fi
if [ "$WANT" = auditdupes ]; then audit_duplicates; exit $?; fi
if [ "$WANT" = dedupe ]; then do_dedupe; exit $?; fi

[ -f "$KEY" ] || { printf 'missing public key: %s\n' "$KEY" >&2; exit 2; }
command -v ssh-keygen >/dev/null || { printf 'ssh-keygen missing on host\n' >&2; exit 2; }
mkdir -p "$HOME/.ssh" || exit 2
chmod 700 "$HOME/.ssh"
[ -f "$AUTH" ] || : > "$AUTH"
chmod 600 "$AUTH"

if grep -qF "$(cat "$KEY")" "$AUTH"; then
    printf 'already authorized: '
else
    # An existing last line without a trailing newline would swallow the new
    # key into the previous entry. Guarantee a line boundary first.
    if [ -s "$AUTH" ] && [ -n "$(tail -c 1 "$AUTH")" ]; then
        printf '\n' >> "$AUTH"
    fi
    if [ "$RESTRICT" -eq 1 ]; then printf 'restrict ' >> "$AUTH"; fi
    cat "$KEY" >> "$AUTH" || { printf 'could not append to %s\n' "$AUTH" >&2; exit 2; }
    printf 'authorized: '
fi
ssh-keygen -lf "$KEY"
case "$KEY" in
    "$REPO"/container-key.pub) rm -f "$KEY" ;;
esac
printf 'container key added to %s (mode 600)\n' "$AUTH"
