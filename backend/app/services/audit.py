"""Audit log write path + integrity tooling (NUM-404, plan NUM-403).

Single source of truth for emitting audit events. Routes/services call
:func:`record` (state-changing actions, synchronous in the request txn) or
:func:`record_async` (read events, buffered + flushed off the hot path).

Hash chain
----------
Each workspace has an independent append-only chain. A new row's
``row_hash = sha256(prev_hash || canonical_json(row))`` where ``prev_hash``
is the previous row's ``row_hash`` for that workspace. Appends are serialized
per workspace with a Postgres transaction-level advisory lock so concurrent
writers (sync request + async flush) cannot fork the chain.

Read buffering
--------------
``call.read`` events are enqueued to an in-process queue drained by a single
daemon worker (its own DB session). At-most-once by design: events buffered
in memory are lost on crash. This keeps read latency off the audit write
path. Tests call :func:`flush_async` to drain deterministically.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import queue
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.models.audit_event import AuditEvent, AuditRetentionLog

log = logging.getLogger(__name__)


# --- Action / target / actor catalogs (plan §"Actions logged (v1)") ---------
class Action:
    CALL_READ = "call.read"
    CALL_WRITE = "call.write"
    MEETING_WRITE = "meeting.write"  # NUM-1064 sovereign meeting upload
    MEETING_DELETE = "meeting.delete"  # NUM-1160 hard delete (recording + derived)
    WORKSPACE_SETTINGS = "workspace.settings"
    REP_INVITE = "rep.invite"
    DATA_EXPORT = "data.export"
    ACCOUNT_DELETE = "account.delete"
    AUTH_LOGIN = "auth.login"
    API_KEY_LIFECYCLE = "api_key.lifecycle"


class Target:
    CALL = "call"
    MEETING = "meeting"  # NUM-1064
    WORKSPACE = "workspace"
    REP = "rep"
    EXPORT = "export"
    ACCOUNT = "account"
    USER = "user"
    API_KEY = "api_key"


class Actor:
    USER = "user"
    SYSTEM = "system"
    API_KEY = "api_key"
    WEBHOOK = "webhook"


@dataclass(frozen=True)
class AuditContext:
    """Who/where an action came from. Built once per request from the caller."""

    workspace_id: uuid.UUID
    actor_user_id: uuid.UUID | None = None
    actor_type: str = Actor.USER
    ip: str | None = None
    user_agent: str | None = None
    request_id: uuid.UUID | None = None


def fields_from_request(request) -> dict:
    """Pull (ip, user_agent, request_id) off a Starlette/FastAPI request.

    Duck-typed so it stays out of the FastAPI import graph. ``request_id`` is
    taken from an ``X-Request-ID`` header when it parses as a UUID, else None.
    """
    ip: str | None = None
    client = getattr(request, "client", None)
    if client is not None:
        ip = client.host
    if not ip:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            ip = forwarded.split(",")[0].strip()
    request_id: uuid.UUID | None = None
    raw = request.headers.get("X-Request-ID")
    if raw:
        try:
            request_id = uuid.UUID(raw)
        except ValueError:
            request_id = None
    return {
        "ip": ip,
        "user_agent": request.headers.get("User-Agent"),
        "request_id": request_id,
    }


def _coerce_ip(ip: str | None) -> str | None:
    """Return a valid IP string or None. A malformed proxy header must never
    break the business action that triggered the audit write."""
    if not ip:
        return None
    try:
        return str(ipaddress.ip_address(ip))
    except ValueError:
        return None


def _canonical_json(payload: dict) -> bytes:
    """Stable serialization used as the hashed body. Sorted keys, no spaces,
    UUID/datetime coerced to their string forms."""
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")


def _compute_row_hash(prev_hash: bytes | None, fields: dict) -> bytes:
    h = hashlib.sha256()
    if prev_hash:
        h.update(prev_hash)
    h.update(_canonical_json(fields))
    return h.digest()


def _lock_workspace_chain(db: Session, workspace_id: uuid.UUID) -> None:
    """Serialize appends for one workspace (xact-scoped advisory lock)."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"audit_chain:{workspace_id}"},
    )


