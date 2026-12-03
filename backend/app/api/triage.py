"""NUM-862 (D5): manager triage queue over the v3 evidence stream.

GET /triage?window=7d returns deterministically ranked rows a manager
should look at first, plus the refused calls for the REFUSED tab. The
composite is computed server-side from signals that already exist in
the persisted event stream — no LLM at queue time, weights are backend
constants (see app/services/triage.py).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.call import Call
from app.models.user import User
from app.repos import coaching as coaching_repo
from app.services.triage import (
    rank_triage_candidates,
    select_reference,
)
from app.services.coaching_v2.calibration import score_to_percentile

logger = logging.getLogger(__name__)
router = APIRouter()

_WINDOW_RE = re.compile(r"^([1-9]\d{0,2})d$")


@router.get("/triage")
def get_triage(
    principal: Annotated[Principal, Depends(get_principal)],
    window: str = "7d",
    db: Session = Depends(get_db),
):
    if principal.role != "manager":
        raise HTTPException(status_code=403, detail="Manager access required")

    match = _WINDOW_RE.match(window)
    if not match:
        raise HTTPException(
            status_code=422,
            detail="window must be a day window like '7d' (1-999 days)",
        )
    days = int(match.group(1))
    # call_date is a naive TIMESTAMP; compare naive-UTC to naive.
    since = (datetime.now(timezone.utc) - timedelta(days=days)).replace(tzinfo=None)

    rows = (
        db.query(Call, User)
        .join(User, Call.rep_id == User.id, isouter=True)
        .filter(Call.workspace_id == principal.workspace_id, Call.call_date >= since)
        .all()
    )

    coaching_by_call = coaching_repo.list_by_call_ids(
        principal.workspace_id, [call.id for call, _ in rows], db
    )
    team_scores = coaching_repo.list_rubric_overall_scores(
        principal.workspace_id, db
    )
    reference, _source = select_reference(team_scores)

    refused: list[dict] = []
    candidates: list[dict] = []
    for call, rep in rows:
        meta = {
            "call_id": str(call.id),
            "rep_name": rep.name if rep else None,
            "classified_call_type": call.classified_call_type,
            "call_date": call.call_date.isoformat() if call.call_date else None,
            "duration_seconds": call.duration_seconds,
            "prospect_type": call.prospect_type,
        }

        if call.scorability_verdict == "cannot_assess":
            trust = {
                "verdict": call.scorability_verdict,
                "reason": call.scorability_reason,
            }
            # NUM-862 (D6): the measured facts the gate refused on.
            # Key omitted on pre-migration rows.
            if call.trust_gate_metadata is not None:
                trust["metadata"] = call.trust_gate_metadata
            refused.append({**meta, "trust": trust})
            continue

        coaching = coaching_by_call.get(call.id)
        # Calls without a v3 rubric payload (pre-v3, still processing,
        # v1-only) carry none of the ranking inputs — they are not queue
        # candidates.
        if coaching is None or not coaching.rubrics:
            continue

        overall = (coaching.rubrics.get("scores") or {}).get("overall")
        percentile = (
            score_to_percentile(overall, reference)
            if overall is not None and reference
            else None
        )
        candidates.append({
            **meta,
            "trust": {
                "verdict": call.scorability_verdict,
                "reason": call.scorability_reason,
            },
            "overall_score": overall,
            "percentile": percentile,
            "event_timeline": coaching.event_timeline,
            "critic_deltas": coaching.critic_deltas,
        })

    return {
        "window": f"{days}d",
        "rows": rank_triage_candidates(candidates),
        "refused": refused,
    }
