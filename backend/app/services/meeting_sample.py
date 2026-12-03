"""NUM-1101 (onboarding hero): provision the pre-seeded "Sample meeting".

Every new meeting-assistant workspace gets exactly one labelled "Sample
meeting" so a non-technical first-timer sees a real transcript + grounded
summary *before* uploading anything. The girlfriend-test hinges on value
landing immediately.

No-mock rule: the sample is NOT fabricated. It is the frozen output of a clean,
scripted NL project meeting run through the *production* pipeline on staging
(Whisper -> neutral speakers -> sovereign EU LLM). The real segments + summary
live in ``fixtures/meeting_sample.json``; this module just clones that fixture
into a workspace as a ``done`` meeting flagged ``is_sample``.

Idempotent: the sample's id is ``uuid5(workspace_id, "sample-meeting")`` so
provisioning is safe to call on every page load — it creates the row once and
returns the existing row thereafter.
"""

from __future__ import annotations

import functools
import json
import os
import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.meeting import Meeting

# Fixed namespace (not NAMESPACE_URL) so the derived sample id is stable across
# runs and scoped to this provisioner.
_SAMPLE_NS = uuid.UUID("6f3c1e2a-1101-4c64-9b0e-73616d706c65")

_FIXTURE_PATH = os.path.join(
    os.path.dirname(__file__), "fixtures", "meeting_sample.json"
)


@functools.lru_cache(maxsize=1)
def load_sample_fixture() -> dict:
    """Load (and cache) the canonical sample meeting fixture."""
    with open(_FIXTURE_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def sample_meeting_id(workspace_id: uuid.UUID) -> uuid.UUID:
    """Deterministic id for a workspace's sample meeting (idempotency key)."""
    return uuid.uuid5(_SAMPLE_NS, f"{workspace_id}:sample-meeting")


def ensure_sample_meeting(
    db: Session,
    workspace_id: uuid.UUID,
    uploaded_by_user_id: uuid.UUID | None = None,
) -> Meeting:
    """Return the workspace's sample meeting, creating it on first call.

    Safe to call repeatedly: the row is keyed by a deterministic id, so a second
    call just reads it back. Commits when it creates the row.
    """
    sample_id = sample_meeting_id(workspace_id)
    existing = (
        db.query(Meeting)
        .filter(Meeting.id == sample_id, Meeting.workspace_id == workspace_id)
        .first()
    )
    if existing is not None:
        return existing

    fixture = load_sample_fixture()
    meeting = Meeting(
        id=sample_id,
        workspace_id=workspace_id,
        uploaded_by_user_id=uploaded_by_user_id,
        title=fixture.get("title"),
        recording_key=None,  # the audio is not shipped; the summary is frozen
        status="done",
        language_detected=fixture.get("language"),
        language_confidence=fixture.get("language_confidence"),
        duration_seconds=fixture.get("duration_seconds"),
        segments=fixture.get("segments"),
        summary=fixture.get("summary"),
        is_sample=True,
        processed_at=datetime.now(timezone.utc),
    )
    db.add(meeting)
    db.commit()
    db.refresh(meeting)
    return meeting