def _latest_row_hash(db: Session, workspace_id: uuid.UUID) -> bytes | None:
    return (
        db.query(AuditEvent.row_hash)
        .filter(AuditEvent.workspace_id == workspace_id)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1)
        .scalar()
    )


def _build_event(db: Session, *, ctx: AuditContext, action_type: str,
                 target_type: str, target_id: uuid.UUID | None,
                 metadata: dict, created_at: datetime) -> AuditEvent:
    """Compute the chained hash and return an unflushed AuditEvent.

    Caller must hold the workspace chain lock for the current txn.
    """
    event_id = uuid.uuid4()
    ip = _coerce_ip(ctx.ip)
    prev_hash = _latest_row_hash(db, ctx.workspace_id)
    hashed_fields = {
        "id": str(event_id),
        "workspace_id": str(ctx.workspace_id),
        "actor_user_id": str(ctx.actor_user_id) if ctx.actor_user_id else None,
        "actor_type": ctx.actor_type,
        "action_type": action_type,
        "target_type": target_type,
        "target_id": str(target_id) if target_id else None,
        "ip": ip,
        "user_agent": ctx.user_agent,
        "request_id": str(ctx.request_id) if ctx.request_id else None,
        "metadata": metadata,
        "created_at": created_at.isoformat(),
    }
    row_hash = _compute_row_hash(prev_hash, hashed_fields)
    return AuditEvent(
        id=event_id,
        workspace_id=ctx.workspace_id,
        actor_user_id=ctx.actor_user_id,
        actor_type=ctx.actor_type,
        action_type=action_type,
        target_type=target_type,
        target_id=target_id,
        ip=ip,
        user_agent=ctx.user_agent,
        request_id=ctx.request_id,
        audit_metadata=metadata,
        prev_hash=prev_hash,
        row_hash=row_hash,
        created_at=created_at,
    )


def record(
    db: Session,
    ctx: AuditContext,
    action_type: str,
    target_type: str,
    *,
    target_id: uuid.UUID | None = None,
    metadata: dict | None = None,
) -> AuditEvent:
    """Append one event synchronously inside the caller's transaction.

    The event is added (and flushed) to ``db`` but **not committed**: it
    commits/rolls back atomically with the business write that triggered it.
    Use for all state-changing actions.
    """
    created_at = datetime.now(timezone.utc)
    _lock_workspace_chain(db, ctx.workspace_id)
    event = _build_event(
        db,
        ctx=ctx,
        action_type=action_type,
        target_type=target_type,
        target_id=target_id,
        metadata=metadata or {},
        created_at=created_at,
    )
    db.add(event)
    db.flush()
    return event


# --- Async read-event buffer -------------------------------------------------
_BUFFER: "queue.Queue[dict]" = queue.Queue(maxsize=10_000)
_WORKER_LOCK = threading.Lock()
_worker: threading.Thread | None = None
# Pending = enqueued but not yet persisted (or dropped). flush_async() waits
# on this so tests/shutdown can drain deterministically.
_pending_cond = threading.Condition()
_pending = 0


def _drain_batch(max_items: int = 100) -> list[dict]:
    batch: list[dict] = []
    try:
        batch.append(_BUFFER.get(timeout=1.0))
    except queue.Empty:
        return batch
    while len(batch) < max_items:
        try:
            batch.append(_BUFFER.get_nowait())
        except queue.Empty:
            break
    return batch


