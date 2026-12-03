import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.call import Call
from app.models.coaching_result import CoachingResult
from app.models.user import User
from app.models.workspace import WorkspaceMember
from app.schemas.coaching import POSITIVE_ISSUE_TAGS

router = APIRouter()


def _week_start_for(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _compute_streak(call_dates: list[date]) -> int:
    if not call_dates:
        return 0
    weeks_with_calls: set[date] = {_week_start_for(d) for d in call_dates}
    today = datetime.now(timezone.utc).date()
    current_week = _week_start_for(today)
    streak = 0
    while current_week in weeks_with_calls:
        streak += 1
        current_week -= timedelta(weeks=1)
    return streak


@router.get("/performance")
def get_performance(
    principal: Annotated[Principal, Depends(get_principal)],
    rep_id: uuid.UUID | None = Query(default=None),
    db: Session = Depends(get_db),
):
    # Reps always see their own data; a manager may target any rep that is
    # a member of the active workspace. Manager with no rep_id: their own
    # data (per spec, simplest).
    if principal.role == "rep" or rep_id is None:
        target_rep_id = principal.user_id
    else:
        membership = (
            db.query(WorkspaceMember)
            .filter(
                WorkspaceMember.workspace_id == principal.workspace_id,
                WorkspaceMember.user_id == rep_id,
            )
            .first()
        )
        if membership is None:
            raise HTTPException(status_code=404, detail="User not found")
        target_rep_id = rep_id

    target_rep = db.query(User).filter(User.id == target_rep_id).first()
    if target_rep is None:
        raise HTTPException(status_code=404, detail="User not found")

    now = datetime.now(timezone.utc)
    thirty_days_ago = now - timedelta(days=30)
    week_start = datetime(
        *(_week_start_for(now.date()).timetuple()[:3]), tzinfo=timezone.utc
    )

    done_calls = (
        db.query(Call)
        .filter(
            Call.workspace_id == principal.workspace_id,
            Call.rep_id == target_rep.id,
            Call.status == "done",
        )
        .all()
    )

    total_calls = len(done_calls)
    calls_this_week = sum(
        1 for c in done_calls if c.call_date and c.call_date >= week_start.replace(tzinfo=None)
    )

    all_call_dates = [
        c.call_date.date() for c in done_calls if c.call_date
    ]
    streak_weeks = _compute_streak(all_call_dates)

    recent_call_ids = [c.id for c in done_calls if c.call_date and c.call_date >= thirty_days_ago.replace(tzinfo=None)]
    coaching_rows = (
        db.query(CoachingResult)
        .filter(
            CoachingResult.workspace_id == principal.workspace_id,
            CoachingResult.call_id.in_(recent_call_ids),
        )
        .all()
        if recent_call_ids
        else []
    )

    call_date_by_id: dict[uuid.UUID, datetime] = {
        c.id: c.call_date for c in done_calls if c.call_date
    }

    trend_entries = []
    for row in sorted(coaching_rows, key=lambda r: call_date_by_id.get(r.call_id, datetime.min)):
        call_date = call_date_by_id.get(row.call_id)
        if call_date:
            trend_entries.append({
                "date": call_date.date().isoformat(),
                "overall": row.overall_score,
                "discovery": row.discovery_score,
                "objection_handling": row.objection_handling_score,
            })

    if coaching_rows:
        skill_averages = {
            "overall": round(sum(r.overall_score for r in coaching_rows) / len(coaching_rows)),
            "discovery": round(sum(r.discovery_score for r in coaching_rows) / len(coaching_rows)),
            "objection_handling": round(sum(r.objection_handling_score for r in coaching_rows) / len(coaching_rows)),
        }
    else:
        skill_averages = {"overall": None, "discovery": None, "objection_handling": None}

    weakness_tags = [
        tag
        for r in coaching_rows
        for tag in (r.issue_tags or [])
        if tag not in POSITIVE_ISSUE_TAGS
    ]
    tag_counts = Counter(weakness_tags).most_common(5)
    weak_tags = [{"tag": tag, "count": count} for tag, count in tag_counts]

    return {
        "rep_id": str(target_rep.id),
        "rep_name": target_rep.name,
        "score_trend": trend_entries,
        "skill_averages": skill_averages,
        "weak_tags": weak_tags,
        "streak_weeks": streak_weeks,
        "total_calls": total_calls,
        "calls_this_week": calls_this_week,
    }
