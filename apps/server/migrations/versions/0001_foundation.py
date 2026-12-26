"""Schema access and the job queue. Tenant tables start in Phase 1."""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA public TO app_api, app_worker, app_dispatcher")
    op.execute(
        """
        CREATE TABLE jobs (
            id uuid PRIMARY KEY DEFAULT uuidv7(),
            queue text NOT NULL CHECK (queue IN ('default', 'ai', 'dispatch')),
            kind text NOT NULL,
            -- Null only for platform-wide jobs. The foreign key arrives with organizations.
            org_id uuid,
            payload jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(payload) = 'object'),
            status text NOT NULL DEFAULT 'queued'
                CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
            run_after timestamptz NOT NULL DEFAULT now(),
            attempts integer NOT NULL DEFAULT 0,
            max_attempts integer NOT NULL DEFAULT 5 CHECK (max_attempts > 0),
            locked_by text,
            locked_until timestamptz,
            last_error text,
            dedupe_key text,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CHECK ((status = 'running') = (locked_by IS NOT NULL AND locked_until IS NOT NULL))
        )
        """
    )
    op.execute(
        "CREATE INDEX jobs_pending ON jobs (queue, run_after, id) "
        "WHERE status IN ('queued', 'running')"
    )
    op.execute(
        "CREATE UNIQUE INDEX jobs_dedupe ON jobs (dedupe_key) WHERE status IN ('queued', 'running')"
    )
    op.execute("GRANT SELECT, INSERT ON jobs TO app_api")
    op.execute("GRANT SELECT, INSERT, UPDATE ON jobs TO app_worker, app_dispatcher")


def downgrade() -> None:
    op.execute("DROP TABLE jobs")
    op.execute("REVOKE USAGE ON SCHEMA public FROM app_api, app_worker, app_dispatcher")
