"""meeting_api_tokens.upload_binding (NUM-1617, unbreak desktop capture upload)

Every desktop capture upload has been failing with a 422 since the desktop
minted its own upload credential. Two very different callers hold a
``numi_rw_`` write token, and ``upload_deps`` mapped both to the same synthetic
``bot_uploader`` role:

* the Vexa capture bot — ONE static token shared across every workspace, so the
  token's workspace says nothing about where a capture belongs. NUM-1335 made
  it resolve the workspace from the per-invite ``capture_nonce`` secret and
  fail closed (422) without one. That is correct and stays.
* the desktop app — a per-install token minted by a signed-in member for their
  OWN workspace. There is no invite and no nonce, so the same rule refused
  every capture. The token's workspace is authoritative here, exactly as a
  session JWT's is (which is what the mint endpoint was documented to do).

This column is the server-side discriminator. It is read from the token row at
auth time and never from the request body, so a caller cannot elect its own
binding rule — the NUM-1176 workspace-guessing hole stays shut.

Default ``invite_nonce`` keeps every existing row (the adapter's token, and all
read tokens, for which the column is ignored) on the fail-closed path.

The backfill flips write tokens the desktop client minted, matched on the name
it writes ("Desktop capture (<hostname>)"). Without it, the desktop installs
already in the field would keep 422ing until their owner signed out and back in
to re-mint. Name is caller-supplied, but claiming it grants nothing: the only
effect is landing an upload in the minter's own workspace, which their session
already authorizes.

Revision ID: 0069
Revises: 0068
Create Date: 2026-09-10
"""

import sqlalchemy as sa
from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "meeting_api_tokens",
        sa.Column(
            "upload_binding",
            sa.VARCHAR(),
            nullable=False,
            server_default="invite_nonce",
        ),
    )
    op.execute(
        """
        UPDATE meeting_api_tokens
           SET upload_binding = 'token_workspace'
         WHERE scope = 'write'
           AND name LIKE 'Desktop capture (%'
        """
    )


def downgrade() -> None:
    op.drop_column("meeting_api_tokens", "upload_binding")
