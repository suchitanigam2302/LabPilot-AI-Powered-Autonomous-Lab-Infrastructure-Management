"""Users, sessions, MFA, organizations, roles, labs, support access and audit.

Row-level security isolates organizations. Policies read two settings that the
application sets per transaction: app.org_id and app.user_id. With neither set,
tenant tables return no rows.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TENANT_TABLES = ("role_assignments", "invitations", "labs", "support_access_grants", "audit_events")

FUNCTIONS = """
CREATE FUNCTION current_org_id() RETURNS uuid LANGUAGE sql STABLE
    AS $$ SELECT NULLIF(current_setting('app.org_id', true), '')::uuid $$;

CREATE FUNCTION current_user_id() RETURNS uuid LANGUAGE sql STABLE
    AS $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$;
"""

GLOBAL_TABLES = """
CREATE TABLE users (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    email text NOT NULL CHECK (email = lower(email) AND length(email) <= 254),
    password_hash text NOT NULL,
    display_name text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    -- Our own staff. Grants no access to any organization by itself.
    platform_role text CHECK (platform_role IN ('support')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX users_email ON users (email);

CREATE TABLE user_mfa (
    user_id uuid PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    secret_encrypted bytea NOT NULL,
    enabled_at timestamptz,
    -- Blocks reuse of a code within its validity window.
    last_used_step bigint NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE user_recovery_codes (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
    code_hash bytea NOT NULL,
    used_at timestamptz,
    UNIQUE (user_id, code_hash)
);

CREATE TABLE sessions (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
    token_hash bytea NOT NULL UNIQUE,
    state text NOT NULL CHECK (state IN ('mfa_pending', 'active')),
    mfa_verified_at timestamptz,
    reauthenticated_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    ip inet,
    user_agent text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sessions_user ON sessions (user_id) WHERE revoked_at IS NULL;

CREATE TABLE login_attempts (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    kind text NOT NULL CHECK (kind IN ('password', 'mfa', 'register')),
    subject_hash bytea NOT NULL,
    ip text NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    succeeded boolean NOT NULL DEFAULT false
);
CREATE INDEX login_attempts_subject ON login_attempts (kind, subject_hash, occurred_at);
CREATE INDEX login_attempts_ip ON login_attempts (kind, ip, occurred_at);
CREATE INDEX login_attempts_age ON login_attempts (occurred_at);
"""

ORGANIZATION_TABLES = """
CREATE TABLE organizations (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    name text NOT NULL CHECK (length(name) BETWEEN 2 AND 100),
    slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
    -- Approved safe defaults. The switches ship with the features they control.
    monitoring_enabled boolean NOT NULL DEFAULT true,
    process_monitoring_enabled boolean NOT NULL DEFAULT false,
    ai_diagnosis_enabled boolean NOT NULL DEFAULT false,
    maintenance_enabled boolean NOT NULL DEFAULT false,
    require_distinct_approver boolean NOT NULL DEFAULT true,
    daily_diagnosis_limit integer NOT NULL DEFAULT 100 CHECK (daily_diagnosis_limit >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE jobs ADD CONSTRAINT jobs_org FOREIGN KEY (org_id) REFERENCES organizations;

CREATE TABLE labs (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    location text NOT NULL DEFAULT '' CHECK (length(location) <= 200),
    timezone text NOT NULL,
    operating_hours jsonb NOT NULL DEFAULT '{}'
        CHECK (jsonb_typeof(operating_hours) = 'object'),
    archived_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, id)
);
CREATE UNIQUE INDEX labs_name ON labs (org_id, lower(name)) WHERE archived_at IS NULL;

CREATE TABLE role_assignments (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    user_id uuid NOT NULL REFERENCES users,
    role text NOT NULL CHECK (role IN ('org_admin', 'lab_admin', 'technician', 'viewer')),
    lab_id uuid,
    granted_by uuid REFERENCES users,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- The composite key makes a link to another organization's lab impossible.
    FOREIGN KEY (org_id, lab_id) REFERENCES labs (org_id, id),
    CHECK (role <> 'org_admin' OR lab_id IS NULL),
    UNIQUE NULLS NOT DISTINCT (org_id, user_id, lab_id)
);
CREATE INDEX role_assignments_user ON role_assignments (user_id);

CREATE TABLE invitations (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    email text NOT NULL CHECK (email = lower(email)),
    role text NOT NULL CHECK (role IN ('org_admin', 'lab_admin', 'technician', 'viewer')),
    lab_id uuid,
    token_hash bytea NOT NULL UNIQUE,
    -- Null when a platform operator created the organization.
    invited_by uuid REFERENCES users,
    expires_at timestamptz NOT NULL,
    accepted_at timestamptz,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (org_id, lab_id) REFERENCES labs (org_id, id),
    CHECK (role <> 'org_admin' OR lab_id IS NULL)
);
CREATE INDEX invitations_org ON invitations (org_id, id);

CREATE TABLE support_access_grants (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    -- Copied, because support staff cannot see the organization until approval.
    organization_slug text NOT NULL,
    support_user_id uuid NOT NULL REFERENCES users,
    reason text NOT NULL CHECK (length(reason) BETWEEN 10 AND 500),
    requested_minutes integer NOT NULL CHECK (requested_minutes BETWEEN 15 AND 480),
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'denied', 'revoked')),
    decided_by uuid REFERENCES users,
    decided_at timestamptz,
    expires_at timestamptz,
    revoked_by uuid REFERENCES users,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (status = 'pending' OR (decided_by IS NOT NULL AND decided_at IS NOT NULL)),
    CHECK (status NOT IN ('approved', 'revoked') OR expires_at IS NOT NULL),
    -- The database itself refuses long or self-approved access.
    CHECK (expires_at <= decided_at + interval '8 hours'),
    CHECK (decided_by <> support_user_id)
);
CREATE UNIQUE INDEX support_access_one_pending
    ON support_access_grants (org_id, support_user_id) WHERE status = 'pending';
CREATE INDEX support_access_user ON support_access_grants (support_user_id, status);

CREATE TABLE audit_events (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    org_id uuid NOT NULL REFERENCES organizations,
    seq bigint NOT NULL,
    occurred_at timestamptz NOT NULL,
    actor_type text NOT NULL CHECK (actor_type IN ('user', 'support', 'ai', 'agent', 'system')),
    actor_id uuid,
    actor_role text,
    event_type text NOT NULL,
    target_type text,
    target_id uuid,
    action_request_id uuid,
    data jsonb NOT NULL DEFAULT '{}',
    request_id text,
    ip text,
    prev_hash bytea NOT NULL,
    hash bytea NOT NULL,
    UNIQUE (org_id, seq)
);
"""

# These run as the table owner. Forced row-level security still applies to it, so
# each lookup has a narrow read policy below, and audit writes stay inside the
# current organization.
DEFINER_FUNCTIONS = """
CREATE FUNCTION audit_event_hash(e audit_events) RETURNS bytea LANGUAGE sql STABLE
    SET search_path = pg_catalog, public
    AS $$ SELECT sha256(e.prev_hash || convert_to(jsonb_build_array(
        e.id, e.org_id, e.seq, extract(epoch FROM e.occurred_at)::text, e.actor_type, e.actor_id,
        e.actor_role, e.event_type, e.target_type, e.target_id, e.action_request_id, e.data,
        e.request_id, e.ip)::text, 'UTF8')) $$;

CREATE FUNCTION append_audit_event(
    p_actor_type text, p_actor_id uuid, p_actor_role text, p_event_type text,
    p_target_type text, p_target_id uuid, p_data jsonb, p_request_id text, p_ip text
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
    e.data := COALESCE(p_data, '{}');
    e.request_id := p_request_id;
    e.ip := p_ip;
    e.hash := audit_event_hash(e);
    INSERT INTO audit_events SELECT e.*;
    RETURN e.seq;
END $$;

-- Returns the first event of the current organization that was altered or whose
-- predecessor is missing, or null when the chain is intact.
CREATE FUNCTION verify_audit_chain() RETURNS bigint LANGUAGE sql STABLE
    SET search_path = pg_catalog, public
    AS $$ SELECT min(c.seq) FROM (
        SELECT e.seq, e.hash <> audit_event_hash(e)
            OR e.prev_hash <> COALESCE(lag(e.hash) OVER w, ''::bytea)
            OR e.seq <> COALESCE(lag(e.seq) OVER w, 0) + 1 AS broken
        FROM audit_events e WHERE e.org_id = current_org_id()
        WINDOW w AS (ORDER BY e.seq)
    ) c WHERE c.broken $$;

CREATE FUNCTION find_invitation(p_token_hash bytea)
    RETURNS TABLE (id uuid, org_id uuid, org_name text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT i.id, i.org_id, o.name FROM invitations i JOIN organizations o ON o.id = i.org_id
        WHERE i.token_hash = p_token_hash AND i.accepted_at IS NULL AND i.revoked_at IS NULL
            AND i.expires_at > now() AND o.status = 'active' $$;

CREATE FUNCTION support_find_organization(p_slug text) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT o.id FROM organizations o WHERE o.slug = p_slug AND o.status = 'active'
        AND EXISTS (SELECT FROM users u WHERE u.id = current_user_id()
            AND u.platform_role = 'support' AND u.status = 'active') $$;

REVOKE ALL ON FUNCTION append_audit_event, find_invitation, support_find_organization FROM PUBLIC;
"""

POLICIES = """
CREATE POLICY visible ON organizations FOR SELECT USING (
    id = current_org_id()
    OR EXISTS (SELECT FROM role_assignments r
        WHERE r.org_id = organizations.id AND r.user_id = current_user_id())
    OR EXISTS (SELECT FROM support_access_grants g
        WHERE g.org_id = organizations.id AND g.support_user_id = current_user_id()
            AND g.status = 'approved' AND g.expires_at > now())
);
CREATE POLICY create_current ON organizations FOR INSERT WITH CHECK (id = current_org_id());
CREATE POLICY update_current ON organizations FOR UPDATE
    USING (id = current_org_id()) WITH CHECK (id = current_org_id());
CREATE POLICY background_sweeps ON organizations FOR SELECT TO app_worker USING (true);

-- A person can see their own roles and requests before choosing an organization.
CREATE POLICY own_roles ON role_assignments FOR SELECT USING (user_id = current_user_id());
CREATE POLICY own_requests ON support_access_grants FOR SELECT
    USING (support_user_id = current_user_id());

-- For the lookup functions above, which run as app_migrator.
CREATE POLICY lookup ON organizations FOR SELECT TO app_migrator USING (true);
CREATE POLICY lookup ON invitations FOR SELECT TO app_migrator USING (true);
"""

GRANTS = """
GRANT SELECT ON users TO app_api;
GRANT INSERT (email, password_hash, display_name) ON users TO app_api;
GRANT UPDATE (password_hash, display_name, updated_at) ON users TO app_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON user_mfa, user_recovery_codes, login_attempts TO app_api;
GRANT SELECT, INSERT, UPDATE ON sessions TO app_api;

GRANT SELECT, INSERT ON organizations TO app_api;
GRANT UPDATE (name, updated_at) ON organizations TO app_api;
GRANT SELECT, INSERT, UPDATE ON labs, invitations, support_access_grants TO app_api;
GRANT SELECT, INSERT, DELETE ON role_assignments TO app_api;
GRANT SELECT ON audit_events TO app_api;
GRANT SELECT ON organizations, labs, role_assignments TO app_worker, app_dispatcher;

GRANT EXECUTE ON FUNCTION append_audit_event TO app_api, app_worker, app_dispatcher;
GRANT EXECUTE ON FUNCTION find_invitation, support_find_organization TO app_api;
"""


def run(script: str) -> None:
    # asyncpg accepts one statement at a time through SQLAlchemy, so use the
    # driver's own simple-query interface for whole scripts.
    connection = op.get_bind().connection
    connection.run_async(lambda raw: raw.execute(script))  # type: ignore[attr-defined]


def upgrade() -> None:
    run(FUNCTIONS)
    run(GLOBAL_TABLES)
    run(ORGANIZATION_TABLES)
    run(DEFINER_FUNCTIONS)
    for table in ("organizations", *TENANT_TABLES):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    for table in TENANT_TABLES:
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (org_id = current_org_id()) WITH CHECK (org_id = current_org_id())"
        )
    run(POLICIES)
    run(GRANTS)


def downgrade() -> None:
    run(
        """
        ALTER TABLE jobs DROP CONSTRAINT jobs_org;
        DROP FUNCTION support_find_organization, find_invitation, verify_audit_chain,
            append_audit_event;
        DROP FUNCTION audit_event_hash;
        DROP TABLE audit_events, support_access_grants, invitations, role_assignments, labs,
            organizations CASCADE;
        DROP TABLE login_attempts, sessions, user_recovery_codes, user_mfa, users;
        DROP FUNCTION current_org_id, current_user_id;
        """
    )
