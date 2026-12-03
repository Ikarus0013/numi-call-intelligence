import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.user import User
from app.repos import calls as calls_repo
from app.repos import coaching as coaching_repo
from app.schemas.coaching import POSITIVE_ISSUE_TAGS

router = APIRouter()


def _require_manager(principal: Principal) -> None:
    if principal.role != "manager":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Manager access required",
        )


def _week_start_for(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _week_start() -> datetime:
    monday = _week_start_for(datetime.now(timezone.utc).date())
    return datetime(monday.year, monday.month, monday.day, tzinfo=timezone.utc)


def _iso_week_key(d: date) -> str:
    iso = d.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


@router.get("/dashboard")
def get_dashboard(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _require_manager(principal)
    since = _week_start()

    calls_this_week = calls_repo.calls_in_window(
        principal.workspace_id, db, since=since, status="done"
    )
    call_ids = [c.id for c in calls_this_week]

    coaching_by_call = coaching_repo.list_by_call_ids(
        principal.workspace_id, call_ids, db
    )
    coaching_rows = list(coaching_by_call.values())

    avg_score = (
        round(sum(r.overall_score for r in coaching_rows) / len(coaching_rows))
        if coaching_rows
        else None
    )

    weakness_tags = [
        tag
        for r in coaching_rows
        for tag in (r.issue_tags or [])
        if tag not in POSITIVE_ISSUE_TAGS
    ]
    top_issue_tag = (
        Counter(weakness_tags).most_common(1)[0][0] if weakness_tags else None
    )

    active_rep_count = len({c.rep_id for c in calls_this_week if c.rep_id})

    return {
        "total_calls_this_week": len(calls_this_week),
        "avg_score": avg_score,
        "top_issue_tag": top_issue_tag,
        "active_rep_count": active_rep_count,
    }


@router.get("/reps")
def list_reps(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
):
    _require_manager(principal)
    since = _week_start()
    # User is not workspace-scoped — the workspace boundary on reps comes
    # from WorkspaceMember; preserved here as `User.role == "rep"` until a
    # follow-up ticket scopes the rep roster via WorkspaceMember.
    reps = db.query(User).filter(User.role == "rep").all()

    calls_this_week = calls_repo.calls_in_window(
        principal.workspace_id, db, since=since, status="done"
    )
    call_ids_by_rep: dict[uuid.UUID, list[uuid.UUID]] = {}
    for c in calls_this_week:
        if c.rep_id:
            call_ids_by_rep.setdefault(c.rep_id, []).append(c.id)

    all_call_ids = [c.id for c in calls_this_week]
    coaching_by_call = coaching_repo.list_by_call_ids(
        principal.workspace_id, all_call_ids, db
    )

    result = []
    for rep in reps:
        rep_call_ids = call_ids_by_rep.get(rep.id, [])
        coaching_rows = [coaching_by_call[cid] for cid in rep_call_ids if cid in coaching_by_call]

        avg_score = (
            round(sum(r.overall_score for r in coaching_rows) / len(coaching_rows))
            if coaching_rows
            else None
        )
        weakness_tags = [
            tag
            for r in coaching_rows
            for tag in (r.issue_tags or [])
            if tag not in POSITIVE_ISSUE_TAGS
        ]
        top_weakness = (
            Counter(weakness_tags).most_common(1)[0][0] if weakness_tags else None
        )

        result.append({
            "rep_id": str(rep.id),
            "name": rep.name,
            "calls_this_week": len(rep_call_ids),
            "avg_score": avg_score,
            "top_weakness": top_weakness,
        })

    return result


@router.get("/reps/score-trend")
def reps_score_trend(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
    weeks: int = Query(default=4, ge=1, le=26),
):
    _require_manager(principal)
    today = datetime.now(timezone.utc).date()
    current_week_start = _week_start_for(today)
    earliest_week_start = current_week_start - timedelta(weeks=weeks - 1)
    window_start = datetime(
        earliest_week_start.year,
        earliest_week_start.month,
        earliest_week_start.day,
        tzinfo=timezone.utc,
    )

    week_keys: list[str] = []
    week_starts: list[date] = []
    for i in range(weeks):
        ws = earliest_week_start + timedelta(weeks=i)
        week_starts.append(ws)
        week_keys.append(_iso_week_key(ws))

    reps = db.query(User).filter(User.role == "rep").all()

    calls_in_window = calls_repo.calls_in_window(
        principal.workspace_id,
        db,
        since=window_start.replace(tzinfo=None),
        status="done",
    )
    call_ids = [c.id for c in calls_in_window]

    coaching_by_call = coaching_repo.list_by_call_ids(
        principal.workspace_id, call_ids, db
    )

    # rep_id -> week_key -> {"calls": int, "scores": [int, ...]}
    per_rep_week: dict[uuid.UUID, dict[str, dict]] = {}
    for c in calls_in_window:
        if not c.rep_id or not c.call_date:
            continue
        wk = _iso_week_key(_week_start_for(c.call_date.date()))
        bucket = per_rep_week.setdefault(c.rep_id, {}).setdefault(
            wk, {"calls": 0, "scores": []}
        )
        bucket["calls"] += 1
        coaching = coaching_by_call.get(c.id)
        if coaching is not None:
            bucket["scores"].append(coaching.overall_score)

    out_reps = []
    for rep in reps:
        weekly = []
        for wk in week_keys:
            bucket = per_rep_week.get(rep.id, {}).get(wk)
            if bucket and bucket["scores"]:
                avg = round(sum(bucket["scores"]) / len(bucket["scores"]))
            else:
                avg = None
            weekly.append({
                "week": wk,
                "calls": bucket["calls"] if bucket else 0,
                "avg_score": avg,
            })
        out_reps.append({"rep_id": str(rep.id), "weekly": weekly})

    return {"weeks": week_keys, "reps": out_reps}
