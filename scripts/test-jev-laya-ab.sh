#!/usr/bin/env bash
#
# test-jev-laya-ab.sh — A/B the same typed-decision payload through TypeSafe
# Jev and a self-hosted Laya server, then diff the answers and report latency.
#
# Laya ships `laya-serve`, a Jev-API-compatible server (POST /v1/systemone),
# so the same payload is valid against both. If Laya is not reachable the
# script prints the exact commands to start it and skips the diff.
#
# Usage:
#   ./scripts/test-jev-laya-ab.sh
#   LAYA_URL=http://host:8000/v1/systemone ./scripts/test-jev-laya-ab.sh
#
# Constraints: no sed, no 2>/dev/null, no set -e, no top-level exit,
#   no rm -rf, no subprocess.run, no bare kill, printf only, main() wrapper.
#
set -o pipefail

JEV_URL="https://api.typesafe.ai/v1/systemone"
LAYA_URL="${LAYA_URL:-}"
# Batch inference on this CPU is slow (the 2026-12-02 cold load alone was
# 292 s). A 60 s bound is not a measurement; default high and override.
LAYA_TIMEOUT="${LAYA_TIMEOUT:-}"
JEV_TIMEOUT="${JEV_TIMEOUT:-60}"
OBS_DB=""

resolve_repo() {
    local c="$1"
    while [ "$c" != "/" ]; do
        if [ -f "$c/opencode.json" ] && [ -f "$c/docker/Dockerfile" ]; then
            printf '%s' "$c"; return 0
        fi
        c=$(dirname "$c")
    done
    return 1
}

section() { printf '\n=== %s ===\n' "$1"; }

persist_ab() {
    local ts="$1" model="$2" jcode="$3" jlat="$4" jok="$5" lcode="$6" llat="$7" lok="$8" same="$9" jf="${10}" lf="${11}"
    mkdir -p "$(dirname "$OBS_DB")"
    python3 - "$OBS_DB" "$ts" "$model" "$jcode" "$jlat" "$jok" "$lcode" "$llat" "$lok" "$same" "$jf" "$lf" <<'PY'
import sqlite3, sys, json
(db, ts, model, jcode, jlat, jok, lcode, llat, lok, same, jf, lf) = sys.argv[1:13]

def scores(path):
    try:
        with open(path) as f:
            d = json.load(f)
        a = d.get("answers", {}) or {}
        c = a.get("correctness", {}) or {}
        s = a.get("safe_to_merge", {}) or {}
        return (c.get("score"), c.get("confidence"), s.get("noul"), d.get("model"))
    except Exception:
        return (None, None, None, None)

jc, jconf, jsafe, jmodel = scores(jf)
lc, lconf, lsafe, lmodel = scores(lf)

con = sqlite3.connect(db, timeout=30)
con.execute(
    "CREATE TABLE IF NOT EXISTS ab_run("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, model TEXT, "
    "jev_status TEXT, jev_latency REAL, jev_ok INTEGER, "
    "laya_status TEXT, laya_latency REAL, laya_ok INTEGER, same INTEGER, "
    "jev_correctness REAL, jev_safe REAL, jev_confidence REAL, "
    "laya_correctness REAL, laya_safe REAL, laya_confidence REAL, "
    "jev_model TEXT, laya_model TEXT)"
)
for col in (
    "jev_correctness REAL", "jev_safe REAL", "jev_confidence REAL",
    "laya_correctness REAL", "laya_safe REAL", "laya_confidence REAL",
    "jev_model TEXT", "laya_model TEXT",
):
    try:
        con.execute("ALTER TABLE ab_run ADD COLUMN " + col)
    except sqlite3.OperationalError:
        pass
con.execute(
    "INSERT INTO ab_run(ts,model,jev_status,jev_latency,jev_ok,laya_status,laya_latency,laya_ok,same,"
    "jev_correctness,jev_safe,jev_confidence,laya_correctness,laya_safe,laya_confidence,jev_model,laya_model) "
    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
    (ts, model, jcode, float(jlat or 0), int(jok or 0), lcode, float(llat or 0), int(lok or 0),
     None if same == "" else int(same), jc, jsafe, jconf, lc, lsafe, lconf, jmodel, lmodel),
)
con.commit()
con.close()
PY
}

