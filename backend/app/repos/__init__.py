"""Workspace-aware repository layer (NUM-457).

Every helper in this package takes ``workspace_id`` (or a
:class:`~app.core.auth.Principal`) as its first argument and applies it
as a filter on every query. The guard in :mod:`app.core.scope` enforces
that any code path missing this filter raises immediately.
"""
