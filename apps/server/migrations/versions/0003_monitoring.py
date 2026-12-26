"""Computers, agent credentials, metrics, snapshots, health findings and switches."""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TENANT_TABLES = (
    "computers",
    "enrollment_tokens",
    "agent_credentials",
    "metric_samples",
    "metric_rollups_hourly",
    "computer_snapshots",
    "health_findings",
    "monitoring_pauses",
    "process_monitoring_selections",
)

TABLES = """
CREATE TABLE computers (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    lab_id uuid NOT NULL,
    hostname text NOT NULL CHECK (length(hostname) BETWEEN 1 AND 255),
    display_name text CHECK (length(display_name) BETWEEN 1 AND 100),
    os_family text NOT NULL CHECK (os_family IN ('windows', 'linux')),
    os_version text NOT NULL CHECK (length(os_version) <= 255),
    agent_version text NOT NULL CHECK (length(agent_version) <= 255),
    fingerprint_hash text NOT NULL,
    -- When a different computer last used this one's credential.
    identity_conflict_at timestamptz,
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    boot_time timestamptz,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id),
    FOREIGN KEY (org_id, lab_id) REFERENCES labs (org_id, id)
);
CREATE INDEX computers_lab ON computers (org_id, lab_id, status);
CREATE UNIQUE INDEX computers_fingerprint
    ON computers (org_id, fingerprint_hash) WHERE status = 'active';

CREATE TABLE enrollment_tokens (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    lab_id uuid NOT NULL,
    token_hash bytea NOT NULL UNIQUE,
    max_uses integer NOT NULL CHECK (max_uses BETWEEN 1 AND 500),
    used_count integer NOT NULL DEFAULT 0 CHECK (used_count BETWEEN 0 AND max_uses),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    created_by uuid NOT NULL REFERENCES users,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (expires_at <= created_at + interval '7 days'),
    FOREIGN KEY (org_id, lab_id) REFERENCES labs (org_id, id)
);
CREATE INDEX enrollment_tokens_lab ON enrollment_tokens (org_id, lab_id);

CREATE TABLE agent_credentials (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    computer_id uuid NOT NULL,
    token_hash bytea NOT NULL UNIQUE,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id)
);
CREATE INDEX agent_credentials_computer ON agent_credentials (computer_id);

-- One row per computer and minute. The key also removes repeated uploads.
CREATE TABLE metric_samples (
    org_id uuid NOT NULL,
    computer_id uuid NOT NULL,
    ts timestamptz NOT NULL,
    cpu_percent real CHECK (cpu_percent BETWEEN 0 AND 100),
    memory_percent real CHECK (memory_percent BETWEEN 0 AND 100),
    disk_max_percent real CHECK (disk_max_percent BETWEEN 0 AND 100),
    volumes jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(volumes) = 'array'),
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (computer_id, ts),
    CHECK (ts = date_trunc('minute', ts, 'UTC')),
    FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id)
) PARTITION BY RANGE (ts);
CREATE INDEX metric_samples_org ON metric_samples (org_id, ts);

CREATE TABLE metric_rollups_hourly (
    org_id uuid NOT NULL,
    computer_id uuid NOT NULL,
    hour timestamptz NOT NULL,
    sample_count integer NOT NULL,
    cpu_avg real, cpu_max real,
    memory_avg real, memory_max real,
    disk_avg real, disk_max real,
    PRIMARY KEY (computer_id, hour),
    FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id)
) PARTITION BY RANGE (hour);

CREATE TABLE computer_snapshots (
    org_id uuid NOT NULL,
    computer_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('inventory', 'system_processes')),
    data jsonb NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (computer_id, kind),
    FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id)
);

CREATE TABLE health_findings (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL,
    computer_id uuid NOT NULL,
    kind text NOT NULL CHECK (length(kind) <= 50),
    severity text NOT NULL CHECK (severity IN ('warning', 'critical')),
    value real,
    opened_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id)
);
CREATE UNIQUE INDEX health_findings_open
    ON health_findings (computer_id, kind) WHERE resolved_at IS NULL;
CREATE INDEX health_findings_history ON health_findings (computer_id, opened_at DESC);

CREATE TABLE monitoring_pauses (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    started_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz CHECK (ended_at >= started_at),
    started_by uuid NOT NULL REFERENCES users,
    ended_by uuid REFERENCES users,
    reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 500)
);
CREATE UNIQUE INDEX monitoring_pauses_open ON monitoring_pauses (org_id) WHERE ended_at IS NULL;

CREATE TABLE process_monitoring_selections (
    org_id uuid NOT NULL REFERENCES organizations,
    process_key text NOT NULL CHECK (process_key ~ '^[a-z_]{1,50}$'),
    selected_by uuid NOT NULL REFERENCES users,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, process_key)
);

ALTER TABLE login_attempts DROP CONSTRAINT login_attempts_kind_check;
ALTER TABLE login_attempts ADD CONSTRAINT login_attempts_kind_check
    CHECK (kind IN ('password', 'mfa', 'register', 'enroll'));
"""