# Derive the batch bound from the measured successful Laya latencies in
# ab_run; never invent a round number. Prints "BOUND<TAB>basis". An operator
# LAYA_TIMEOUT override is still labelled as an override, not as measurement.
measure_laya_bound() {
    python3 - "$1" <<'PY'
import sqlite3, sys, math
db = sys.argv[1]
rows = []
read_err = ""
try:
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=30)
    for (lat,) in con.execute(
        "select laya_latency from ab_run where laya_ok=1 "
        "and laya_status like '2%' and laya_latency > 0 order by id desc limit 20"
    ):
        rows.append(float(lat))
    con.close()
except Exception as e:
    rows = []
    read_err = "%s: %s" % (type(e).__name__, e)
if rows:
    v = sorted(rows)
    mx = v[-1]
    p95 = v[min(len(v) - 1, int(round(0.95 * (len(v) - 1))))]
    bound = max(120, int(math.ceil(max(mx, p95) * 2.0)))
    print("%d\tmeasured max %.1fs x2 (n=%d, p95 %.1fs)" % (bound, mx, len(v), p95))
elif read_err:
    print("1200\tab_run unreadable (%s); provisional floor" % read_err)
else:
    print("1200\tno successful sample yet; observed cold load 292s; provisional floor")
PY
}

