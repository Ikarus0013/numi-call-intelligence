"""workspace_members.role: rationalize 'owner' to 'manager' (NUM-720)

`auth_v2.register` historically wrote `WorkspaceMember.role='owner'` while
`onboarding.py` and every role-check helper in the codebase converged on
`'manager'`. After NUM-719 surfaced the mismatch, NUM-720 picks one
convention — `'manager'` — and applies it everywhere. The application
code no longer writes `'owner'`; this data migration flips any rows the
old register path or the original schema-migration backfill left behind
so the production data matches the new invariant.

Idempotent: a re-run hits zero rows because the previous run already
replaced them. Reversible: `downgrade` restores `'owner'` by flipping
back, though anyone running it must also revert the application code.

Revision ID: 0030
Revises: 0029
Create Date: 2026-06-04
"""

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE workspace_members SET role = 'manager' WHERE role = 'owner'")


def downgrade() -> None:
    op.execute("UPDATE workspace_members SET role = 'owner' WHERE role = 'manager'")
