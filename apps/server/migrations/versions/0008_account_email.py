"""Password reset, verified addresses, and invitations by email.

The worker sends the emails but still cannot read accounts. It passes the hash of a
new link to one of the functions below, and gets back only the address to send it to.
So a usable link never exists in the database.
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

UPGRADE = """
ALTER TABLE users ADD COLUMN email_verified_at timestamptz;

CREATE TABLE account_tokens (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    user_id uuid NOT NULL REFERENCES users ON DELETE CASCADE,
    purpose text NOT NULL CHECK (purpose IN ('password_reset', 'email_verification')),
    token_hash bytea NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX account_tokens_user ON account_tokens (user_id, purpose);

-- Separate from the link that the administrator sees, because only this one proves
-- that the invited person can read the mailbox.
ALTER TABLE invitations ADD COLUMN emailed_token_hash bytea UNIQUE;

ALTER TABLE login_attempts DROP CONSTRAINT login_attempts_kind_check;
ALTER TABLE login_attempts ADD CONSTRAINT login_attempts_kind_check CHECK
    (kind IN ('password', 'mfa', 'register', 'enroll', 'device', 'reauth', 'mail'));

ALTER TABLE jobs DROP CONSTRAINT jobs_queue_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_queue_check
    CHECK (queue IN ('default', 'ai', 'dispatch', 'mail'));

-- The newest link replaces earlier ones, so a repeated job does no harm.
CREATE FUNCTION create_account_link(p_user_id uuid, p_purpose text, p_token_hash bytea)
    RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
DECLARE
    address text;
BEGIN
    SELECT email INTO address FROM users WHERE id = p_user_id AND status = 'active'
        AND (p_purpose <> 'email_verification' OR email_verified_at IS NULL) FOR UPDATE;
    IF address IS NULL THEN
        RETURN NULL;
    END IF;
    DELETE FROM account_tokens WHERE (user_id = p_user_id AND purpose = p_purpose)
        OR expires_at < now() - interval '1 day';
    INSERT INTO account_tokens (user_id, purpose, token_hash, expires_at)
        VALUES (p_user_id, p_purpose, p_token_hash, now() + CASE p_purpose
            WHEN 'password_reset' THEN interval '1 hour' ELSE interval '7 days' END);
    RETURN address;
END $$;

CREATE FUNCTION account_address(p_user_id uuid) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT email FROM users WHERE id = p_user_id AND status = 'active' $$;

CREATE FUNCTION create_invitation_link(p_invitation_id uuid, p_token_hash bytea)
    RETURNS TABLE (email text, org_name text)
    LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ UPDATE invitations i SET emailed_token_hash = p_token_hash
        FROM organizations o
        WHERE i.id = p_invitation_id AND i.org_id = current_org_id() AND o.id = i.org_id
            AND o.status = 'active' AND i.accepted_at IS NULL AND i.revoked_at IS NULL
            AND i.expires_at > now()
        RETURNING i.email, o.name $$;

CREATE OR REPLACE FUNCTION find_invitation(p_token_hash bytea)
    RETURNS TABLE (id uuid, org_id uuid, org_name text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT i.id, i.org_id, o.name FROM invitations i JOIN organizations o ON o.id = i.org_id
        WHERE (i.token_hash = p_token_hash OR i.emailed_token_hash = p_token_hash)
            AND i.accepted_at IS NULL AND i.revoked_at IS NULL
            AND i.expires_at > now() AND o.status = 'active' $$;

REVOKE ALL ON FUNCTION create_account_link, account_address, create_invitation_link FROM PUBLIC;
GRANT EXECUTE ON FUNCTION create_account_link, account_address, create_invitation_link
    TO app_worker;
GRANT SELECT, UPDATE (used_at) ON account_tokens TO app_api;
GRANT UPDATE (email_verified_at) ON users TO app_api;
"""

DOWNGRADE = """
DROP FUNCTION create_account_link, account_address, create_invitation_link;
CREATE OR REPLACE FUNCTION find_invitation(p_token_hash bytea)
    RETURNS TABLE (id uuid, org_id uuid, org_name text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
    AS $$ SELECT i.id, i.org_id, o.name FROM invitations i JOIN organizations o ON o.id = i.org_id
        WHERE i.token_hash = p_token_hash AND i.accepted_at IS NULL AND i.revoked_at IS NULL
            AND i.expires_at > now() AND o.status = 'active' $$;
DELETE FROM jobs WHERE queue = 'mail';
ALTER TABLE jobs DROP CONSTRAINT jobs_queue_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_queue_check CHECK (queue IN ('default', 'ai', 'dispatch'));
DELETE FROM login_attempts WHERE kind = 'mail';
ALTER TABLE login_attempts DROP CONSTRAINT login_attempts_kind_check;
ALTER TABLE login_attempts ADD CONSTRAINT login_attempts_kind_check
    CHECK (kind IN ('password', 'mfa', 'register', 'enroll', 'device', 'reauth'));
ALTER TABLE invitations DROP COLUMN emailed_token_hash;
DROP TABLE account_tokens;
REVOKE UPDATE (email_verified_at) ON users FROM app_api;
ALTER TABLE users DROP COLUMN email_verified_at;
"""


def run(script: str) -> None:
    connection = op.get_bind().connection
    connection.run_async(lambda raw: raw.execute(script))  # type: ignore[attr-defined]


def upgrade() -> None:
    run(UPGRADE)


def downgrade() -> None:
    run(DOWNGRADE)
