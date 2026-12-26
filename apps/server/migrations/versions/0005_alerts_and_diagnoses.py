"""Alert rules, alerts and AI diagnoses with a record of everything sent to the AI provider.

The database itself keeps a finished diagnosis from changing, and ties each
diagnosis session to one computer.
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

TENANT_TABLES = ("alert_rules", "alerts", "diagnoses", "diagnosis_steps", "ai_egress_records")

TABLES = """
CREATE TABLE alert_rules (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    -- Null applies to every lab.
    lab_id uuid,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    metric text NOT NULL CHECK (metric IN
        ('cpu_percent', 'memory_percent', 'disk_max_percent', 'offline', 'service_down')),
    threshold real CHECK (threshold BETWEEN 1 AND 100),
    -- Lower than the threshold, so a value near the limit does not flicker.
    recovery_threshold real CHECK (recovery_threshold >= 0 AND recovery_threshold < threshold),
    service_key text CHECK (service_key ~ '^[a-z_]{1,50}$'),
    duration_minutes integer NOT NULL CHECK (duration_minutes BETWEEN 5 AND 60),
    severity text NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
    enabled boolean NOT NULL DEFAULT true,
    -- Kept for the history of old alerts.
    archived_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id),
    CHECK ((metric IN ('offline', 'service_down')) = (threshold IS NULL)),
    CHECK ((threshold IS NULL) = (recovery_threshold IS NULL)),
    CHECK ((metric = 'service_down') = (service_key IS NOT NULL)),
    FOREIGN KEY (org_id, lab_id) REFERENCES labs (org_id, id)
);
CREATE INDEX alert_rules_org ON alert_rules (org_id, id) WHERE archived_at IS NULL;

CREATE TABLE alerts (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL,
    computer_id uuid NOT NULL,
    rule_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acknowledged', 'resolved')),
    -- Copied, so later changes to the rule do not rewrite history.
    severity text NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
    rule_snapshot jsonb NOT NULL CHECK (jsonb_typeof(rule_snapshot) = 'object'),
    trigger_value real,
    last_value real,
    opened_at timestamptz NOT NULL DEFAULT now(),
    acknowledged_at timestamptz,
    acknowledged_by uuid REFERENCES users,
    resolved_at timestamptz,
    resolution text CHECK (resolution IN
        ('recovered', 'rule_changed', 'monitoring_off', 'computer_retired')),
    UNIQUE (org_id, id),
    CHECK ((acknowledged_at IS NULL) = (acknowledged_by IS NULL)),
    CHECK ((status = 'resolved') = (resolved_at IS NOT NULL)),
    CHECK ((status = 'resolved') = (resolution IS NOT NULL)),
    CHECK (status <> 'acknowledged' OR acknowledged_at IS NOT NULL),
    FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id),
    FOREIGN KEY (org_id, rule_id) REFERENCES alert_rules (org_id, id)
);
CREATE UNIQUE INDEX alerts_active ON alerts (computer_id, rule_id) WHERE status <> 'resolved';
CREATE INDEX alerts_open ON alerts (org_id, id DESC) WHERE status <> 'resolved';
CREATE INDEX alerts_list ON alerts (org_id, id DESC);
CREATE INDEX alerts_computer ON alerts (computer_id, id DESC);

CREATE TABLE diagnoses (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL,
    computer_id uuid NOT NULL,
    alert_id uuid,
    requested_by uuid NOT NULL REFERENCES users,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    symptom text NOT NULL CHECK (symptom ~ '^[a-z_]{1,50}$'),
    -- The sanitized text only. What was typed is never stored.
    description text CHECK (length(description) BETWEEN 1 AND 300),
    report jsonb CHECK (jsonb_typeof(report) = 'object'),
    failure_code text CHECK (failure_code ~ '^[a-z_]{1,50}$'),
    provider text,
    model text,
    prompt_version text,
    input_tokens integer NOT NULL DEFAULT 0,
    output_tokens integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz,
    UNIQUE (org_id, id),
    CHECK ((status = 'completed') = (report IS NOT NULL)),
    CHECK ((status = 'failed') = (failure_code IS NOT NULL)),
    CHECK ((status IN ('completed', 'failed')) = (finished_at IS NOT NULL)),
    FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id),
    FOREIGN KEY (org_id, alert_id) REFERENCES alerts (org_id, id)
);
CREATE UNIQUE INDEX diagnoses_active ON diagnoses (computer_id)
    WHERE status IN ('queued', 'running');
