"""Maintenance actions, approvals, signed commands and AI client sessions.

The database itself enforces the most important rules: a request cannot change
after it is made, cannot skip a step, and cannot be dispatched without a
matching approval. Only the dispatcher's login can create commands.
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TENANT_TABLES = (
    "action_policies",
    "mcp_sessions",
    "action_requests",
    "action_approvals",
    "action_commands",
)

TABLES = """
ALTER TABLE organizations ADD COLUMN mcp_access_enabled boolean NOT NULL DEFAULT false;
ALTER TABLE computers ADD COLUMN executor_version text CHECK (length(executor_version) <= 255),
    ADD COLUMN executor_actions jsonb NOT NULL DEFAULT '{}'
        CHECK (jsonb_typeof(executor_actions) = 'object'),
    ADD COLUMN executor_seen_at timestamptz;

CREATE TABLE action_policies (
    org_id uuid NOT NULL REFERENCES organizations,
    action_key text NOT NULL CHECK (action_key ~ '^[a-z_]{1,50}$'),
    enabled boolean NOT NULL DEFAULT false,
    updated_by uuid NOT NULL REFERENCES users,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, action_key)
);

-- One AI client's access, for one person and a few hours. Holds no token.
CREATE TABLE mcp_sessions (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    user_id uuid NOT NULL REFERENCES users,
    label text NOT NULL CHECK (length(label) BETWEEN 1 AND 100),
    scopes text[] NOT NULL CHECK (cardinality(scopes) > 0),
    expires_at timestamptz NOT NULL,
    last_used_at timestamptz,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id),
    CHECK (expires_at <= created_at + interval '8 hours')
);
CREATE INDEX mcp_sessions_user ON mcp_sessions (org_id, user_id, id);

CREATE TABLE action_requests (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL,
    computer_id uuid NOT NULL,
    action_key text NOT NULL CHECK (action_key ~ '^[a-z_]{1,50}$'),
    action_version integer NOT NULL,
    params jsonb NOT NULL CHECK (jsonb_typeof(params) = 'object'),
    request_hash text NOT NULL CHECK (request_hash ~ '^sha256:[0-9a-f]{64}$'),
    risk text NOT NULL CHECK (risk IN ('low', 'medium', 'high')),
    requester_type text NOT NULL CHECK (requester_type IN ('user', 'ai')),
    -- For an AI proposal, the person whose AI client made it.
    requested_by uuid NOT NULL REFERENCES users,
    mcp_session_id uuid,
    reason text NOT NULL CHECK (length(reason) BETWEEN 3 AND 500),
    status text NOT NULL DEFAULT 'pending_approval' CHECK (status IN ('pending_approval',
        'approved', 'rejected', 'cancelled', 'expired', 'dispatched', 'running', 'succeeded',
        'failed', 'unknown')),
    expires_at timestamptz NOT NULL,
    result jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id),
    CHECK ((requester_type = 'ai') = (mcp_session_id IS NOT NULL)),
    FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id),
    FOREIGN KEY (org_id, mcp_session_id) REFERENCES mcp_sessions (org_id, id)
);
-- One action at a time on each computer, and no identical open requests.
CREATE UNIQUE INDEX action_requests_in_flight
    ON action_requests (computer_id) WHERE status IN ('dispatched', 'running');
CREATE UNIQUE INDEX action_requests_open ON action_requests (computer_id, request_hash)
    WHERE status IN ('pending_approval', 'approved', 'dispatched', 'running');
CREATE INDEX action_requests_active ON action_requests (org_id, status)
    WHERE status IN ('pending_approval', 'approved', 'dispatched', 'running');
CREATE INDEX action_requests_list ON action_requests (org_id, id DESC);
CREATE INDEX action_requests_computer ON action_requests (computer_id, id DESC);

CREATE TABLE action_approvals (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL,
    action_request_id uuid NOT NULL UNIQUE,
    decision text NOT NULL CHECK (decision IN ('approved', 'rejected')),
    decided_by uuid NOT NULL REFERENCES users,
    decider_role text NOT NULL CHECK (decider_role IN ('technician', 'lab_admin', 'org_admin')),
    request_hash text NOT NULL,
    self_approved boolean NOT NULL,
    comment text CHECK (length(comment) <= 500),
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (org_id, action_request_id) REFERENCES action_requests (org_id, id)
);

