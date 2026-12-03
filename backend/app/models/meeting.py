import uuid

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# NUM-1064: the sovereign meeting-assistant path (upload -> transcript ->
# neutral speakers -> summary) is deliberately a SEPARATE surface from the
# sales-call pipeline. A meeting has no rep/prospect roster, no deal, no
# coaching score and no free-tier paywall — modelling it as a discounted
# `Call` would pollute the call analytics/dashboards and drag along the whole
# trust-gate/coaching machinery. So it gets its own thin table.
MeetingStatus = sa.Enum(
    "pending",
    "transcribing",
    "summarizing",
    "done",
    "error",
    # NUM-1157: terminal, NON-error state for a silent/near-silent capture whose
    # transcript is a Whisper silence hallucination (e.g. only "Thank you."). We
    # never summarise it; the view shows an honest "no speech detected" message
    # (in `error_reason`) plus whatever raw segments were captured. Distinct from
    # `error` so the UI frames it as "check your audio", not "processing failed".
    "no_speech",
    name="meetingstatus",
)

# NUM-1359 (NUM-1290 C1): per-recording access control. A meeting is either
# owner-only (`private`) or visible to the whole workspace (`workspace`). NEW
# rows default `private` (server_default) so a fresh upload is confidential by
# default — Ruben's confidentiality ask. Existing rows were backfilled to
# `workspace` by migration 0057 to preserve today's whole-workspace visibility
# (nobody loses access to a meeting they can currently see). Group sharing that
# widens a `private` meeting to specific teams lives in `meeting_shares`
# (app/models/meeting_acl.py); enforcement is an AND-predicate ON TOP of the
# mandatory workspace_id scope filter, never a replacement for it.
MeetingVisibility = sa.Enum(
    "private",
    "workspace",
    name="meetingvisibility",
)


class Meeting(Base):
    __tablename__ = "meetings"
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
    # Who uploaded it. SET NULL on user deletion — the meeting and its summary
    # survive the uploader leaving the workspace.
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Human-facing label; defaults to the uploaded filename.
    title: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # MinIO object key in the shared `call-recordings` bucket (namespaced
    # `meetings/<id>.<ext>` so it can't collide with a call key).
    recording_key: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    status: Mapped[str] = mapped_column(
        MeetingStatus, nullable=False, server_default="pending"
    )
    # NUM-1359: access-control visibility. `private` (owner-only, the default for
    # NEW rows) or `workspace` (everyone in the workspace). See MeetingVisibility
    # above and app/models/meeting_acl.py for group sharing on top of `private`.
    visibility: Mapped[str] = mapped_column(
        MeetingVisibility, nullable=False, server_default="private"
    )
    # Whisper auto-detection result (NUM-845 style): ISO code + probability.
    language_detected: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    language_confidence: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    # Diarized transcript: list of {start, end, text, speaker: "Speaker N",
    # asr_confidence}. Neutral speaker labels (NUM-1064), never rep/prospect.
    segments: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # summarize_meeting() output: {summary, key_topics, action_items[],
    # decisions[], dropped_ungrounded}. Grounded + injection-filtered upstream.
    summary: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # NUM-1275: manual speaker naming. A non-destructive overlay mapping the
    # acoustic label onto a human name: {"Speaker 1": "Ruben", ...}. The
    # diarizer only ever emits neutral "Speaker N" (no roster on the upload /
    # tab-recorder path — NUM-1272 spike), so the ONLY name source there is the
    # user typing one in post-hoc. Kept SEPARATE from `segments`/`summary` so a
    # re-run (which regenerates both from audio) never clobbers the names, and a
    # rename never rewrites the grounded verbatim quotes. Names are applied at
    # read time. An entry is dropped (reverting to "Speaker N") when cleared.
    speaker_names: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Populated only on status == "error"; surfaced to the meeting view so a
    # failed run explains itself instead of spinning forever.
    error_reason: Mapped[str | None] = mapped_column(sa.VARCHAR, nullable=True)
    # NUM-1193: diarization fell open on this run — the engine was unavailable
    # or raised, so every segment carries the fallback "Speaker 1" label. The
    # transcript/summary are still real, but the speaker separation is NOT: a
    # 5-person meeting reads as a monologue. Without this flag such a row is
    # indistinguishable from a genuine one-speaker recording (the SProj3 B4
    # silent-degradation class). Written on every pipeline pass alongside
    # `segments`, so a successful re-run clears it.
    diarization_degraded: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false()
    )
    # NUM-1101 (onboarding hero): the one pre-seeded "Sample meeting" every new
    # meeting-assistant workspace gets, so a first-timer sees a real transcript +
    # summary before uploading anything. Real (not mock) data — a clean clip run
    # through the production pipeline, frozen as a fixture (services/
    # meeting_sample.py). Flagged so the UI can badge it "Sample" and the sample
    # provisioner stays idempotent (one per workspace).
    is_sample: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, server_default=sa.false()
    )
    created_at: Mapped[sa.DateTime] = mapped_column(
        sa.TIMESTAMP, server_default=sa.func.now(), nullable=False
    )
    # Stamped when the meeting reaches ``done`` (summary persisted).
    processed_at: Mapped[sa.DateTime | None] = mapped_column(
        sa.TIMESTAMP(timezone=True), nullable=True
    )