def _persist_batch(batch: list[dict]) -> None:
    """Persist a buffered batch. Groups by workspace, holds the chain lock per
    workspace, appends in arrival order. One txn for the whole batch."""
    if not batch:
        return
    db = SessionLocal()
    try:
        by_ws: dict[uuid.UUID, list[dict]] = {}
        for item in batch:
            by_ws.setdefault(item["ctx"].workspace_id, []).append(item)
        for workspace_id, items in by_ws.items():
            _lock_workspace_chain(db, workspace_id)
            for item in items:
                event = _build_event(
                    db,
                    ctx=item["ctx"],
                    action_type=item["action_type"],
                    target_type=item["target_type"],
                    target_id=item["target_id"],
                    metadata=item["metadata"],
                    created_at=item["created_at"],
                )
                db.add(event)
                # Flush per event so the next row's prev_hash lookup sees it
                # (otherwise the whole batch forks off the same parent).
                db.flush()
        db.commit()
    except Exception:
        db.rollback()
        log.exception("audit async flush failed; %d event(s) dropped", len(batch))
    finally:
        db.close()


def _worker_loop() -> None:
    global _pending
    while True:
        batch = _drain_batch()
        if not batch:
            continue
        try:
            _persist_batch(batch)
        finally:
            with _pending_cond:
                _pending -= len(batch)
                _pending_cond.notify_all()


def _ensure_worker() -> None:
    global _worker
    if _worker is not None and _worker.is_alive():
        return
    with _WORKER_LOCK:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(
                target=_worker_loop, name="audit-flush", daemon=True
            )
            _worker.start()


def record_async(
    ctx: AuditContext,
    action_type: str,
    target_type: str,
    *,
    target_id: uuid.UUID | None = None,
    metadata: dict | None = None,
) -> None:
    """Buffer a read event for off-hot-path persistence. Never raises into the
    caller: a full buffer drops the event (at-most-once, by design)."""
    global _pending
    item = {
        "ctx": ctx,
        "action_type": action_type,
        "target_type": target_type,
        "target_id": target_id,
        "metadata": metadata or {},
        "created_at": datetime.now(timezone.utc),
    }
    with _pending_cond:
        try:
            _BUFFER.put_nowait(item)
        except queue.Full:
            log.warning("audit buffer full; dropping %s event", action_type)
            return
        _pending += 1
    _ensure_worker()


def flush_async(timeout: float = 5.0) -> bool:
    """Block until every buffered event is persisted (or dropped). Returns True
    if drained within ``timeout``. For tests and graceful shutdown — not used
    on the request path."""
    _ensure_worker()
    with _pending_cond:
        return _pending_cond.wait_for(lambda: _pending == 0, timeout=timeout)


# --- Integrity verification --------------------------------------------------
@dataclass
class ChainVerification:
    workspace_id: uuid.UUID
    ok: bool
    checked: int
    first_broken_id: uuid.UUID | None = None
    broken_reason: str | None = None
    errors: list[str] = field(default_factory=list)


def verify_chain(db: Session, workspace_id: uuid.UUID, *, since: datetime | None = None) -> ChainVerification:
    """Recompute the per-workspace hash chain and report the first break.

    ``since`` limits the scan window (the daily cron passes the last 24h).
    When windowed, the first row's ``prev_hash`` is trusted as the anchor.
    """
    q = (
        db.query(AuditEvent)
        .filter(AuditEvent.workspace_id == workspace_id)
        .order_by(AuditEvent.created_at.asc(), AuditEvent.id.asc())
    )
    if since is not None:
        q = q.filter(AuditEvent.created_at >= since)
    rows = q.all()

    result = ChainVerification(workspace_id=workspace_id, ok=True, checked=len(rows))
    expected_prev: bytes | None = rows[0].prev_hash if rows else None
    for row in rows:
        if row.prev_hash != expected_prev:
            result.ok = False
            result.first_broken_id = row.id
            result.broken_reason = "prev_hash mismatch (chain break)"
            break
        # Redacted rows: PII columns were intentionally nulled, so the content
        # hash no longer matches. Linkage (prev_hash/row_hash) is untouched and
        # still validated above + carried forward below.
        if row.redacted_at is not None:
            expected_prev = row.row_hash
            continue
        recomputed = _compute_row_hash(
            row.prev_hash,
            {
                "id": str(row.id),
                "workspace_id": str(row.workspace_id),
                "actor_user_id": str(row.actor_user_id) if row.actor_user_id else None,
                "actor_type": row.actor_type,
                "action_type": row.action_type,
                "target_type": row.target_type,
                "target_id": str(row.target_id) if row.target_id else None,
                "ip": str(row.ip) if row.ip else None,
                "user_agent": row.user_agent,
                "request_id": str(row.request_id) if row.request_id else None,
                "metadata": row.audit_metadata,
                "created_at": row.created_at.isoformat(),
            },
        )
        if recomputed != row.row_hash:
            result.ok = False
            result.first_broken_id = row.id
            result.broken_reason = "row_hash mismatch (row tampered)"
            break
        expected_prev = row.row_hash
    return result