CREATE INDEX diagnoses_list ON diagnoses (org_id, id DESC);
CREATE INDEX diagnoses_computer ON diagnoses (computer_id, id DESC);

CREATE TABLE diagnosis_steps (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL,
    diagnosis_id uuid NOT NULL,
    seq integer NOT NULL CHECK (seq > 0),
    tool_name text NOT NULL CHECK (length(tool_name) <= 100),
    arguments jsonb,
    result jsonb,
    outcome text NOT NULL CHECK (outcome IN ('ok', 'error', 'blocked')),
    duration_ms integer NOT NULL CHECK (duration_ms >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (diagnosis_id, seq),
    FOREIGN KEY (org_id, diagnosis_id) REFERENCES diagnoses (org_id, id)
);

-- Exactly what was sent, saved before it is sent.
CREATE TABLE ai_egress_records (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL,
    diagnosis_id uuid NOT NULL,
    seq integer NOT NULL CHECK (seq > 0),
    payload jsonb,
    schema_version integer NOT NULL,
    provider text NOT NULL,
    configured_model text NOT NULL,
    reported_model text CHECK (length(reported_model) <= 100),
    outcome text NOT NULL CHECK (outcome IN ('sent', 'blocked')),
    -- For a blocked request: the rule that stopped it, never the value.
    blocked_rule text CHECK (length(blocked_rule) <= 200),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (diagnosis_id, seq),
    CHECK ((outcome = 'blocked') = (blocked_rule IS NOT NULL)),
    CHECK (outcome = 'sent' OR payload IS NULL),
    FOREIGN KEY (org_id, diagnosis_id) REFERENCES diagnoses (org_id, id)
);
CREATE INDEX ai_egress_records_age ON ai_egress_records (created_at) WHERE payload IS NOT NULL;

-- A diagnosis uses the same sessions as other AI clients, but bound to one computer.
ALTER TABLE mcp_sessions ADD COLUMN diagnosis_id uuid UNIQUE,
    ADD COLUMN computer_id uuid,
    ADD CONSTRAINT mcp_sessions_diagnosis CHECK (
        (diagnosis_id IS NULL) = (computer_id IS NULL)
        AND (diagnosis_id IS NULL OR expires_at <= created_at + interval '10 minutes')),
    ADD CONSTRAINT mcp_sessions_diagnosis_fk
        FOREIGN KEY (org_id, diagnosis_id) REFERENCES diagnoses (org_id, id),
    ADD CONSTRAINT mcp_sessions_computer_fk
        FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id);
"""

FUNCTIONS = """
CREATE FUNCTION guard_diagnosis() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public
AS $$
BEGIN
    IF OLD.status IN ('completed', 'failed') THEN
        RAISE EXCEPTION 'a finished diagnosis cannot be changed';
    END IF;
    IF NEW.status <> OLD.status AND NOT (OLD.status || '>' || NEW.status) = ANY (ARRAY[
        'queued>running', 'queued>failed', 'running>completed', 'running>failed']) THEN
        RAISE EXCEPTION 'a diagnosis cannot go from % to %', OLD.status, NEW.status;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE UPDATE ON diagnoses
    FOR EACH ROW EXECUTE FUNCTION guard_diagnosis();

-- One definition for new organizations and for those that already exist.
CREATE FUNCTION create_default_alert_rules() RETURNS void LANGUAGE sql
    SET search_path = pg_catalog, public