FUNCTIONS = """
CREATE FUNCTION find_enrollment_token(p_token_hash bytea)
    RETURNS TABLE (id uuid, org_id uuid, lab_id uuid, org_status text, monitoring_enabled boolean)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT t.id, t.org_id, t.lab_id, o.status, o.monitoring_enabled
        FROM enrollment_tokens t JOIN organizations o ON o.id = t.org_id
        WHERE t.token_hash = p_token_hash AND t.revoked_at IS NULL AND t.expires_at > now()
            AND t.used_count < t.max_uses $$;

CREATE FUNCTION find_agent(p_token_hash bytea)
    RETURNS TABLE (computer_id uuid, org_id uuid, fingerprint_hash text, org_status text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT c.id, c.org_id, c.fingerprint_hash, o.status
        FROM agent_credentials a
        JOIN computers c ON c.id = a.computer_id JOIN organizations o ON o.id = a.org_id
        WHERE a.token_hash = p_token_hash AND a.revoked_at IS NULL AND c.status = 'active' $$;

-- Creates upcoming partitions and drops expired ones. Takes no arguments, so a
-- caller cannot choose what to delete.
CREATE FUNCTION maintain_metric_partitions() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
DECLARE
    today timestamp := date_trunc('day', now() AT TIME ZONE 'UTC');
    first timestamp;
    part text;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('metric-partitions', 0));
    FOR first IN SELECT generate_series(today - interval '2 days', today + interval '7 days',
            interval '1 day') LOOP
        part := 'metric_samples_' || to_char(first, 'YYYYMMDD');
        IF to_regclass('public.' || part) IS NULL THEN
            EXECUTE format('CREATE TABLE public.%I PARTITION OF public.metric_samples '
                'FOR VALUES FROM (%L) TO (%L)', part,
                first AT TIME ZONE 'UTC', (first + interval '1 day') AT TIME ZONE 'UTC');
            EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY, '
                'FORCE ROW LEVEL SECURITY', part);
        END IF;
    END LOOP;
    FOR first IN SELECT generate_series(date_trunc('month', today - interval '2 days'),
            date_trunc('month', today + interval '1 month'), interval '1 month') LOOP
        part := 'metric_rollups_' || to_char(first, 'YYYYMM');
        IF to_regclass('public.' || part) IS NULL THEN
            EXECUTE format('CREATE TABLE public.%I PARTITION OF public.metric_rollups_hourly '
                'FOR VALUES FROM (%L) TO (%L)', part,
                first AT TIME ZONE 'UTC', (first + interval '1 month') AT TIME ZONE 'UTC');
            EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY, '
                'FORCE ROW LEVEL SECURITY', part);
        END IF;
    END LOOP;
    -- Raw samples are kept for 14 days and hourly summaries for 13 months.
    FOR part IN
        SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
        WHERE CASE i.inhparent
            WHEN 'public.metric_samples'::regclass THEN
                to_date(right(c.relname, 8), 'YYYYMMDD') < today - interval '14 days'
            WHEN 'public.metric_rollups_hourly'::regclass THEN
                to_date(right(c.relname, 6), 'YYYYMM')
                    < date_trunc('month', today) - interval '13 months'
            ELSE false END
    LOOP
        EXECUTE format('DROP TABLE public.%I', part);
    END LOOP;
END $$;

CREATE FUNCTION delete_finished_jobs() RETURNS void
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ DELETE FROM jobs WHERE (status = 'succeeded' AND updated_at < now() - interval '1 hour')
        OR (status = 'failed' AND updated_at < now() - interval '30 days') $$;

REVOKE ALL ON FUNCTION find_enrollment_token, find_agent, maintain_metric_partitions,
    delete_finished_jobs FROM PUBLIC;
"""

