"""When each organization was last checked, and separate limits for known browsers."""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

UPGRADE = """
-- Empty until the first check. The web app must not call a computer healthy without them.
ALTER TABLE organizations
    ADD COLUMN health_checked_at timestamptz,
    ADD COLUMN alerts_checked_at timestamptz;
GRANT UPDATE (health_checked_at, alerts_checked_at) ON organizations TO app_worker;

ALTER TABLE login_attempts DROP CONSTRAINT login_attempts_kind_check;
ALTER TABLE login_attempts ADD CONSTRAINT login_attempts_kind_check
    CHECK (kind IN ('password', 'mfa', 'register', 'enroll', 'device', 'reauth'));
"""

DOWNGRADE = """
DELETE FROM login_attempts WHERE kind IN ('device', 'reauth');
ALTER TABLE login_attempts DROP CONSTRAINT login_attempts_kind_check;
ALTER TABLE login_attempts ADD CONSTRAINT login_attempts_kind_check
    CHECK (kind IN ('password', 'mfa', 'register', 'enroll'));
REVOKE UPDATE (health_checked_at, alerts_checked_at) ON organizations FROM app_worker;
ALTER TABLE organizations DROP COLUMN health_checked_at, DROP COLUMN alerts_checked_at;
"""


def run(script: str) -> None:
    connection = op.get_bind().connection
    connection.run_async(lambda raw: raw.execute(script))  # type: ignore[attr-defined]


def upgrade() -> None:
    run(UPGRADE)


def downgrade() -> None:
    run(DOWNGRADE)