main() {
    REPO=$(resolve_repo "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)")
    [ -z "$REPO" ] && REPO=$(resolve_repo "$PWD")
    if [ -z "$REPO" ]; then
        printf 'GATE FAIL: cannot resolve repo\n'
        return 2
    fi

    OBS_DB="$REPO/data/observability/observability.db"
    local ENV="$REPO/.env.local" jk="" lk="" lbase=""
    if [ -f "$ENV" ]; then
        while IFS='=' read -r k v; do
            case "$k" in
                JEV_API_KEY) jk="$v" ;;
                LAYA_API_KEY) lk="$v" ;;
                JEV_BASE_API_KEY) [ -n "$lk" ] || lk="$v" ;;
                JEV_BASE_URL) lbase="$v" ;;
            esac
        done < "$ENV"
    fi
    [ -n "$jk" ] || jk="${JEV_API_KEY:-}"
    [ -n "$lk" ] || lk="${LAYA_API_KEY:-}"
    # The installed Laya key lives in the 0600 systemd unit; laya-wire.sh writes
    # it to .env.local as JEV_BASE_API_KEY. Resolve both so a 401 is not
    # mistaken for an unreachable server.
    if [ -z "$lk" ] && [ -f "$HOME/.config/systemd/user/laya-serve.service" ]; then
        lk=$(awk -F= '/^Environment=LAYA_API_KEY=/{sub(/^Environment=LAYA_API_KEY=/,""); print; exit}' "$HOME/.config/systemd/user/laya-serve.service")
    fi
    # Target Laya itself, not the guard's JEV_BASE_URL (which, after wiring,
    # is the decision router on :8010). Prefer the Laya unit's own bind, then a
    # :8000 JEV_BASE_URL, else the Docker bridge where laya-serve listens.
    local lhost="" lport=""
    if [ -f "$HOME/.config/systemd/user/laya-serve.service" ]; then
        lhost=$(awk -F= '/^Environment=LAYA_HOST=/{print $2; exit}' "$HOME/.config/systemd/user/laya-serve.service")
        lport=$(awk -F= '/^Environment=LAYA_PORT=/{print $2; exit}' "$HOME/.config/systemd/user/laya-serve.service")
    fi
    if [ -z "$LAYA_URL" ]; then
        if [ -n "$lhost" ] && [ -n "$lport" ]; then
            LAYA_URL="http://$lhost:$lport"
        else
            case "$lbase" in
                *:8000*) LAYA_URL="$lbase" ;;
                *) LAYA_URL="http://172.28.0.1:8000" ;;
            esac
        fi
    fi
    case "$LAYA_URL" in
        */v1/systemone) ;;
        *) LAYA_URL="${LAYA_URL%/}/v1/systemone" ;;
    esac

    # Measured bound: operator override, else 2x the largest successful sample.
    if [ -z "$LAYA_TIMEOUT" ]; then
        local mbound mbasis
        IFS=$'\t' read -r mbound mbasis < <(measure_laya_bound "$OBS_DB")
        LAYA_TIMEOUT="${mbound:-1200}"
        LBASIS="${mbasis:-no prior sample}"
    else
        LBASIS="operator override LAYA_TIMEOUT"
    fi

    local ts work
    ts=$(date -u +%Y%m%dT%H%M%SZ)
    # Durable artifacts, not /tmp (RULES #94); events.log is verbatim.
    work="$REPO/logs/ab/$ts"
    mkdir -p "$work"
    note() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$work/events.log"; }
    note "start rev=$(git -C "$REPO" rev-parse --short HEAD 2>&1) laya_url=$LAYA_URL bound=${LAYA_TIMEOUT}s basis=$LBASIS"

    cat > "$work/payload.json" <<'PAYLOAD_EOF'
{"state":{"document":"def add(a, b):\n    return a + b\n"},"model":"english","questions":{"correctness":{"type":"score","instructions":"Is this change correct?","criteria":["incorrect","partially correct","correct"]},"safe_to_merge":{"type":"noul","instructions":"Is this change safe to merge?"}}}
PAYLOAD_EOF

    printf '=== test-jev-laya-ab.sh ===\n'
    printf 'payload: %s\n' "$work/payload.json"
    printf 'jev:     %s\n' "$JEV_URL"
    printf 'laya:    %s\n' "$LAYA_URL"

    # ---- TypeSafe Jev -----------------------------------------------------
    section "Jev (TypeSafe)"
    local jcode="000" jlat="0" jok=0 jev_enabled=1
    if [ -f "$REPO/scripts/decision_providers.json" ]; then
        jev_enabled=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(1 if any(p.get("id")=="jev" and p.get("enabled") for p in d.get("providers",[])) else 0)' "$REPO/scripts/decision_providers.json" 2>&1)
    fi
    case "$jev_enabled" in 0|1) ;; *) jev_enabled=1 ;; esac
    if [ "$jev_enabled" -eq 0 ]; then
        printf 'SKIP: Jev disabled by policy (scripts/decision_providers.json)\n'
    elif [ -z "$jk" ]; then
        printf 'SKIP: JEV_API_KEY not set\n'
    else
        local jres
        jres=$(curl -s -o "$work/jev.json" -w '%{http_code} %{time_total}' -m "$JEV_TIMEOUT" \
            -X POST "$JEV_URL" \
            -H "Authorization: Bearer $jk" \
            -H "Content-Type: application/json" \
            --data-binary @"$work/payload.json")
        printf '  %s\n' "$jres"
        case "$jres" in
            *" "*) jcode="${jres%% *}"; jlat="${jres##* }" ;;
            *)     jcode="$jres" ;;
        esac
        case "$jcode" in 2*) jok=1 ;; esac
        [ -f "$work/jev.json" ] && python3 -m json.tool "$work/jev.json" 2>&1 | head -40
    fi

    # ---- Laya (self-hosted) ----------------------------------------------
    section "Laya (self-hosted)"
    local lcode="000" llat="0" lok=0 lrc=0
    printf '  timeout bound: %ss (basis: %s)\n' "$LAYA_TIMEOUT" "$LBASIS"
    note "laya request url=$LAYA_URL bound=${LAYA_TIMEOUT}s basis=$LBASIS"
    local lres
    if [ -n "$lk" ]; then
        lres=$(curl -s -o "$work/laya.json" -w '%{http_code} %{time_total}' -m "$LAYA_TIMEOUT" \
            -X POST "$LAYA_URL" \
            -H "Authorization: Bearer $lk" \
            -H "Content-Type: application/json" \
            --data-binary @"$work/payload.json")
        lrc=$?
    else
        lres=$(curl -s -o "$work/laya.json" -w '%{http_code} %{time_total}' -m "$LAYA_TIMEOUT" \
            -X POST "$LAYA_URL" \
            -H "Content-Type: application/json" \
            --data-binary @"$work/payload.json")
        lrc=$?
    fi
    printf '  %s (curl_rc=%s)\n' "$lres" "$lrc"
    case "$lres" in
        *" "*) lcode="${lres%% *}"; llat="${lres##* }" ;;
        *)     lcode="$lres" ;;
    esac
    note "laya result code=$lcode latency=${llat}s curl_rc=$lrc"
    # Name the failure class instead of collapsing every non-2xx into one line.
    case "$lcode" in
        2*) ;;
        401) printf '  Laya rejected auth at %s (Authorization header %s)\n' "$LAYA_URL" "$([ -n "$lk" ] && printf 'sent' || printf 'NOT sent')" ;;
        404) printf '  Laya returned 404 at %s; check the /v1/systemone path and that another service does not own :8000\n' "$LAYA_URL" ;;
        000)
            case "$lrc" in
                28) printf '  Laya accepted the connection but did not answer within the measured bound %ss (basis: %s; curl rc=28; CPU inference, NOT down). Record a new latency sample or investigate the server; do not replace the measurement with a round number.\n' "$LAYA_TIMEOUT" "$LBASIS" ;;
                7)  printf '  Laya connection refused at %s (curl rc=7); start laya-serve or pass LAYA_URL\n' "$LAYA_URL" ;;
                *)  printf '  Laya transport error rc=%s at %s\n' "$lrc" "$LAYA_URL" ;;
            esac
            ;;
        *) printf '  Laya returned %s at %s; see %s\n' "$lcode" "$LAYA_URL" "$work/laya.json" ;;
    esac
    # Every non-2xx is an event: keep the body verbatim and, on the host, the
    # relevant system/application journal lines. No summary replaces the raw.
    case "$lcode" in
        2*) ;;
        *)
            if [ -f "$work/laya.json" ]; then
                note "laya response body=$(head -c 4000 "$work/laya.json")"
            fi
            if command -v journalctl >/dev/null 2>&1; then
                journalctl --user -u laya-serve -n 80 --no-pager > "$work/journal-laya.log" 2>&1 || true
                journalctl --user -u decision-router -n 40 --no-pager > "$work/journal-router.log" 2>&1 || true
                note "journal captured: $work/journal-laya.log $work/journal-router.log"
            fi
            ;;
    esac
    if [ -f "$work/laya.json" ] && grep -qE '^\{' "$work/laya.json"; then
        case "$lcode" in 2*) lok=1 ;; esac
        python3 -m json.tool "$work/laya.json" 2>&1 | head -40
    fi

    # ---- diff -------------------------------------------------------------
    section "diff"
    local same=""
    if [ -f "$work/laya.json" ] && grep -qE '^\{' "$work/laya.json"; then
        if [ -f "$work/jev.json" ]; then
            if diff -u "$work/jev.json" "$work/laya.json" > "$work/diff.txt"; then
                printf '  IDENTICAL responses\n'
                same="1"
            else
                printf '  responses differ (artifacts: %s):\n' "$work/diff.txt"
                same="0"
                diff -u "$work/jev.json" "$work/laya.json" | head -40
            fi
        else
            printf '  Jev not run (disabled or no key); Laya-only status=%s latency=%ss\n' "$lcode" "$llat"
            same=""
        fi
    else
        printf '  SKIP: Laya response unavailable (status=%s curl_rc=%s)\n' "$lcode" "$lrc"
    fi

    note "done jev=$jcode/$jlat laya=$lcode/$llat bound=${LAYA_TIMEOUT}s basis=$LBASIS"
    persist_ab "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "jev-latest" "$jcode" "$jlat" "$jok" "$lcode" "$llat" "$lok" "$same" "$work/jev.json" "$work/laya.json"
    printf '\npersisted: %s\n' "$OBS_DB"
    printf 'events:    %s\n' "$work/events.log"
    printf 'artifacts: %s\n' "$work"
    return 0
}

main "$@"
