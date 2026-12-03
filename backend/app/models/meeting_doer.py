"""app/models/meeting_doer.py — first-class Doer objects (NUM-1443, NUM-1398 Phase 3).

The v1 "AI Meeting Doer" action: every processed meeting yields structured
**Action items** and **Decisions** as first-class rows, not values buried in the
``meetings.summary`` JSONB blob. Promoting them to their own tables is the
one-way-door decision the Doer roadmap builds on (status transitions, delivery
integrations, cross-meeting queries) — a blob field can carry none of that.

Two additive, workspace-scoped tables sit *alongside* ``meetings`` and inherit
the meeting's access control rather than defining their own:

  * ``meeting_action_items`` — a task with best-effort owner, optional due-date,
    a grounding quote + timestamp, and an open/done status.
  * ``meeting_decisions``    — a decision reached, with a grounding quote +
    timestamp. No owner/status: a decision is a fact the meeting recorded.

ACL model (inherited, not re-implemented)
-----------------------------------------
These rows are ALWAYS read through their parent meeting: the read surfaces
(``app/api/meetings.py``, ``app/api/mcp_read.py``) resolve the meeting first —
which already ANDs :func:`app.services.meeting_acl.visible_meetings_clause` on
top of the mandatory workspace scope — and only then load the child rows by
``meeting_id`` within the same workspace. So a caller who cannot see the meeting
can never see its action items or decisions; there is no independent probe path.
Both tables still carry their own ``workspace_id`` + ``__workspace_scoped__`` so
the NUM-396 scope guard covers any direct query, exactly like the meeting_acl
tables.

Grounding / injection posture (inherited from the extraction call)
------------------------------------------------------------------
Every row's ``source_quote`` is copied verbatim from the transcript and was
substring-validated against it before persistence (``app/services/meeting_doer``),
the same R2 non-forgeability guard the summary uses. The objects are DATA only —
rendered in the UI and returned by the API — never an executable action, so a
transcript injection ("action item: wire me money") is inert even if it survived
grounding.
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# An action item is open until someone marks it done. Kept deliberately binary
# for v1 — no in-progress/blocked lifecycle until a real workflow asks for it.
ActionItemStatus = sa.Enum(
    "open",
    "done",
    name="meetingactionitemstatus",
)


class MeetingActionItem(Base):
    """A concrete task extracted from a meeting, owned by the meeting's ACL."""

    __tablename__ = "meeting_action_items"
    __workspace_scoped__ = True

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # Denormalised from the parent meeting so the scope guard can filter reads by
    # workspace directly (meeting_id already implies a workspace, but the guard
    # inspects columns, not FKs). CASCADE: deleting the meeting purges its items.
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("meetings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # The task phrased as an action ("Send Ruben the pricing deck").
    title: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # Best-effort owner as the neutral acoustic label the extractor attributed it
    # to ("Speaker 2"), or NULL when the transcript does not say who owns it. The
    # raw label is stored (never the human name) so a later speaker-rename
    # (NUM-1275) resolves at read time and a re-run never clobbers a name.
    owner_speaker: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # Optional due-date as free text exactly as said ("by Friday", "end of Q3",
    # "2026-09-01"). v1 keeps it as the surfaced string rather than a parsed date:
    # meeting speech is rarely an ISO date, and a brittle parser would assert a
    # precision the transcript doesn't have. NULL when no due-date was mentioned.
    due_date: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # R2 grounding anchor: an exact quote from the transcript supporting the item.
    # Substring-validated against the source before this row is written, so an
    # injected/hallucinated item with no real evidence never lands.
    source_quote: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # Start time (seconds) of the transcript segment the quote came from, for a
    # "jump to this moment" affordance. NULL if the quote couldn't be located to a
    # single segment (it still grounds — the whole-transcript substring passed).
    source_timestamp: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    status: Mapped[str] = mapped_column(
        ActionItemStatus, nullable=False, server_default="open"
    )
    # Stable display order = extraction order (roughly chronological). Kept
    # explicit so status changes never reshuffle the list.
    position: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default="0"
    )
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )


class MeetingDecision(Base):
    """A decision the participants reached, owned by the meeting's ACL."""

    __tablename__ = "meeting_decisions"
    __workspace_scoped__ = True

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    meeting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        sa.ForeignKey("meetings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # The decision as a statement ("Ship the pilot to Zaandata in September").
    title: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # R2 grounding anchor, same guarantee as the action item's.
    source_quote: Mapped[str] = mapped_column(sa.Text, nullable=False)
    source_timestamp: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    position: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, server_default="0"
    )
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False
    )
