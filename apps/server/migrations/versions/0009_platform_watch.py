"""What the platform team needs to notice its own failures. Holds no tenant's data."""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

UPGRADE = """
-- When a part of the platform last did its work.
CREATE TABLE platform_marks (
    name text PRIMARY KEY CHECK (name IN ('worker', 'backup')),
    marked_at timestamptz NOT NULL DEFAULT now()
);

-- Counts of unexpected errors. Only the type and the place in our code: messages can
-- contain names, addresses or other people's data.
CREATE TABLE error_reports (
    component text NOT NULL CHECK (component IN ('api', 'worker')),
    kind text NOT NULL CHECK (length(kind) <= 100),
    place text NOT NULL CHECK (length(place) <= 200),
    period timestamptz NOT NULL,
    count integer NOT NULL CHECK (count > 0),
    -- Leads to the full entry in the log.
    last_reference text CHECK (length(last_reference) <= 64),
    PRIMARY KEY (period, component, kind, place)
);

GRANT SELECT, INSERT, UPDATE ON platform_marks TO app_worker;
GRANT SELECT, INSERT, UPDATE ON error_reports TO app_api, app_worker;

-- One row of totals over all organizations. It names none of them.
CREATE FUNCTION platform_status() RETURNS TABLE (
    worker_seconds double precision, backup_seconds double precision, api_errors bigint,
    worker_errors bigint, job_seconds double precision, failed_jobs bigint,
    evaluation_seconds double precision, computers bigint, silent bigint,
    silent_organizations bigint, database_bytes bigint
)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    WITH recent AS (
        -- Computers that worked during the last hour and did not say goodbye.
        SELECT c.org_id, c.last_seen_at < now() - interval '10 minutes' AS silent
        FROM computers c JOIN organizations o ON o.id = c.org_id
        WHERE c.status = 'active' AND c.shut_down_at IS NULL
            AND c.last_seen_at > now() - interval '1 hour'
            AND o.status = 'active' AND o.monitoring_enabled
    )
    SELECT
        (SELECT extract(epoch FROM now() - marked_at) FROM platform_marks WHERE name = 'worker'),
        (SELECT extract(epoch FROM now() - marked_at) FROM platform_marks WHERE name = 'backup'),
        (SELECT COALESCE(sum(count), 0) FROM error_reports
            WHERE component = 'api' AND period > now() - interval '15 minutes'),
        (SELECT COALESCE(sum(count), 0) FROM error_reports
            WHERE component = 'worker' AND period > now() - interval '15 minutes'),
        (SELECT extract(epoch FROM now() - min(GREATEST(run_after, locked_until))) FROM jobs
            WHERE (status = 'queued' AND run_after < now())
                OR (status = 'running' AND locked_until < now())),
        (SELECT count(*) FROM jobs
            WHERE status = 'failed' AND updated_at > now() - interval '1 hour'),
        (SELECT extract(epoch FROM now() - min(LEAST(COALESCE(health_checked_at, created_at),
                COALESCE(alerts_checked_at, created_at))))
            FROM organizations WHERE status = 'active' AND monitoring_enabled),
        (SELECT count(*) FROM recent),
        (SELECT count(*) FROM recent WHERE silent),
        (SELECT count(DISTINCT org_id) FROM recent WHERE silent),
        pg_database_size(current_database())
$$;

CREATE FUNCTION delete_old_error_reports() RETURNS void
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ DELETE FROM error_reports WHERE period < now() - interval '30 days' $$;

REVOKE ALL ON FUNCTION platform_status, delete_old_error_reports FROM PUBLIC;
GRANT EXECUTE ON FUNCTION platform_status, delete_old_error_reports TO app_worker;
"""

DOWNGRADE = """
DROP FUNCTION platform_status, delete_old_error_reports;
DROP TABLE platform_marks, error_reports;
"""


def run(script: str) -> None:
    connection = op.get_bind().connection
    connection.run_async(lambda raw: raw.execute(script))  # type: ignore[attr-defined]


def upgrade() -> None:
    run(UPGRADE)


def downgrade() -> None:
    run(DOWNGRADE)
