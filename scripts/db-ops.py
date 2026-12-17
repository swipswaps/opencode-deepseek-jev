#!/bin/sh
''''exec python3 "$0" "$@" # '''
"""db-ops.py — recoverable SQLite/PostgreSQL operations for this repo.

SQLite:
  --check [--db PATH ...] [--deep]     bounded integrity/schema/size inventory
  --backup --db PATH [--backup-dir D]  online SQLite backup API + sha256 manifest
  --recover --db PATH --apply          quarantine corrupt DB, backup, sqlite3 .recover, verify, replace
  Large databases (>256 MiB) skip full quick_check unless --deep is passed (#102).

PostgreSQL (psql/pg_dump installed):
  --postgres-check [--dsn DSN]         connectivity/version/schema inventory (DSN redacted)
  --postgres-init [--dsn DSN] --apply  apply scripts/sql/control_plane_v1.sql (jsonb/inet/timestamptz schema)
  --postgres-backup --dsn DSN          pg_dump custom format + pg_restore --list verify + manifest

No raw secret values are stored or printed. Usage examples:
  python3 scripts/db-ops.py --check
  python3 scripts/db-ops.py --recover --db data/observability/lifecycle.db --apply
  python3 scripts/db-ops.py --backup --db /mnt/nvme/syswatch/syswatch.db
  python3 scripts/db-ops.py --postgres-init --dsn "$MESH_CONTROL_DSN" --apply
  python3 scripts/db-ops.py --self-test
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCHEMA_SQL = REPO / "scripts/sql/control_plane_v1.sql"
DEFAULT_BACKUP_DIR = REPO / "data/backups/db-ops"
LARGE_DB_BYTES = 256 * 1024 * 1024
EXPECTED_PG_TABLES = {
    "schema_migrations", "nodes", "interfaces", "identities", "enrollment_tokens",
    "port_registry", "secret_rotation_metadata", "audit_events", "peer_health_events",
    "backup_runs",
}


def say(msg):
    print("[db-ops] " + msg, flush=True)


def run(argv, timeout=60, stdin_text=None, stdout_path=None):
    try:
        stdin = subprocess.PIPE if stdin_text is not None else None
        stdout = open(stdout_path, "w", encoding="utf-8") if stdout_path else subprocess.PIPE
        proc = subprocess.Popen(argv, stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, text=True)
        if stdout_path:
            _out, err = proc.communicate(input=stdin_text, timeout=timeout)
            stdout.close()
            return proc.returncode, "", err
        out, err = proc.communicate(input=stdin_text, timeout=timeout)
        return proc.returncode, out, err
    except (OSError, subprocess.TimeoutExpired) as exc:
        try:
            proc.kill()
        except Exception:
            pass
        if stdout_path:
            try:
                stdout.close()
            except Exception:
                pass
        return 124, "", str(exc)


def redact_dsn(dsn):
    return re.sub(r"://([^:/@]+):([^@]+)@", r"://\1:***@", str(dsn or ""))


def fmt_secs(value):
    value = max(0.0, float(value))
    if value < 60:
        return "%.1fs" % value
    return "%dm%02ds" % (int(value) // 60, int(value) % 60)


def say(msg):
    print("[db-ops] " + msg, flush=True)


def sha256_file(path, label=None, interval=1.0):
    path = Path(path)
    total = path.stat().st_size
    started = time.monotonic()
    last_report = started
    copied = 0
    h = hashlib.sha256()
    report = label if (label and total >= 1024 * 1024) else None
    if report:
        say("%s start path=%s size_mb=%.1f" % (report, path, total / 1048576.0))
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(4 * 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            copied += len(chunk)
            now = time.monotonic()
            if report and (now - last_report >= interval or copied >= total):
                elapsed = now - started
                speed = copied / elapsed / 1048576.0 if elapsed > 0 else 0.0
                say("%s progress path=%s copied_mb=%.1f/%.1f percent=%.1f speed_mb_s=%.1f elapsed=%s status=%s" % (
                    report, path, copied / 1048576.0, total / 1048576.0,
                    100.0 * copied / total if total else 100.0, speed, fmt_secs(elapsed), "complete" if copied >= total else "running"))
                last_report = now
    if report:
        elapsed = time.monotonic() - started
        say("%s complete path=%s size_mb=%.1f elapsed=%s" % (
            report, path, total / 1048576.0, fmt_secs(elapsed)))
    return h.hexdigest()


def resolve_opencode_db():
    script = REPO / "scripts/db-path.sh"
    if script.is_file():
        rc, out, err = run(["bash", str(script)], timeout=10)
        if rc == 0 and out.strip():
            return Path(out.strip())
    return REPO / "data/opencode/opencode.db"


def default_databases():
    paths = [
        resolve_opencode_db(),
        REPO / "data/observability/lifecycle.db",
        REPO / "data/observability/observability.db",
        REPO / "data/observability/code.db",
        REPO / "data/observability/ux.db",
        Path("/mnt/nvme/syswatch/syswatch.db"),
    ]
    out = []
    seen = set()
    for path in paths:
        key = str(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def sqlite_check(path, deep=False):
    path = Path(path)
    result = {"path": str(path), "exists": path.exists(), "ok": False}
    if not path.exists():
        result["error"] = "missing"
        return result
    result["size_bytes"] = path.stat().st_size
    result["size_mb"] = round(result["size_bytes"] / 1048576.0, 2)
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path.resolve(), uri=True, timeout=5)
        con.execute("PRAGMA busy_timeout=3000")
        result["journal_mode"] = con.execute("PRAGMA journal_mode").fetchone()[0]
        result["page_count"] = con.execute("PRAGMA page_count").fetchone()[0]
        result["freelist_count"] = con.execute("PRAGMA freelist_count").fetchone()[0]
        result["schema_version"] = con.execute("PRAGMA schema_version").fetchone()[0]
        tables = [r[0] for r in con.execute(
            "select name from sqlite_master where type='table' order by name")]
        result["table_count"] = len(tables)
        result["tables_sample"] = tables[:20]
        if result["size_bytes"] > LARGE_DB_BYTES and not deep:
            result["integrity"] = "deferred (>256MiB; use --deep)"
        else:
            result["integrity"] = con.execute("PRAGMA quick_check").fetchone()[0]
        integrity = str(result["integrity"]).lower()
        result["ok"] = integrity == "ok" or integrity.startswith("deferred")
        con.close()
    except sqlite3.DatabaseError as exc:
        result["error"] = str(exc)
        result["integrity"] = "malformed"
        result["ok"] = False
    except OSError as exc:
        result["error"] = str(exc)
    return result


def sqlite_backup(path, backup_dir=DEFAULT_BACKUP_DIR, deep_check=False):
    path = Path(path)
    backup_dir = Path(backup_dir)
    if not path.is_file():
        raise RuntimeError("missing database: %s" % path)
    backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest = backup_dir / ("%s-%s.db" % (path.stem, stamp))
    part = dest.with_name(dest.name + ".part")
    source_size = path.stat().st_size
    report = source_size >= 1024 * 1024
    started = time.monotonic()
    chunk_pages = 1024
    src = None
    dst = None

    def cleanup_partial():
        for candidate in (part, Path(str(part) + "-journal"), Path(str(part) + "-wal"), Path(str(part) + "-shm")):
            if candidate.exists():
                try:
                    candidate.unlink()
                except OSError:
                    pass

    def close_conns():
        nonlocal src, dst
        for conn in (dst, src):
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        src = None
        dst = None

    try:
        if part.exists():
            cleanup_partial()
        src = sqlite3.connect(str(path), timeout=10)
        page_size = int(src.execute("PRAGMA page_size").fetchone()[0] or 4096)
        page_count = int(src.execute("PRAGMA page_count").fetchone()[0] or 0)
        if report:
            say("backup start source=%s size_mb=%.1f pages=%d page_size=%d chunk_pages=%d destination=%s" % (
                path, source_size / 1048576.0, page_count, page_size, chunk_pages, dest))
        dst = sqlite3.connect(str(part), timeout=10)
        last_report = [started]
        calls = [0]
        total_pages_ref = [page_count]
        peak_pages = [0]
        restarts = [0]

        def progress(status, remaining, total):
            calls[0] += 1
            now = time.monotonic()
            total_pages = int(total or total_pages_ref[0] or page_count or 1)
            total_pages_ref[0] = total_pages
            copied_pages = max(0, total_pages - int(remaining or 0))
            if copied_pages < peak_pages[0]:
                restarts[0] += 1
            if copied_pages > peak_pages[0]:
                peak_pages[0] = copied_pages
            if report and (now - last_report[0] >= 1.0 or remaining == 0):
                copied_mb = copied_pages * page_size / 1048576.0
                peak_mb = peak_pages[0] * page_size / 1048576.0
                total_mb = total_pages * page_size / 1048576.0
                elapsed = now - started
                speed = peak_mb / elapsed if elapsed > 0 else 0.0
                pct = 100.0 * copied_pages / total_pages if total_pages else 100.0
                peak_pct = 100.0 * peak_pages[0] / total_pages if total_pages else 100.0
                eta = "restarting" if restarts[0] else fmt_secs((total_mb - copied_mb) / speed if speed > 0 else 0.0)
                status_name = {0: "ok", 5: "busy", 6: "locked", 101: "done"}.get(status, str(status))
                say("backup progress source=%s copied_mb=%.1f peak_mb=%.1f/%.1f percent=%.1f peak_percent=%.1f speed_mb_s=%.1f elapsed=%s eta=%s restarts=%d chunks=%d status=%s" % (
                    path.name, copied_mb, peak_mb, total_mb, pct, peak_pct, speed, fmt_secs(elapsed),
                    eta, restarts[0], calls[0], status_name))
                last_report[0] = now
            if remaining == 0 and report:
                last_report[0] = now

        src.backup(dst, pages=chunk_pages, progress=progress, sleep=0.01)
        try:
            dst.execute("PRAGMA journal_mode=DELETE")
        except sqlite3.DatabaseError:
            pass
        dst.commit()
        close_conns()
        if report:
            say("backup verify source=%s copied_size_mb=%.1f elapsed=%s" % (
                path.name, part.stat().st_size / 1048576.0, fmt_secs(time.monotonic() - started)))
        check = sqlite_check(part, deep=deep_check)
        if not check.get("ok") and not str(check.get("integrity", "")).startswith("deferred"):
            raise RuntimeError("backup verification failed: %s" % (check.get("error") or check.get("integrity")))
        digest = sha256_file(part, label=("hash " + path.name) if report else None)
        os.chmod(part, 0o600)
        os.replace(part, dest)
        manifest = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "source": str(path),
            "backup": str(dest),
            "size_bytes": dest.stat().st_size,
            "sha256": digest,
            "integrity": check.get("integrity"),
        }
        manifest_path = dest.with_suffix(dest.suffix + ".manifest.json")
        manifest_tmp = manifest_path.with_name(manifest_path.name + ".tmp")
        manifest_tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(manifest_tmp, 0o600)
        os.replace(manifest_tmp, manifest_path)
        elapsed = time.monotonic() - started
        say("backup complete source=%s backup=%s size_mb=%.1f elapsed=%s speed_mb_s=%.1f sha256=%s" % (
            path, dest, dest.stat().st_size / 1048576.0, fmt_secs(elapsed),
            (dest.stat().st_size / 1048576.0 / elapsed) if elapsed > 0 else 0.0, digest[:16]))
        return manifest
    except KeyboardInterrupt:
        close_conns()
        cleanup_partial()
        say("backup cancelled by user source=%s elapsed=%s partial_removed=True" % (
            path, fmt_secs(time.monotonic() - started)))
        raise
    except Exception as exc:
        close_conns()
        cleanup_partial()
        say("backup failed source=%s error=%s partial_removed=True" % (path, exc))
        raise


def sqlite_recover(path, backup_dir=DEFAULT_BACKUP_DIR, timeout=240):
    path = Path(path)
    if not path.is_file():
        raise RuntimeError("missing database: %s" % path)
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    corrupt_backup = backup_dir / ("%s.corrupt-%s.db" % (path.stem, stamp))
    shutil.copy2(path, corrupt_backup)
    os.chmod(corrupt_backup, 0o600)
    original_mode = path.stat().st_mode & 0o777
    work = Path(tempfile.mkdtemp(prefix=".db-recover-", dir=str(path.parent)))
    sql_path = work / "recovered.sql"
    new_db = work / "recovered.db"
    try:
        rc, out, err = run(
            ["sqlite3", "-batch", str(path)],
            timeout=timeout,
            stdin_text=".recover --ignore-freelist\n",
            stdout_path=str(sql_path),
        )
        if rc != 0:
            raise RuntimeError("sqlite3 .recover rc=%d: %s" % (rc, (err or out).strip()[:240]))
        if not sql_path.exists() or sql_path.stat().st_size == 0:
            raise RuntimeError("sqlite3 .recover produced no output")
        sql_input = open(sql_path, "r", encoding="utf-8")
        try:
            proc = subprocess.Popen(["sqlite3", str(new_db)], stdin=sql_input,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out2, err2 = proc.communicate(timeout=timeout)
            rc2 = proc.returncode
        finally:
            sql_input.close()
        if rc2 != 0:
            raise RuntimeError("sqlite3 import rc=%d: %s" % (rc2, (err2 or out2).strip()[:240]))
        check = sqlite_check(new_db, deep=True)
        if not check.get("ok"):
            raise RuntimeError("recovered DB failed quick_check: %s" % check.get("error") or check.get("integrity"))
        os.chmod(new_db, original_mode)
        if os.geteuid() == 0:
            st0 = path.stat()
            try:
                os.chown(new_db, st0.st_uid, st0.st_gid)
            except OSError:
                pass
        os.replace(new_db, path)
        return {
            "source": str(path),
            "corrupt_backup": str(corrupt_backup),
            "recovered": check,
            "sql_bytes": sql_path.stat().st_size,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def postgres_check(dsn):
    if not dsn:
        psql = shutil.which("psql") or "missing"
        return {"dsn_configured": False, "psql": psql, "skipped": True,
                "note": "set MESH_CONTROL_DSN or pass --dsn (local peer role owner is not assumed)"}
    rc, out, err = run(
        ["psql", "-X", "-v", "ON_ERROR_STOP=1", "--dbname", dsn, "-Atqc",
         "select current_database() || '|' || current_user || '|' || version();"],
        timeout=15,
    )
    if rc != 0:
        return {"dsn_configured": True, "dsn": redact_dsn(dsn), "ok": False,
                "error": (err or out).strip()[:300]}
    rc2, out2, err2 = run(
        ["psql", "-X", "-v", "ON_ERROR_STOP=1", "--dbname", dsn, "-Atqc",
         "select count(*) from information_schema.tables where table_schema='public';"],
        timeout=15,
    )
    return {"dsn_configured": True, "dsn": redact_dsn(dsn), "ok": True,
            "server": out.strip()[:300], "public_tables": out2.strip() if rc2 == 0 else "unknown"}


def postgres_init(dsn, apply=True):
    if not SCHEMA_SQL.is_file():
        raise RuntimeError("missing schema: %s" % SCHEMA_SQL)
    if not dsn:
        raise RuntimeError("--postgres-init requires --dsn or MESH_CONTROL_DSN")
    if not apply:
        return {"dsn": redact_dsn(dsn), "schema": str(SCHEMA_SQL), "apply": False,
                "expected_tables": sorted(EXPECTED_PG_TABLES)}
    rc, out, err = run(
        ["psql", "-X", "-v", "ON_ERROR_STOP=1", "--dbname", dsn, "--file", str(SCHEMA_SQL)],
        timeout=60,
    )
    if rc != 0:
        raise RuntimeError("psql schema apply rc=%d: %s" % (rc, (err or out).strip()[:300]))
    names = ",".join("'%s'" % n for n in sorted(EXPECTED_PG_TABLES))
    rc2, out2, err2 = run(
        ["psql", "-X", "-v", "ON_ERROR_STOP=1", "--dbname", dsn, "-Atqc",
         "select count(*) from information_schema.tables where table_schema='public' and table_name in (%s);" % names],
        timeout=15,
    )
    return {"dsn": redact_dsn(dsn), "schema": str(SCHEMA_SQL), "apply": True,
            "expected_count": len(EXPECTED_PG_TABLES),
            "found_count": int(out2.strip() or "0") if rc2 == 0 else None,
            "ok": rc2 == 0 and int(out2.strip() or "0") == len(EXPECTED_PG_TABLES)}


def postgres_backup(dsn, backup_dir=DEFAULT_BACKUP_DIR):
    if not dsn:
        raise RuntimeError("--postgres-backup requires --dsn or MESH_CONTROL_DSN")
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest = backup_dir / ("mesh_control-%s.dump" % stamp)
    rc, out, err = run(
        ["pg_dump", "--format=custom", "--no-owner", "--no-privileges",
         "--file", str(dest), "--dbname", dsn],
        timeout=600,
    )
    if rc != 0:
        raise RuntimeError("pg_dump rc=%d: %s" % (rc, (err or out).strip()[:300]))
    os.chmod(dest, 0o600)
    rc2, out2, err2 = run(["pg_restore", "--list", str(dest)], timeout=60)
    if rc2 != 0 or not out2.strip():
        raise RuntimeError("pg_restore --list verification failed: %s" % (err2 or out2).strip()[:240])
    manifest = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "backend": "postgres",
        "dsn": redact_dsn(dsn),
        "backup": str(dest),
        "size_bytes": dest.stat().st_size,
        "sha256": sha256_file(dest),
        "verified": True,
    }
    manifest_path = dest.with_suffix(dest.suffix + ".manifest.json")
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(manifest_path, 0o600)
    return manifest


def postgres_live_test():
    for binary in ("initdb", "pg_ctl", "psql", "pg_dump", "pg_restore"):
        if not shutil.which(binary):
            return {"ok": False, "skipped": True, "error": "missing " + binary}
    work = Path(tempfile.mkdtemp(prefix="db-ops-pg-"))
    data = work / "data"
    log = work / "postgres.log"
    import socket as sock
    probe = sock.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    dsn = "postgresql://postgres@127.0.0.1:%d/postgres" % port
    started = False
    try:
        rc, out, err = run(["initdb", "-D", str(data), "-A", "trust", "--no-locale", "-U", "postgres"], timeout=60)
        if rc != 0:
            return {"ok": False, "error": "initdb: " + (err or out).strip()[:240]}
        rc, out, err = run(["pg_ctl", "-D", str(data), "-l", str(log), "-o",
                            "-p %d -h 127.0.0.1 -k %s" % (port, str(work)), "-w", "start"], timeout=40)
        if rc != 0:
            return {"ok": False, "error": "pg_ctl start: " + (err or out).strip()[:240]}
        started = True
        init = postgres_init(dsn, apply=True)
        check = postgres_check(dsn)
        backup = postgres_backup(dsn, work / "backups")
        return {"ok": bool(init.get("ok")) and bool(check.get("ok")) and backup.get("verified"),
                "dsn": redact_dsn(dsn), "init": init, "check": check, "backup": backup}
    finally:
        if started:
            run(["pg_ctl", "-D", str(data), "-m", "fast", "stop"], timeout=30)
        shutil.rmtree(work, ignore_errors=True)


def prune_old_backups(backup_dir, keep):
    backup_dir = Path(backup_dir)
    if keep is None or int(keep) <= 0 or not backup_dir.is_dir():
        return []
    regex = re.compile(r"^[A-Za-z0-9_]+-\d{8}T\d{6}Z\.db$")
    candidates = sorted(
        [p for p in backup_dir.iterdir() if p.is_file() and regex.match(p.name)],
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    removed = []
    for path in candidates[int(keep):]:
        for target in (path, Path(str(path) + ".manifest.json")):
            if target.exists():
                try:
                    target.unlink()
                    removed.append(str(target))
                except OSError:
                    pass
    return removed


def maintenance(backup_dir, dbs=None, skip_backup=False, deep=False, timeout=240, dsn="", retain=0):
    report = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "host": os.uname().nodename,
              "databases": [], "postgres": {"skipped": True, "reason": "no MESH_CONTROL_DSN"},
              "ok": True}
    targets = list(dbs) if dbs else default_databases()
    for db in targets:
        entry = {"path": str(db), "ok": False}
        before = sqlite_check(db, deep=deep)
        entry["before"] = before
        if not before.get("exists"):
            entry["error"] = "missing"
            report["ok"] = False
            report["databases"].append(entry)
            continue
        current = before
        if not before.get("ok") and before.get("integrity") == "malformed" and before.get("size_bytes", 0) <= 64 * 1024 * 1024:
            say("recovering malformed %s (backup)..." % db)
            try:
                rec = sqlite_recover(db, backup_dir, timeout=timeout)
                entry["recovered"] = rec
                current = sqlite_check(db, deep=deep)
                entry["after_recovery"] = current
            except Exception as exc:
                entry["recovery_error"] = str(exc)
                current = before
        if current.get("ok"):
            if not skip_backup:
                say("backing up %s (%.1f MiB)..." % (db, current.get("size_mb", 0.0)))
                try:
                    manifest = sqlite_backup(db, backup_dir, deep_check=False)
                    entry["backup"] = manifest
                    entry["ok"] = True
                except Exception as exc:
                    entry["backup_error"] = str(exc)
                    entry["ok"] = False
            else:
                entry["backup"] = "skipped (--no-backup)"
                entry["ok"] = True
        else:
            entry["error"] = current.get("error") or current.get("integrity")
            entry["ok"] = False
        if not entry["ok"]:
            report["ok"] = False
        report["databases"].append(entry)
    if dsn:
        try:
            pg_check = postgres_check(dsn)
            pg_init = postgres_init(dsn, apply=True)
            pg_backup = postgres_backup(dsn, backup_dir)
            report["postgres"] = {"skipped": False, "check": pg_check, "init": pg_init,
                                  "backup": pg_backup, "ok": bool(pg_check.get("ok")) and bool(pg_init.get("ok"))}
            if not report["postgres"]["ok"]:
                report["ok"] = False
        except Exception as exc:
            report["postgres"] = {"skipped": False, "ok": False, "error": str(exc)}
            report["ok"] = False
    report["pruned"] = prune_old_backups(backup_dir, retain)
    report_path = REPO / "data/observability/db-maintenance.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(report_path, 0o644)
    return report


def self_test():
    fails = 0

    def check(name, cond):
        nonlocal fails
        if cond:
            print("PASS %s" % name)
        else:
            print("FAIL %s" % name)
            fails += 1

    check("redacts postgres password",
          "secret" not in redact_dsn("postgresql://user:secret@host/db"))
    check("schema file exists", SCHEMA_SQL.is_file())
    sql = SCHEMA_SQL.read_text(encoding="utf-8") if SCHEMA_SQL.is_file() else ""
    for table in ("nodes", "interfaces", "identities", "enrollment_tokens", "port_registry",
                  "secret_rotation_metadata", "audit_events", "peer_health_events", "backup_runs"):
        check("schema table " + table, ("CREATE TABLE IF NOT EXISTS " + table) in sql)
    check("schema has inet/jsonb/timestamptz", all(x in sql for x in ("inet", "jsonb", "timestamptz")))
    check("schema stores no secret value column", "secret_value" not in sql.lower() and "password" not in sql.lower())
    with tempfile.TemporaryDirectory(prefix="db-ops-selftest.") as tmp:
        db = Path(tmp) / "sample.db"
        con = sqlite3.connect(str(db))
        con.execute("create table sample(id integer primary key, v text)")
        con.execute("insert into sample values(1, 'hello')")
        con.commit()
        con.close()
        result = sqlite_check(db)
        check("sqlite check healthy", result["ok"] and result["integrity"] == "ok")
        manifest = sqlite_backup(db, Path(tmp) / "backups")
        check("sqlite backup exists", Path(manifest["backup"]).is_file())
        check("sqlite backup manifest sha", len(manifest["sha256"]) == 64)
        backup_check = sqlite_check(manifest["backup"])
        check("sqlite backup verified", backup_check["ok"])
        out = run(["sqlite3", manifest["backup"], "select v from sample"], timeout=10)
        check("sqlite backup content", out[0] == 0 and out[1].strip() == "hello")
        corrupt = Path(tmp) / "corrupt.db"
        corrupt.write_bytes(b"not-a-sqlite-database")
        bad = sqlite_check(corrupt)
        check("malformed sqlite detected", not bad["ok"] and bad.get("integrity") == "malformed")
        pdir = Path(tmp) / "prune"
        pdir.mkdir()
        for stamp in ("20260101T000000Z", "20260102T000000Z", "20260103T000000Z", "20260104T000000Z"):
            (pdir / ("sample-" + stamp + ".db")).write_text("x", encoding="utf-8")
        removed = prune_old_backups(pdir, 2)
        kept = sorted(x.name for x in pdir.glob("sample-*.db"))
        check("retention keeps newest 2", len(kept) == 2 and len(removed) == 2 and kept == ["sample-20260103T000000Z.db", "sample-20260104T000000Z.db"])
        recovered = sqlite_recover(db, Path(tmp) / "recover-backups", timeout=30)
        post = sqlite_check(db)
        check("sqlite recover pipeline", post["ok"] and recovered["recovered"]["ok"] and
              Path(recovered["corrupt_backup"]).is_file())
    psql = shutil.which("psql")
    check("postgres client presence", bool(psql))
    if psql:
        rc, out, err = run([psql, "--version"], timeout=10)
        check("psql version query", rc == 0 and "psql" in out.lower())
    print("result: %s" % ("PASS" if fails == 0 else "FAIL"))
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--backup", action="store_true")
    ap.add_argument("--recover", action="store_true")
    ap.add_argument("--postgres-check", action="store_true")
    ap.add_argument("--postgres-init", action="store_true")
    ap.add_argument("--postgres-backup", action="store_true")
    ap.add_argument("--postgres-live-test", action="store_true")
    ap.add_argument("--maintenance", action="store_true")
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--retain", type=int, default=0, help="prune older db-ops backups per database, keeping N")
    ap.add_argument("--db", action="append", default=[])
    ap.add_argument("--backup-dir", default=str(DEFAULT_BACKUP_DIR))
    ap.add_argument("--dsn", default=os.environ.get("MESH_CONTROL_DSN") or "")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    if args.maintenance:
        report = maintenance(Path(args.backup_dir), [Path(x) for x in args.db] if args.db else None,
                             skip_backup=args.no_backup, deep=args.deep, timeout=args.timeout, dsn=args.dsn,
                             retain=args.retain)
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            for item in report.get("databases", []):
                say("%s ok=%s%s" % (
                    item["path"], item["ok"],
                    (" backup=" + item.get("backup", {}).get("backup", "")) if isinstance(item.get("backup"), dict) else ""))
            pg = report.get("postgres", {})
            if pg.get("skipped"):
                say("postgres skipped: %s" % pg.get("reason", ""))
            else:
                say("postgres ok=%s backup=%s" % (pg.get("ok"), (pg.get("backup") or {}).get("backup")))
            say("report=%s" % (REPO / "data/observability/db-maintenance.json"))
            say("result: %s" % ("PASS" if report.get("ok") else "FAIL"))
        return 0 if report.get("ok") else 1
    if args.postgres_live_test:
        result = postgres_live_test()
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            say("postgres live test: %s%s" % (
                "PASS" if result.get("ok") else "FAIL",
                "" if result.get("ok") else " " + str(result.get("error") or result)))
        return 0 if result.get("ok") else 1
    if args.recover:
        if len(args.db) != 1:
            say("--recover requires exactly one --db PATH")
            return 2
        if not args.apply:
            say("dry-run: would back up corrupt %s and recover with sqlite3 .recover; pass --apply" % args.db[0])
            return 0
        try:
            result = sqlite_recover(args.db[0], Path(args.backup_dir), timeout=args.timeout)
            print(json.dumps(result, indent=2, sort_keys=True) if args.json else
                  "recovered %s (backup=%s tables=%d quick_check=%s)" % (
                      result["source"], result["corrupt_backup"],
                      result["recovered"].get("table_count", 0), result["recovered"].get("integrity")))
            return 0
        except Exception as exc:
            say("recover FAILED: %s" % exc)
            return 1
    if args.backup:
        dbs = [Path(x) for x in args.db] if args.db else default_databases()
        manifests = []
        failed = 0
        for db in dbs:
            try:
                compressed = sqlite_backup(db, Path(args.backup_dir), deep_check=args.deep)
                manifests.append(compressed)
                say("backup %s -> %s sha256=%s" % (db, compressed["backup"], compressed["sha256"][:16]))
            except Exception as exc:
                failed += 1
                say("backup FAIL %s: %s" % (db, exc))
        if args.json:
            print(json.dumps(manifests, indent=2, sort_keys=True))
        return 0 if failed == 0 else 1
    if args.postgres_check:
        result = postgres_check(args.dsn)
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        elif result.get("skipped"):
            say("postgres skipped: %s" % result.get("note", ""))
        elif result.get("ok"):
            say("postgres dsn=%s %s public_tables=%s" % (
                result.get("dsn"), result.get("server", ""), result.get("public_tables")))
        else:
            say("postgres check FAILED: %s" % result.get("error", ""))
        return 0 if result.get("skipped") or result.get("ok") else 1
    if args.postgres_init:
        if not args.apply:
            try:
                result = postgres_init(args.dsn, apply=False)
                print(json.dumps(result, indent=2, sort_keys=True) if args.json else
                      "dry-run: would apply %s to dsn=%s tables=%d" % (
                          result["schema"], result["dsn"], len(result["expected_tables"])))
                return 0
            except Exception as exc:
                say(str(exc))
                return 2
        try:
            result = postgres_init(args.dsn, apply=True)
            print(json.dumps(result, indent=2, sort_keys=True) if args.json else
                  "schema applied dsn=%s tables=%s/%s ok=%s" % (
                      result["dsn"], result.get("found_count"), result.get("expected_count"), result.get("ok")))
            return 0 if result.get("ok") else 1
        except Exception as exc:
            say("postgres-init FAILED: %s" % exc)
            return 1
    if args.postgres_backup:
        try:
            result = postgres_backup(args.dsn, Path(args.backup_dir))
            print(json.dumps(result, indent=2, sort_keys=True) if args.json else
                  "postgres backup=%s size=%s sha256=%s verified=%s" % (
                      result["backup"], result["size_bytes"], result["sha256"][:16], result["verified"]))
            return 0
        except Exception as exc:
            say("postgres-backup FAILED: %s" % exc)
            return 1
    dbs = [Path(x) for x in args.db] if args.db else default_databases()
    results = [sqlite_check(db, deep=args.deep) for db in dbs]
    if args.json:
        print(json.dumps(results, indent=2, sort_keys=True))
    else:
        for item in results:
            say("%-55s ok=%s size_mb=%s integrity=%s tables=%s%s" % (
                item["path"], item["ok"], item.get("size_mb"), item.get("integrity"),
                item.get("table_count"),
                (" error=" + item["error"]) if item.get("error") else ""))
    return 0 if all(item["ok"] for item in results) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("[db-ops] cancelled by user (SIGINT); partial backups removed; originals unchanged", file=sys.stderr, flush=True)
        sys.exit(130)
