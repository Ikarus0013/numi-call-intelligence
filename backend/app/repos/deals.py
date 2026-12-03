"""Workspace-scoped Deal / DealMemory repo helpers (NUM-857)."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.call import Call
from app.models.coaching_result import CoachingResult
from app.models.deal import Deal, DealMemory
from app.services.coaching_v2 import deal_memory as deal_memory_service


def get_deal(workspace_id: uuid.UUID, deal_id: uuid.UUID, db: Session) -> Deal | None:
    return (
        db.query(Deal)
        .filter(Deal.workspace_id == workspace_id, Deal.id == deal_id)
        .first()
    )


def get_memory(
    workspace_id: uuid.UUID, deal_id: uuid.UUID, db: Session
) -> DealMemory | None:
    return (
        db.query(DealMemory)
        .filter(
            DealMemory.workspace_id == workspace_id,
            DealMemory.deal_id == deal_id,
        )
        .first()
    )


def list_deal_call_timelines(
    workspace_id: uuid.UUID, deal_id: uuid.UUID, db: Session
) -> list[dict]:
    """The deal's calls with a persisted event timeline, oldest first.

    Returns the input contract of deal_memory.build_deal_memory:
    [{"call_id", "call_date", "timeline"}]. Calls without an analyzed
    timeline (still transcribing, refused by L0, pre-v2 rows) are
    excluded — the memory only ever contains grounded events.
    """
    rows = (
        db.query(Call, CoachingResult)
        .join(CoachingResult, CoachingResult.call_id == Call.id)
        .filter(
            Call.workspace_id == workspace_id,
            Call.deal_id == deal_id,
            CoachingResult.event_timeline.isnot(None),
        )
        .order_by(Call.call_date.asc().nulls_last(), Call.created_at.asc())
        .all()
    )
    return [
        {
            "call_id": str(call.id),
            "call_date": call.call_date.date().isoformat() if call.call_date else None,
            "timeline": coaching.event_timeline,
        }
        for call, coaching in rows
    ]


def rebuild_deal_memory(
    workspace_id: uuid.UUID, deal_id: uuid.UUID, db: Session
) -> DealMemory | None:
    """Rebuild and upsert the deal's memory from its analyzed calls.

    Deterministic full rebuild (not incremental): the memory is a pure
    function of the member calls' event timelines, so rebuilding from
    scratch keeps it consistent under re-analysis, call re-ordering and
    call removal. Returns None when the deal has no analyzed calls yet
    (an existing memory row is then deleted rather than left stale).
    Does not commit; the caller owns the transaction.
    """
    calls = list_deal_call_timelines(workspace_id, deal_id, db)
    row = get_memory(workspace_id, deal_id, db)
    if not calls:
        if row is not None:
            db.delete(row)
        return None

    memory = deal_memory_service.build_deal_memory(calls)
    if row is None:
        row = DealMemory(
            workspace_id=workspace_id,
            deal_id=deal_id,
            version=memory["version"],
            built_from_call_ids=memory["built_from_call_ids"],
            claim_ledger=memory["claim_ledger"],
            contradictions=memory["contradictions"],
            what_changed=memory["what_changed"],
            promise_ledger=memory["promise_ledger"],
        )
        db.add(row)
    else:
        row.version = memory["version"]
        row.built_from_call_ids = memory["built_from_call_ids"]
        row.claim_ledger = memory["claim_ledger"]
        row.contradictions = memory["contradictions"]
        row.what_changed = memory["what_changed"]
        row.promise_ledger = memory["promise_ledger"]
        for field in (
            "built_from_call_ids",
            "claim_ledger",
            "contradictions",
            "what_changed",
            "promise_ledger",
        ):
            flag_modified(row, field)
    return row


def memory_to_dict(row: DealMemory) -> dict:
    """Reassemble the build_deal_memory document shape from a stored row."""
    return {
        "version": row.version,
        "call_count": len(row.built_from_call_ids or []),
        "built_from_call_ids": row.built_from_call_ids,
        "claim_ledger": row.claim_ledger,
        "contradictions": row.contradictions,
        "what_changed": row.what_changed,
        "promise_ledger": row.promise_ledger,
    }
