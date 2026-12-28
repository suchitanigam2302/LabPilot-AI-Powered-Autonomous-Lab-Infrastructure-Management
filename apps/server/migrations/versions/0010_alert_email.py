"""Who gets alerts by email, and what was already sent."""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

UPGRADE = """
CREATE TABLE notification_settings (
    org_id uuid NOT NULL REFERENCES organizations,
    user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
    -- Null: not chosen, so the role decides.
    critical boolean,
    summary boolean,
    -- Null: every lab that the person may see. Never widens access.
    lab_ids uuid[] CHECK (cardinality(lab_ids) BETWEEN 1 AND 500),
    quiet_from time,
    quiet_to time,
    -- Null: the time zone of their first lab.
    timezone text,
    critical_sent_at timestamptz,
    summary_sent_on date,
    PRIMARY KEY (org_id, user_id),
    CHECK ((quiet_from IS NULL) = (quiet_to IS NULL)),
    CHECK (quiet_from <> quiet_to)
);

-- One row for each person and alert, so nobody hears of the same alert twice.
CREATE TABLE alert_emails (
    org_id uuid NOT NULL,
    alert_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
    batch_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (alert_id, user_id),
    FOREIGN KEY (org_id, alert_id) REFERENCES alerts (org_id, id) ON DELETE CASCADE
);
CREATE INDEX alert_emails_batch ON alert_emails (batch_id);
CREATE INDEX alert_emails_age ON alert_emails (org_id, created_at);

ALTER TABLE notification_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE notification_settings FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON notification_settings
    USING (org_id = current_org_id()) WITH CHECK (org_id = current_org_id());
ALTER TABLE alert_emails ENABLE ROW LEVEL SECURITY;
ALTER TABLE alert_emails FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON alert_emails
    USING (org_id = current_org_id()) WITH CHECK (org_id = current_org_id());

-- The worker may not read accounts. This says only who can get email here.
CREATE FUNCTION members_with_email() RETURNS SETOF uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT u.id FROM users u WHERE u.status = 'active' AND u.email_verified_at IS NOT NULL
        AND EXISTS (SELECT 1 FROM role_assignments r
            WHERE r.user_id = u.id AND r.org_id = current_org_id()) $$;
REVOKE ALL ON FUNCTION members_with_email FROM PUBLIC;
GRANT EXECUTE ON FUNCTION members_with_email TO app_worker;

GRANT SELECT ON notification_settings TO app_api, app_worker;
GRANT INSERT (org_id, user_id, critical, summary, lab_ids, quiet_from, quiet_to, timezone),
    UPDATE (critical, summary, lab_ids, quiet_from, quiet_to, timezone)
    ON notification_settings TO app_api;
GRANT INSERT (org_id, user_id, critical_sent_at, summary_sent_on),
    UPDATE (critical_sent_at, summary_sent_on) ON notification_settings TO app_worker;
GRANT SELECT, INSERT, DELETE ON alert_emails TO app_worker;
"""

DOWNGRADE = """
DROP FUNCTION members_with_email;
DROP TABLE alert_emails, notification_settings;
"""


def run(script: str) -> None:
    connection = op.get_bind().connection
    connection.run_async(lambda raw: raw.execute(script))  # type: ignore[attr-defined]


def upgrade() -> None:
    run(UPGRADE)


def downgrade() -> None:
    run(DOWNGRADE)
