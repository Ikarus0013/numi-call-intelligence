"""Workspace-scoped CoachingResult repo helpers."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy.orm import Session

from app.models.call import Call
from app.models.coaching_result import CoachingResult


def get_by_call_id(
    workspace_id: uuid.UUID, call_id: uuid.UUID, db: Session
) -> CoachingResult | None:
    return (
        db.query(CoachingResult)
        .filter(
            CoachingResult.workspace_id == workspace_id,
            CoachingResult.call_id == call_id,
        )
        .first()
    )


def list_by_call_ids(
    workspace_id: uuid.UUID,
    call_ids: Sequence[uuid.UUID],
    db: Session,
) -> dict[uuid.UUID, CoachingResult]:
    if not call_ids:
        return {}
    rows = (
        db.query(CoachingResult)
        .filter(
            CoachingResult.workspace_id == workspace_id,
            CoachingResult.call_id.in_(list(call_ids)),
        )
        .all()
    )
    return {row.call_id: row for row in rows}


def list_rubric_overall_scores(
    workspace_id: uuid.UUID, db: Session
) -> list[int]:
    """All v3 overall rubric scores in this workspace (the team corpus).

    Pulls only the JSONB path, not whole rubric payloads. Rows whose
    rubrics lack a numeric ``scores.overall`` (e.g. every item n/a) are
    skipped.
    """
    rows = (
        db.query(CoachingResult.rubrics[("scores", "overall")].astext)
        .filter(
            CoachingResult.workspace_id == workspace_id,
            CoachingResult.rubrics.isnot(None),
        )
        .all()
    )
    scores: list[int] = []
    for (raw,) in rows:
        if raw is None:
            continue
        try:
            scores.append(int(round(float(raw))))
        except (TypeError, ValueError):
            continue
    return scores


def list_rep_rubric_overall_scores(
    workspace_id: uuid.UUID,
    rep_id: uuid.UUID,
    db: Session,
    *,
    exclude_call_id: uuid.UUID | None = None,
) -> list[int]:
    """One rep's prior v3 overall scores (NUM-854 own-best baseline).

    Same JSONB-path projection as the team variant, joined through
    `calls.rep_id`. `exclude_call_id` keeps the call being synthesized
    out of its own baseline.
    """
    query = (
        db.query(CoachingResult.rubrics[("scores", "overall")].astext)
        .join(Call, Call.id == CoachingResult.call_id)
        .filter(
            CoachingResult.workspace_id == workspace_id,
            CoachingResult.rubrics.isnot(None),
            Call.rep_id == rep_id,
        )
    )
    if exclude_call_id is not None:
        query = query.filter(CoachingResult.call_id != exclude_call_id)
    scores: list[int] = []
    for (raw,) in query.all():
        if raw is None:
            continue
        try:
            scores.append(int(round(float(raw))))
        except (TypeError, ValueError):
            continue
    return scores