CREATE TABLE action_commands (
    id uuid PRIMARY KEY,
    org_id uuid NOT NULL,
    computer_id uuid NOT NULL,
    action_request_id uuid NOT NULL,
    attempt integer NOT NULL CHECK (attempt > 0),
    envelope text NOT NULL,
    key_id text NOT NULL,
    issued_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    delivered_at timestamptz,
    accepted_at timestamptz,
    finished_at timestamptz,
    outcome text CHECK (outcome IN ('succeeded', 'failed', 'rejected', 'unknown', 'lapsed',
        'cancelled')),
    UNIQUE (action_request_id, attempt),
    CHECK (expires_at <= issued_at + interval '5 minutes'),
    FOREIGN KEY (org_id, computer_id) REFERENCES computers (org_id, id),
    FOREIGN KEY (org_id, action_request_id) REFERENCES action_requests (org_id, id)
);
CREATE INDEX action_commands_waiting ON action_commands (computer_id)
    WHERE accepted_at IS NULL AND outcome IS NULL;
"""

GUARDS = """
CREATE FUNCTION has_approval(r action_requests) RETURNS boolean LANGUAGE sql STABLE
    SET search_path = pg_catalog, public
    AS $$ SELECT EXISTS (SELECT FROM action_approvals a WHERE a.action_request_id = r.id
        AND a.decision = 'approved' AND a.request_hash = r.request_hash) $$;

CREATE FUNCTION guard_action_request() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'pending_approval' OR NEW.expires_at > now() + interval '24 hours' THEN
            RAISE EXCEPTION 'a new action request must wait for approval';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.id, NEW.org_id, NEW.computer_id, NEW.action_key, NEW.action_version, NEW.params,
            NEW.request_hash, NEW.risk, NEW.requester_type, NEW.requested_by, NEW.reason,
            NEW.created_at)
        IS DISTINCT FROM (OLD.id, OLD.org_id, OLD.computer_id, OLD.action_key, OLD.action_version,
            OLD.params, OLD.request_hash, OLD.risk, OLD.requester_type, OLD.requested_by,
            OLD.reason, OLD.created_at)
        OR NEW.mcp_session_id IS DISTINCT FROM OLD.mcp_session_id THEN
        RAISE EXCEPTION 'an action request cannot be changed';
    END IF;
    IF NEW.status <> OLD.status AND NOT (OLD.status || '>' || NEW.status) = ANY (ARRAY[
        'pending_approval>approved', 'pending_approval>rejected', 'pending_approval>cancelled',
        'pending_approval>expired', 'approved>dispatched', 'approved>cancelled',
        'approved>expired', 'dispatched>approved', 'dispatched>cancelled', 'dispatched>running',
        'dispatched>failed', 'dispatched>unknown', 'running>succeeded', 'running>failed',
        'running>unknown', 'unknown>succeeded', 'unknown>failed']) THEN
        RAISE EXCEPTION 'an action request cannot go from % to %', OLD.status, NEW.status;
    END IF;
    IF OLD.status = 'pending_approval' AND NEW.status = 'approved' THEN
        IF NOT has_approval(NEW) THEN
            RAISE EXCEPTION 'an action request needs a matching approval';
        END IF;
        IF NEW.expires_at > now() + interval '4 hours' THEN
            RAISE EXCEPTION 'an approval lasts at most 4 hours';
        END IF;
    ELSIF NEW.expires_at > OLD.expires_at THEN
        RAISE EXCEPTION 'a deadline cannot be extended';
    END IF;
    IF NEW.status <> OLD.status AND 'dispatched' IN (NEW.status, OLD.status)
            AND NEW.status IN ('dispatched', 'approved') AND current_user <> 'app_dispatcher' THEN
        RAISE EXCEPTION 'only the dispatcher sends commands';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE INSERT OR UPDATE ON action_requests
    FOR EACH ROW EXECUTE FUNCTION guard_action_request();

CREATE FUNCTION guard_action_command() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, public
AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM action_requests r WHERE r.id = NEW.action_request_id
            AND r.computer_id = NEW.computer_id AND r.status = 'approved'
            AND r.expires_at > now() AND has_approval(r)) THEN
        RAISE EXCEPTION 'a command needs an approved request';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE INSERT ON action_commands
    FOR EACH ROW EXECUTE FUNCTION guard_action_command();

-- Which organizations have work for the dispatcher. Returns only IDs.
CREATE FUNCTION open_action_organizations() RETURNS SETOF uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT DISTINCT org_id FROM action_requests
        WHERE status IN ('pending_approval', 'approved', 'dispatched', 'running') $$;

