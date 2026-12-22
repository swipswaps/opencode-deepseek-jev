-- control_plane_v1.sql — PostgreSQL control-plane schema (no secret values).
-- Apply with scripts/db-ops.py --postgres-init --dsn ... --apply.

BEGIN;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version integer PRIMARY KEY,
    name text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS nodes (
    id text PRIMARY KEY,
    name text NOT NULL,
    mesh_ip inet NOT NULL UNIQUE,
    hostname text,
    lifecycle text NOT NULL DEFAULT 'planned'
        CHECK (lifecycle IN ('planned', 'enrolling', 'active', 'degraded', 'offline', 'retired')),
    role text,
    owner text,
    desired_state jsonb NOT NULL DEFAULT '{}'::jsonb,
    observed_state jsonb NOT NULL DEFAULT '{}'::jsonb,
    notes text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS interfaces (
    id bigserial PRIMARY KEY,
    node_id text NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    iface text NOT NULL,
    kind text,
    permanent_mac text,
    driver text,
    observed_state jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (node_id, iface)
);

CREATE TABLE IF NOT EXISTS identities (
    node_id text PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
    ssh_host_key_fingerprint text,
    ssh_host_key_type text,
    nebula_cert_serial text,
    nebula_cert_expires_at timestamptz,
    rustdesk_id text,
    rustdesk_version text,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS enrollment_tokens (
    id text PRIMARY KEY,
    node_id text REFERENCES nodes(id) ON DELETE SET NULL,
    token_hash text NOT NULL UNIQUE,
    created_by text,
    expires_at timestamptz NOT NULL,
    single_use boolean NOT NULL DEFAULT true,
    used_at timestamptz,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS enrollment_tokens_live_idx
    ON enrollment_tokens (expires_at)
    WHERE used_at IS NULL AND revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS port_registry (
    id bigserial PRIMARY KEY,
    host text NOT NULL,
    service text NOT NULL,
    container text,
    protocol text NOT NULL CHECK (protocol IN ('tcp', 'udp')),
    port integer NOT NULL CHECK (port BETWEEN 1 AND 65535),
    bind_address text NOT NULL DEFAULT '0.0.0.0',
    owner text,
    status text NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'in_use', 'conflict', 'retired')),
    conflict_note text,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (host, protocol, port, bind_address)
);

CREATE TABLE IF NOT EXISTS secret_rotation_metadata (
    id bigserial PRIMARY KEY,
    secret_name text NOT NULL UNIQUE,
    backend text NOT NULL,
    scope text NOT NULL,
    owner text,
    last_rotated_at timestamptz,
    next_rotation_at timestamptz,
    last_status text NOT NULL DEFAULT 'unknown',
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit_events (
    id bigserial PRIMARY KEY,
    ts timestamptz NOT NULL DEFAULT now(),
    actor text,
    action text NOT NULL,
    target text,
    details jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS audit_events_ts_idx ON audit_events (ts DESC);

CREATE TABLE IF NOT EXISTS peer_health_events (
    id bigserial PRIMARY KEY,
    ts timestamptz NOT NULL DEFAULT now(),
    mesh_ip inet NOT NULL,
    status text NOT NULL CHECK (status IN ('healthy', 'degraded', 'down', 'unknown')),
    rtt_ms numeric(10, 2),
    fail_streak integer NOT NULL DEFAULT 0,
    details jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS peer_health_events_ip_ts_idx ON peer_health_events (mesh_ip, ts DESC);

CREATE TABLE IF NOT EXISTS backup_runs (
    id bigserial PRIMARY KEY,
    ts timestamptz NOT NULL DEFAULT now(),
    backend text NOT NULL CHECK (backend IN ('sqlite', 'postgres')),
    database_name text NOT NULL,
    path text NOT NULL,
    sha256 text,
    size_bytes bigint,
    verified boolean NOT NULL DEFAULT false,
    details jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS nodes_updated_at ON nodes;
CREATE TRIGGER nodes_updated_at BEFORE UPDATE ON nodes
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
DROP TRIGGER IF EXISTS interfaces_updated_at ON interfaces;
CREATE TRIGGER interfaces_updated_at BEFORE UPDATE ON interfaces
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
DROP TRIGGER IF EXISTS port_registry_updated_at ON port_registry;
CREATE TRIGGER port_registry_updated_at BEFORE UPDATE ON port_registry
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();
DROP TRIGGER IF EXISTS secret_rotation_updated_at ON secret_rotation_metadata;
CREATE TRIGGER secret_rotation_updated_at BEFORE UPDATE ON secret_rotation_metadata
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

INSERT INTO schema_migrations (version, name)
VALUES (1, 'control_plane_v1')
ON CONFLICT (version) DO NOTHING;

COMMIT;
