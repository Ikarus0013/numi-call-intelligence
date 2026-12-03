"""NUM-1164: new signups default to the configured product surface.

Covers two layers of the env-flag flip (no migration, existing workspaces
untouched):

* ``settings.default_product_mode`` resolves from ``DEFAULT_PRODUCT_MODE``,
  normalises case/whitespace, and falls back to ``'meeting'`` on any
  unrecognised value so a typo can't strand signups in a bad shell.
* The real ``POST /auth/v2/register`` creation path stamps the created
  workspace with that configured mode (defaulting to ``meeting``), and honours
  a flip back to ``sales``.
"""

from __future__ import annotations

import importlib.util
import sys

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_db
from app.main import app
from app.models.workspace import Workspace

# Reuse the register test's FakeDB harness (captures added ORM objects).
from tests.test_auth_v2 import FakeDB, _disable_rate_limit  # noqa: F401
from app.models.user import User


client = TestClient(app)


# ---------------------------------------------------------------------------
# config resolution
# ---------------------------------------------------------------------------

def _reload_config_with(monkeypatch, value):
    """Resolve default_product_mode from env via a PRIVATE copy of config.py.

    NUM-1195: this used to ``importlib.reload(app.core.config)``, which
    rebinds the module-global ``settings`` singleton to a brand-new object.
    Every module that did ``from app.core.config import settings`` (handlers,
    other test modules — all imported at collection time) keeps the ORPHANED
    old instance, while functions defined in config.py resolve ``settings``
    through the re-executed module dict, i.e. the NEW instance. Result: any
    later test that monkeypatches attributes on its imported ``settings``
    (e.g. test_onboarding's onboarding_force_emails) patches an object the
    app no longer reads — order-dependent failures across the whole suite.
    Executing config.py as a throwaway module leaves the live singleton
    untouched. (sys.modules registration before exec_module is required on
    Python 3.14 for file-loaded modules.)
    """
    if value is None:
        monkeypatch.delenv("DEFAULT_PRODUCT_MODE", raising=False)
    else:
        monkeypatch.setenv("DEFAULT_PRODUCT_MODE", value)
    import app.core.config as cfg

    spec = importlib.util.spec_from_file_location(
        "_num1164_config_probe", cfg.__file__
    )
    probe = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = probe
    try:
        spec.loader.exec_module(probe)
    finally:
        sys.modules.pop(spec.name, None)
    return probe.Settings().default_product_mode


@pytest.mark.parametrize(
    "env,expected",
    [
        (None, "meeting"),      # unset → meeting is the new default
        ("meeting", "meeting"),
        ("sales", "sales"),     # explicit revert
        ("SALES", "sales"),     # case-insensitive
        ("  meeting ", "meeting"),  # whitespace-trimmed
        ("bogus", "meeting"),   # unrecognised → safe fallback
        ("", "meeting"),        # empty → safe fallback
    ],
)
def test_default_product_mode_resolves(monkeypatch, env, expected):
    # No restore dance needed: the probe module is throwaway and the env var
    # is unwound by monkeypatch itself.
    assert _reload_config_with(monkeypatch, env) == expected


# ---------------------------------------------------------------------------
# creation path honours the configured mode
# ---------------------------------------------------------------------------

def _register(monkeypatch, mode):
    # Patch the live singleton the register handler reads at request time.
    import app.api.auth_v2 as auth_v2

    monkeypatch.setattr(auth_v2.settings, "default_product_mode", mode)
    db = FakeDB(rows={User: []})
    app.dependency_overrides[get_db] = lambda: db
    try:
        resp = client.post(
            "/auth/v2/register",
            json={
                "email": "fresh@example.com",
                "password": "strongpass1",
                "workspace_name": "Fresh Co",
            },
        )
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert resp.status_code == 204
    ws = next(o for o in db.added if isinstance(o, Workspace))
    return ws


def test_register_lands_in_meeting_by_default(monkeypatch, _disable_rate_limit):
    assert _register(monkeypatch, "meeting").product_mode == "meeting"


def test_register_honours_sales_revert(monkeypatch, _disable_rate_limit):
    # Flip the env back to sales → new signup lands in the sales app again.
    assert _register(monkeypatch, "sales").product_mode == "sales"