CREATE FUNCTION user_is_active(p_user uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT EXISTS (SELECT FROM users WHERE id = p_user AND status = 'active') $$;

REVOKE ALL ON FUNCTION open_action_organizations, user_is_active FROM PUBLIC;
CREATE POLICY lookup ON action_requests FOR SELECT TO app_migrator USING (true);
-- The dispatcher sees one organization at a time, and needs no other table for that.
ALTER POLICY visible ON organizations TO app_api, app_migrator;
CREATE POLICY dispatcher_current ON organizations FOR SELECT TO app_dispatcher
    USING (id = current_org_id());
"""

GRANTS = """
GRANT UPDATE (maintenance_enabled, require_distinct_approver, mcp_access_enabled)
    ON organizations TO app_api;
GRANT UPDATE (executor_version, executor_actions, executor_seen_at) ON computers TO app_api;
GRANT SELECT, INSERT, UPDATE (enabled, updated_by, updated_at) ON action_policies TO app_api;
GRANT SELECT, INSERT, UPDATE (last_used_at, revoked_at) ON mcp_sessions TO app_api;
GRANT SELECT, INSERT, UPDATE (status, expires_at, result, updated_at)
    ON action_requests TO app_api;
GRANT SELECT, INSERT ON action_approvals TO app_api;
GRANT SELECT, UPDATE (delivered_at, accepted_at, finished_at, outcome)
    ON action_commands TO app_api;

GRANT SELECT ON computers, action_policies, action_approvals TO app_dispatcher;
GRANT SELECT, UPDATE (status, result, updated_at) ON action_requests TO app_dispatcher;
GRANT SELECT, INSERT, UPDATE (finished_at, outcome) ON action_commands TO app_dispatcher;
GRANT EXECUTE ON FUNCTION open_action_organizations, user_is_active TO app_dispatcher;
"""

SIGNATURE = "text, uuid, text, text, text, uuid, jsonb, text, text"


def audit_function(with_action: bool) -> str:
    """The same function as in 0002, with or without a link to an action request."""
    parameter = ", p_action_request_id uuid DEFAULT NULL" if with_action else ""
    assignment = "e.action_request_id := p_action_request_id;" if with_action else ""
    signature = SIGNATURE + (", uuid" if with_action else "")
    return f"""
CREATE FUNCTION append_audit_event(
    p_actor_type text, p_actor_id uuid, p_actor_role text, p_event_type text,
    p_target_type text, p_target_id uuid, p_data jsonb, p_request_id text, p_ip text{parameter}
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
DECLARE
    e audit_events;
BEGIN
    e.org_id := current_org_id();
    IF e.org_id IS NULL THEN
        RAISE EXCEPTION 'audit event without an organization';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('audit:' || e.org_id, 0));
    SELECT seq, hash INTO e.seq, e.prev_hash
        FROM audit_events WHERE org_id = e.org_id ORDER BY seq DESC LIMIT 1;
    e.id := uuidv7();
    e.seq := COALESCE(e.seq, 0) + 1;
    e.prev_hash := COALESCE(e.prev_hash, ''::bytea);
    e.occurred_at := clock_timestamp();
    e.actor_type := p_actor_type;
    e.actor_id := p_actor_id;
    e.actor_role := p_actor_role;
    e.event_type := p_event_type;
    e.target_type := p_target_type;
    e.target_id := p_target_id;
    {assignment}
    e.data := COALESCE(p_data, '{{}}');
    e.request_id := p_request_id;
    e.ip := p_ip;
    e.hash := audit_event_hash(e);
    INSERT INTO audit_events SELECT e.*;
    RETURN e.seq;
END $$;
REVOKE ALL ON FUNCTION append_audit_event({signature}) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION append_audit_event({signature}) TO app_api, app_worker, app_dispatcher;
"""  # noqa: S608 - fixed text


VIEW = """
CREATE VIEW action_logs WITH (security_invoker = true) AS
    SELECT * FROM audit_events WHERE action_request_id IS NOT NULL;
CREATE INDEX audit_events_action ON audit_events (action_request_id, seq)
    WHERE action_request_id IS NOT NULL;
GRANT SELECT ON action_logs TO app_api;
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
    run(GUARDS)
    run(GRANTS)
    run(f"DROP FUNCTION append_audit_event({SIGNATURE});" + audit_function(with_action=True))
    run(VIEW)


def downgrade() -> None:
    dropped = f"""
        DROP POLICY dispatcher_current ON organizations;
        ALTER POLICY visible ON organizations TO PUBLIC;
        DROP VIEW action_logs;
        DROP INDEX audit_events_action;
        DROP FUNCTION append_audit_event({SIGNATURE}, uuid);
        DROP FUNCTION open_action_organizations, user_is_active;
        REVOKE UPDATE (maintenance_enabled, require_distinct_approver)
            ON organizations FROM app_api;
        REVOKE SELECT ON computers FROM app_dispatcher;
        DROP TABLE action_commands, action_approvals;
        DROP TABLE action_requests CASCADE;
        DROP TABLE mcp_sessions, action_policies;
        DROP FUNCTION guard_action_request, guard_action_command;
        ALTER TABLE organizations DROP COLUMN mcp_access_enabled;
        ALTER TABLE computers DROP COLUMN executor_version, DROP COLUMN executor_actions,
            DROP COLUMN executor_seen_at;
        """  # noqa: S608 - fixed text
    run(dropped + audit_function(with_action=False))