# --- Retention / GDPR --------------------------------------------------------
# Floor on retention: never purge below 1 year (plan §"Retention", done-when).
RETENTION_FLOOR_DAYS = 365
# Default retention for audit_events (SOC2 Type II look-back).
RETENTION_DEFAULT_DAYS = 730

# Fields inside metadata that carry PII and must be redacted on account delete.
_PII_METADATA_KEYS = ("email", "name", "invited_email", "ip", "user_agent")


def purge_expired(
    db: Session, workspace_id: uuid.UUID, *, retention_days: int = RETENTION_DEFAULT_DAYS
) -> int:
    """Delete audit rows older than ``retention_days`` (floored at 365) for one
    workspace and record the sweep in ``audit_retention_log`` (never purged).

    DELETE is gated by the append-only trigger; this sets the ``audit.allow_purge``
    session GUC for the current transaction. Caller commits.
    """
    days = max(retention_days, RETENTION_FLOOR_DAYS)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    db.execute(text("SET LOCAL audit.allow_purge = 'on'"))
    deleted = (
        db.query(AuditEvent)
        .filter(
            AuditEvent.workspace_id == workspace_id,
            AuditEvent.created_at < cutoff,
        )
        .delete(synchronize_session=False)
    )
    db.add(
        AuditRetentionLog(
            workspace_id=workspace_id,
            operation="purge_expired",
            rows_affected=deleted,
            detail={"retention_days": days},
        )
    )
    return deleted


def purge_pii(db: Session, workspace_id: uuid.UUID, user_id: uuid.UUID) -> int:
    """GDPR Art. 17: redact PII for a deleted user while preserving the audit
    rows + chain. Nulls actor-identifying columns and strips named PII keys
    from metadata, then stamps ``redacted_at``. Rows are *not* deleted (they
    document privileged actions, Art. 30) and the hashes are left untouched so
    chain linkage stays valid; :func:`verify_chain` skips the content recompute
    for redacted rows. A marker is recorded in ``audit_retention_log``.

    The append-only trigger blocks UPDATEs unless the ``audit.allow_redaction``
    session GUC is set, so this routine sets it for the current transaction.

    Returns the number of redacted rows. Caller commits.
    """
    # Permit the controlled redaction UPDATE for this transaction only.
    db.execute(text("SET LOCAL audit.allow_redaction = 'on'"))
    now = datetime.now(timezone.utc)
    rows = (
        db.query(AuditEvent)
        .filter(
            AuditEvent.workspace_id == workspace_id,
            AuditEvent.actor_user_id == user_id,
            AuditEvent.redacted_at.is_(None),
        )
        .all()
    )
    affected = 0
    for row in rows:
        meta = dict(row.audit_metadata or {})
        for key in _PII_METADATA_KEYS:
            if key in meta:
                meta[key] = "[redacted]"
        row.audit_metadata = meta
        row.ip = None
        row.user_agent = None
        row.redacted_at = now
        affected += 1
    db.flush()
    db.add(
        AuditRetentionLog(
            workspace_id=workspace_id,
            operation="purge_pii",
            rows_affected=affected,
            detail={"user_id": str(user_id)},
        )
    )
    return affected
