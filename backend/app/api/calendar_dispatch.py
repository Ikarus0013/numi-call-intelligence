"""Internal auto-dispatch tick endpoint (NUM-1251, parent NUM-1245).

The non-interactive dispatch path. The standalone poller (``deploy/vexa-bot/
calendar-dispatcher``) runs next to the orchestrator on the compute box and hits
this every N seconds; one call runs one :func:`app.services.calendar.dispatch_due`
tick over every connected calendar.

Why an internal endpoint (not the poller calling the orchestrator + DB directly):
all the logic that decides *whether* to dispatch — rule evaluation, google_event
dedup, local-recorder back-off, the BotInvite write — already lives in the
backend next to the models, the scope guard and the crypto key. Keeping it here
means the poller stays a thin trigger and the whole decision is exercised by the
backend test suite, not reimplemented in a deploy container.

Auth is a shared service key (``X-Numi-Service-Key`` == ``AUTO_DISPATCH_SERVICE_
KEY``), constant-time compared. There is no human on this path, so an unset key
disables the surface (503) rather than letting it run unauthenticated.
"""

import hmac
import logging
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, status
from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.services.calendar import dispatch_due

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/internal/calendar", tags=["calendar-dispatch"])


def _require_service_key(
    x_numi_service_key: Annotated[str | None, Header()] = None,
) -> None:
    expected = settings.auto_dispatch_service_key
    if not expected:
        # No key configured for this environment: the whole non-interactive path
        # is off, and we say so honestly rather than accept anonymous ticks.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Auto-dispatch is not enabled in this environment.",
        )
    presented = x_numi_service_key or ""
    # Compare bytes, not str: compare_digest raises TypeError on non-ASCII str
    # input, which would turn a garbage header into a 500 instead of a 401.
    if not hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid service key.",
        )


# The key check is a decorator dependency, NOT a call inside the handler:
# FastAPI inserts decorator dependencies ahead of parameter dependencies, so an
# anonymous 401/503 is decided before Depends(get_db) ever checks out a pooled
# session (NUM-1339 — this route is ticked every N seconds).
@router.post("/auto-dispatch", dependencies=[Depends(_require_service_key)])
def run_auto_dispatch(db: Session = Depends(get_db)) -> dict:
    """Run one auto-dispatch tick. Returns the per-tick summary (connections
    scanned, bots dispatched, per-action counts) so the poller can log it."""
    if not settings.vexa_orchestrator_base_url:
        # Nothing to dispatch to — the same honesty rule the invite surface uses.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The bot orchestrator is not configured in this environment.",
        )

    result = dispatch_due(db)
    summary = result.summary()
    if result.dispatched or result.connection_errors:
        logger.info("auto-dispatch tick: %s", summary)
    return summary
