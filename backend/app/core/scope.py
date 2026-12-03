"""Repo-layer workspace scoping guard (NUM-457).

Every SELECT/UPDATE/DELETE against a workspace-scoped model must include a
`workspace_id = :value` predicate in its WHERE clause. Models opt in by
setting ``__workspace_scoped__ = True`` on the mapped class. The guard
fires from a ``do_orm_execute`` listener on the ORM Session and raises
:class:`WorkspaceScopeMissing` on violation.

Bypass
------
:func:`with_unscoped` is a context manager that disables the guard for
the duration of its block. It exists for background jobs and webhook
handlers that legitimately have no workspace context. Every call site
must appear in ``scope_allowlist.txt`` — :mod:`tests.test_scope_guard`
greps the source tree and fails if the two diverge.
"""

from __future__ import annotations

import contextvars
import functools
import inspect
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import event, inspect as sa_inspect
from sqlalchemy.orm import Session
from sqlalchemy.sql import visitors
from sqlalchemy.sql.dml import Delete, Update
from sqlalchemy.sql.selectable import Select

_unscoped: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "workspace_scope_unscoped", default=False
)


class WorkspaceScopeMissing(Exception):
    """Raised when a query against a workspace-scoped table omits ``workspace_id``."""


@contextmanager
def with_unscoped() -> Iterator[None]:
    """Disable the workspace scope guard for the body of this block.

    Use only for background jobs / webhook handlers that have no
    workspace context. Every call site must be listed in
    ``app/core/scope_allowlist.txt`` (enforced by test).
    """
    token = _unscoped.set(True)
    try:
        yield
    finally:
        _unscoped.reset(token)


def unscoped_legacy(func):
    """Decorator: run ``func`` inside :func:`with_unscoped`.

    Bridge for handlers that pre-date the workspace scope guard and have
    not yet been migrated to a workspace_id-aware repo. Each decorated
    file must be listed in ``scope_allowlist.txt``; the decorator goes
    away when the call site moves to the repo layer.
    """
    if inspect.iscoroutinefunction(func):
        @functools.wraps(func)
        async def async_wrapper(*args, **kwargs):
            with with_unscoped():
                return await func(*args, **kwargs)
        return async_wrapper

    @functools.wraps(func)
    def sync_wrapper(*args, **kwargs):
        with with_unscoped():
            return func(*args, **kwargs)
    return sync_wrapper


def _scoped_tables_in_stmt(stmt) -> set:
    """Return the set of workspace-scoped SQLAlchemy Tables touched by ``stmt``.

    Looks at ORM entity descriptions for Select (a single statement can
    target several entities, e.g. ``select(Call, User)``) and at the
    target table for Update/Delete.
    """
    tables: set = set()

    if isinstance(stmt, Select):
        for desc in stmt.column_descriptions:
            entity = desc.get("entity")
            if entity is None:
                continue
            if getattr(entity, "__workspace_scoped__", False):
                tables.add(sa_inspect(entity).local_table)
        return tables

    if isinstance(stmt, (Update, Delete)):
        # Update/Delete target a single entity in ORM mode.
        entity_desc = getattr(stmt, "entity_description", None)
        entity = entity_desc.get("entity") if entity_desc else None
        if entity is not None and getattr(entity, "__workspace_scoped__", False):
            tables.add(sa_inspect(entity).local_table)
        return tables

    return tables


def _where_has_workspace_filter(stmt, table) -> bool:
    """True iff stmt's WHERE clause references ``table.workspace_id``."""
    where = getattr(stmt, "whereclause", None)
    if where is None:
        return False
    for elem in visitors.iterate(where):
        col_table = getattr(elem, "table", None)
        col_name = getattr(elem, "name", None)
        if col_table is table and col_name == "workspace_id":
            return True
    return False


def _guard(orm_execute_state) -> None:
    """do_orm_execute hook: raise if a scoped table lacks workspace_id filter."""
    if _unscoped.get():
        return

    # NUM-1196: a column load re-fetches an already-identified row by primary
    # key (expired-attribute refresh, deferred column, post-commit reload). The
    # row's workspace was already fixed by the scoped query or INSERT that first
    # loaded it into the identity map, so this PK-identity reload cannot cross
    # workspaces even though its SELECT carries no workspace_id filter. Letting
    # it through removes the trap where `db.commit()` expires attributes and the
    # next attribute read trips the guard. (Relationship loads are NOT skipped —
    # they fetch other rows and must stay scoped.)
    if getattr(orm_execute_state, "is_column_load", False):
        return

    stmt = orm_execute_state.statement
    if not isinstance(stmt, (Select, Update, Delete)):
        return

    scoped_tables = _scoped_tables_in_stmt(stmt)
    if not scoped_tables:
        return

    for table in scoped_tables:
        if not _where_has_workspace_filter(stmt, table):
            raise WorkspaceScopeMissing(
                f"Query against workspace-scoped table {table.name!r} is missing "
                f"a workspace_id filter. Pass workspace_id explicitly via the "
                f"repo layer, or wrap the call in app.core.scope.with_unscoped() "
                f"and add the call site to app/core/scope_allowlist.txt. "
                f"(NUM-1196: if this fires right after db.commit(), you are "
                f"reading an expired attribute — the sync SessionLocal now sets "
                f"expire_on_commit=False, so read the object before recommitting "
                f"or refresh it inside a workspace-scoped query.)"
            )


def install_guard() -> None:
    """Register the guard on the global SQLAlchemy Session class.

    Idempotent — safe to call from app startup and from tests.
    """
    if not event.contains(Session, "do_orm_execute", _guard):
        event.listen(Session, "do_orm_execute", _guard)


install_guard()
