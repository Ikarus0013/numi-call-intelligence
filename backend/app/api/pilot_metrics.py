"""Pilot observability metrics (NUM-1329).

A read-only aggregation over the caller's own `meetings` rows, powering the
pilot mini-dashboard: meetings processed per day, outcome breakdown by terminal
status, language mix, diarization degradation, processing latency, and the most
recent failures. The point is to SEE a tester's failure before they report it.

Deliberately workspace-scoped and manager-gated — it reuses the exact
`.filter(Meeting.workspace_id == principal.workspace_id)` pattern the rest of
`meetings.py` uses, so it opens no new cross-tenant surface. Global "before they
tell us" alerting across every workspace is the job of Sentry (wired into the
`process_meeting` error path, NUM-1329), not this endpoint.

Path is `/meetings-metrics` (not `/meetings/metrics`) so it can't be captured by
the `/meetings/{meeting_id}` route — the same collision `/meetings-config`
already sidesteps.

Note on "failures by stage": the pipeline persists only a flat `status` +
`error_reason` string, not a per-stage failure column, so the breakdown here is
by terminal status (error / no_speech / done / in-flight), NOT a true per-stage
attribution. Sentry carries the `stage` tag for the drill-down.
"""

from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.auth import Principal, get_principal
from app.core.database import get_db
from app.models.meeting import Meeting

router = APIRouter()

# Terminal states the dashboard treats as "finished" (vs. still in-flight).
_TERMINAL = {"done", "error", "no_speech"}
_FAILURE = {"error", "no_speech"}


def _require_manager(principal: Principal) -> None:
    # Meeting-assistant workspaces run "owner" as the top role; the sales shell
    # uses "manager". Accept either so a meeting-mode owner can see the board.
    if principal.role not in ("manager", "owner"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Manager access required",
        )


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    # created_at is a naive TIMESTAMP; processed_at is tz-aware. Normalise both
    # to aware-UTC so the latency subtraction never raises on mixed tzinfo.
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    # Nearest-rank on the sorted list; good enough for a pilot-volume board.
    k = max(0, min(len(sorted_vals) - 1, round((pct / 100) * (len(sorted_vals) - 1))))
    return sorted_vals[k]


@router.get("/meetings-metrics")
def meetings_metrics(
    principal: Annotated[Principal, Depends(get_principal)],
    db: Session = Depends(get_db),
    days: int = Query(14, ge=1, le=90),
):
    """Aggregate the caller's meetings over the trailing `days` window.

    Everything is computed in Python from a single windowed query — pilot volume
    is low and it keeps the outcome/latency math in one obvious place.
    """
    _require_manager(principal)

    now = datetime.now(timezone.utc)
    window_start = now - timedelta(days=days)

    rows = (
        db.query(Meeting)
        .filter(
            Meeting.workspace_id == principal.workspace_id,
            Meeting.created_at >= window_start,
            Meeting.is_sample.is_(False),  # onboarding sample isn't a real run
        )
        .order_by(Meeting.created_at.desc())
        .all()
    )

    # Per-day processed counts (by created_at date), pre-seeded so gaps render
    # as zeros rather than missing bars.
    per_day: dict[str, int] = {
        (now.date() - timedelta(days=i)).isoformat(): 0 for i in range(days)
    }
    status_breakdown: dict[str, int] = {}
    language_mix: dict[str, int] = {}
    latencies: list[float] = []
    degraded = 0
    recent_failures: list[dict] = []

    for m in rows:
        created = _as_utc(m.created_at)
        if created is not None:
            key = created.date().isoformat()
            if key in per_day:
                per_day[key] += 1

        status_breakdown[m.status] = status_breakdown.get(m.status, 0) + 1

        lang = m.language_detected or "unknown"
        language_mix[lang] = language_mix.get(lang, 0) + 1

        if m.diarization_degraded:
            degraded += 1

        if m.status == "done" and created is not None:
            processed = _as_utc(m.processed_at)
            if processed is not None:
                latencies.append(max(0.0, (processed - created).total_seconds()))

        if m.status in _FAILURE and len(recent_failures) < 20:
            recent_failures.append(
                {
                    "meeting_id": str(m.id),
                    "title": m.title,
                    "status": m.status,
                    "error_reason": m.error_reason,
                    "language": m.language_detected,
                    "created_at": created.isoformat() if created else None,
                }
            )

    total = len(rows)
    terminal = sum(status_breakdown.get(s, 0) for s in _TERMINAL)
    failures = sum(status_breakdown.get(s, 0) for s in _FAILURE)
    latencies.sort()

    return {
        "window_days": days,
        "generated_at": now.isoformat(),
        "totals": {
            "meetings": total,
            "terminal": terminal,
            "in_flight": total - terminal,
            "failures": failures,
            "diarization_degraded": degraded,
            # Rate over terminal runs only — an in-flight meeting isn't a failure
            # yet, and dividing by `total` would understate a real problem.
            "failure_rate": round(failures / terminal, 4) if terminal else None,
            "degraded_rate": round(degraded / terminal, 4) if terminal else None,
        },
        "meetings_per_day": [
            {"date": d, "count": per_day[d]} for d in sorted(per_day)
        ],
        "status_breakdown": status_breakdown,
        "language_mix": language_mix,
        "latency_seconds": {
            "count": len(latencies),
            "median": _percentile(latencies, 50),
            "p95": _percentile(latencies, 95),
            "max": latencies[-1] if latencies else None,
        },
        "recent_failures": recent_failures,
    }
