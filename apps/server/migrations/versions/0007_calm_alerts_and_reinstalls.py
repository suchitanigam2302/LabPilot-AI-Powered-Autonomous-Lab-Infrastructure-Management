"""Unknown opening hours, normal shutdowns, one alert per lab outage, and reinstalled computers."""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# Runs a script for each organization, because the owner is subject to row-level security too.
EACH_ORGANIZATION = """
DO $$
DECLARE
    org uuid;
BEGIN
    FOR org IN SELECT id FROM organizations LOOP
        PERFORM set_config('app.org_id', org::text, true);
        {script}
    END LOOP;
    PERFORM set_config('app.org_id', '', true);
END $$;
"""

DEFAULT_RULES = """
CREATE OR REPLACE FUNCTION create_default_alert_rules() RETURNS void LANGUAGE sql
    SET search_path = pg_catalog, public
AS $$
    INSERT INTO alert_rules (org_id, name, metric, threshold, recovery_threshold, service_key,
        duration_minutes, severity)
    VALUES
        (current_org_id(), 'Processor busy', 'cpu_percent', 90, 80, NULL, 10, 'warning'),
        (current_org_id(), 'Memory nearly full', 'memory_percent', 90, 85, NULL, 10, 'warning'),
        (current_org_id(), 'Drive nearly full', 'disk_max_percent', 90, 85, NULL, 10, 'warning'),
        (current_org_id(), 'Computer offline', 'offline', NULL, NULL, NULL, 10, '{offline}'),
        (current_org_id(), 'Antivirus engine stopped', 'service_down', NULL, NULL,
            'antimalware_engine', 5, 'critical')
$$;
"""

UPGRADE = """
-- Null: nobody has said when the lab is open, so silence means nothing yet.
-- An empty schedule now always means that someone chose "always open".
ALTER TABLE labs ALTER COLUMN operating_hours DROP DEFAULT,
    ALTER COLUMN operating_hours DROP NOT NULL;

-- Set when the agent says goodbye, and cleared by its next heartbeat.
ALTER TABLE computers ADD COLUMN shut_down_at timestamptz;
GRANT UPDATE (shut_down_at, os_family) ON computers TO app_api;

-- An alert is about one computer, or about a whole lab that went silent.
ALTER TABLE alerts ALTER COLUMN computer_id DROP NOT NULL,
    ADD COLUMN lab_id uuid,
    ADD CONSTRAINT alerts_lab_fk FOREIGN KEY (org_id, lab_id) REFERENCES labs (org_id, id),
    ADD CONSTRAINT alerts_subject CHECK (num_nonnulls(computer_id, lab_id) = 1),
    DROP CONSTRAINT alerts_resolution_check,
    ADD CONSTRAINT alerts_resolution_check CHECK (resolution IN
        ('recovered', 'rule_changed', 'monitoring_off', 'computer_retired', 'lab_outage'));
CREATE UNIQUE INDEX alerts_active_lab ON alerts (lab_id, rule_id) WHERE status <> 'resolved';

-- May replace the credential of a computer that is already in the token's lab.
ALTER TABLE enrollment_tokens ADD COLUMN reinstall boolean NOT NULL DEFAULT false;
"""

# A default rule that nobody changed becomes the new default.
ADAPT = """
        UPDATE labs SET operating_hours = NULL WHERE operating_hours = '{}';
        UPDATE alert_rules SET severity = 'warning'
            WHERE metric = 'offline' AND name = 'Computer offline' AND lab_id IS NULL
                AND severity = 'critical' AND updated_at = created_at;
"""

RESTORE = """
        UPDATE labs SET operating_hours = '{}' WHERE operating_hours IS NULL;
        DELETE FROM alerts WHERE computer_id IS NULL;
        UPDATE alerts SET resolution = 'recovered' WHERE resolution = 'lab_outage';
"""

DOWNGRADE = """
ALTER TABLE enrollment_tokens DROP COLUMN reinstall;
ALTER TABLE alerts DROP CONSTRAINT alerts_subject,
    DROP COLUMN lab_id,
    ALTER COLUMN computer_id SET NOT NULL,
    DROP CONSTRAINT alerts_resolution_check,
    ADD CONSTRAINT alerts_resolution_check CHECK (resolution IN
        ('recovered', 'rule_changed', 'monitoring_off', 'computer_retired'));
REVOKE UPDATE (os_family) ON computers FROM app_api;
ALTER TABLE computers DROP COLUMN shut_down_at;
ALTER TABLE labs ALTER COLUMN operating_hours SET DEFAULT '{}',
    ALTER COLUMN operating_hours SET NOT NULL;
"""


def run(script: str) -> None:
    connection = op.get_bind().connection
    connection.run_async(lambda raw: raw.execute(script))  # type: ignore[attr-defined]


def upgrade() -> None:
    run(UPGRADE)
    run(DEFAULT_RULES.format(offline="warning"))
    run(EACH_ORGANIZATION.format(script=ADAPT))


def downgrade() -> None:
    run(EACH_ORGANIZATION.format(script=RESTORE))
    run(DEFAULT_RULES.format(offline="critical"))
    run(DOWNGRADE)