AS $$
    INSERT INTO alert_rules (org_id, name, metric, threshold, recovery_threshold, service_key,
        duration_minutes, severity)
    VALUES
        (current_org_id(), 'Processor busy', 'cpu_percent', 90, 80, NULL, 10, 'warning'),
        (current_org_id(), 'Memory nearly full', 'memory_percent', 90, 85, NULL, 10, 'warning'),
        (current_org_id(), 'Drive nearly full', 'disk_max_percent', 90, 85, NULL, 10, 'warning'),
        (current_org_id(), 'Computer offline', 'offline', NULL, NULL, NULL, 10, 'critical'),
        (current_org_id(), 'Antivirus engine stopped', 'service_down', NULL, NULL,
            'antimalware_engine', 5, 'critical')
$$;

-- Clears what was sent to and read for the AI after 90 days. Takes no
-- arguments, so a caller cannot choose what to delete.
CREATE FUNCTION clear_old_ai_data() RETURNS void
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    UPDATE ai_egress_records SET payload = NULL
        WHERE payload IS NOT NULL AND created_at < now() - interval '90 days';
    UPDATE diagnosis_steps SET arguments = NULL, result = NULL
        WHERE (arguments IS NOT NULL OR result IS NOT NULL)
            AND created_at < now() - interval '90 days';
$$;
REVOKE ALL ON FUNCTION create_default_alert_rules, clear_old_ai_data FROM PUBLIC;
"""

GRANTS = """
CREATE POLICY retention_read ON ai_egress_records FOR SELECT TO app_migrator USING (true);
CREATE POLICY retention ON ai_egress_records FOR UPDATE TO app_migrator USING (true);
CREATE POLICY retention_read ON diagnosis_steps FOR SELECT TO app_migrator USING (true);
CREATE POLICY retention ON diagnosis_steps FOR UPDATE TO app_migrator USING (true);

GRANT UPDATE (ai_diagnosis_enabled, daily_diagnosis_limit) ON organizations TO app_api;
GRANT SELECT, INSERT ON alert_rules TO app_api;
GRANT UPDATE (name, threshold, recovery_threshold, duration_minutes, severity, enabled,
    archived_at, updated_at) ON alert_rules TO app_api;
GRANT SELECT ON alerts TO app_api;
GRANT UPDATE (status, acknowledged_at, acknowledged_by, resolved_at, resolution)
    ON alerts TO app_api;
GRANT SELECT, INSERT, UPDATE (status, failure_code, finished_at) ON diagnoses TO app_api;
GRANT SELECT ON diagnosis_steps, ai_egress_records TO app_api;
GRANT EXECUTE ON FUNCTION create_default_alert_rules TO app_api;

GRANT SELECT ON alert_rules TO app_worker;
GRANT SELECT, INSERT, UPDATE (status, last_value, resolved_at, resolution) ON alerts TO app_worker;
GRANT SELECT, UPDATE (status, report, failure_code, provider, model, prompt_version, input_tokens,
    output_tokens, started_at, finished_at) ON diagnoses TO app_worker;
GRANT SELECT, INSERT ON diagnosis_steps, ai_egress_records TO app_worker;
GRANT UPDATE (reported_model) ON ai_egress_records TO app_worker;
GRANT EXECUTE ON FUNCTION clear_old_ai_data TO app_worker;
"""

# The owner is subject to row-level security too, so it visits one organization at a time.
EXISTING_ORGANIZATIONS = """
DO $$
DECLARE
    org uuid;
BEGIN
    FOR org IN SELECT id FROM organizations LOOP
        PERFORM set_config('app.org_id', org::text, true);
        PERFORM create_default_alert_rules();
    END LOOP;
    PERFORM set_config('app.org_id', '', true);
END $$;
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
    run(EXISTING_ORGANIZATIONS)


def downgrade() -> None:
    run(
        """
        REVOKE UPDATE (ai_diagnosis_enabled, daily_diagnosis_limit) ON organizations FROM app_api;
        ALTER TABLE mcp_sessions DROP COLUMN diagnosis_id, DROP COLUMN computer_id;
        DROP FUNCTION create_default_alert_rules, clear_old_ai_data;
        DROP TABLE ai_egress_records, diagnosis_steps, diagnoses, alerts, alert_rules;
        DROP FUNCTION guard_diagnosis;
        """
    )