GRANTS = """
-- For the lookup functions above, which run as app_migrator.
CREATE POLICY lookup ON enrollment_tokens FOR SELECT TO app_migrator USING (true);
CREATE POLICY lookup ON agent_credentials FOR SELECT TO app_migrator USING (true);
CREATE POLICY lookup ON computers FOR SELECT TO app_migrator USING (true);

GRANT SELECT, INSERT ON computers, enrollment_tokens, agent_credentials TO app_api;
GRANT UPDATE (lab_id, hostname, display_name, os_version, agent_version, identity_conflict_at,
    last_seen_at, boot_time, status, updated_at) ON computers TO app_api;
GRANT UPDATE (used_count, revoked_at) ON enrollment_tokens TO app_api;
GRANT UPDATE (revoked_at) ON agent_credentials TO app_api;
GRANT SELECT, INSERT ON metric_samples TO app_api;
GRANT SELECT ON metric_rollups_hourly TO app_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON computer_snapshots TO app_api;
GRANT SELECT, UPDATE (resolved_at) ON health_findings TO app_api;
GRANT SELECT, INSERT, UPDATE (ended_at, ended_by) ON monitoring_pauses TO app_api;
GRANT SELECT, INSERT, DELETE ON process_monitoring_selections TO app_api;
GRANT UPDATE (monitoring_enabled, process_monitoring_enabled) ON organizations TO app_api;
GRANT EXECUTE ON FUNCTION find_enrollment_token, find_agent TO app_api;

GRANT SELECT ON computers, metric_samples, computer_snapshots, monitoring_pauses,
    process_monitoring_selections TO app_worker;
GRANT SELECT, INSERT, UPDATE ON metric_rollups_hourly TO app_worker;
GRANT SELECT, INSERT, UPDATE (severity, value, resolved_at) ON health_findings TO app_worker;
GRANT EXECUTE ON FUNCTION maintain_metric_partitions, delete_finished_jobs TO app_worker;
"""


def run(script: str) -> None:
    connection = op.get_bind().connection
    connection.run_async(lambda raw: raw.execute(script))  # type: ignore[attr-defined]


def upgrade() -> None:
    run(TABLES)
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (org_id = current_org_id()) WITH CHECK (org_id = current_org_id())"
        )
    run(FUNCTIONS)
    run(GRANTS)
    op.execute("SELECT maintain_metric_partitions()")


def downgrade() -> None:
    run(
        f"""
        REVOKE UPDATE (monitoring_enabled, process_monitoring_enabled)
            ON organizations FROM app_api;
        DROP FUNCTION find_enrollment_token, find_agent, maintain_metric_partitions,
            delete_finished_jobs;
        DROP TABLE {", ".join(reversed(TENANT_TABLES))};
        DELETE FROM login_attempts WHERE kind = 'enroll';
        ALTER TABLE login_attempts DROP CONSTRAINT login_attempts_kind_check;
        ALTER TABLE login_attempts ADD CONSTRAINT login_attempts_kind_check
            CHECK (kind IN ('password', 'mfa', 'register'));
        """  # noqa: S608 - fixed table names
    )
