"""NUM-1520: SALES_SURFACE_ENABLED kill switch — router mount contract.

The 12 legacy sales routers are mounted only when SALES_SURFACE_ENABLED=true;
with the flag off (the production default) every legacy path 404s because the
router is absent, while the shared surface (auth, me, settings, quota,
consent, meetings, /mcp/v1, /webhooks/cal) stays mounted.

conftest.py forces SALES_SURFACE_ENABLED=true for the whole suite so the
existing sales tests keep exercising the flag-ON product. Mounting happens at
`app.main` import time, so the flag-OFF app cannot be built in this process —
the flag-off assertions run `python -c` in a subprocess with the env forced
off and inspect the route table there.
"""

import json
import os
import subprocess
import sys

# Route prefixes that must exist ONLY while the sales surface is enabled.
LEGACY_PREFIXES = [
    "/calls",
    "/dashboard",
    "/reps",  # lives on the dashboard router
    "/deals",
    "/performance",
    "/insights",
    "/triage",
    "/practice",
    "/training",
    "/coaching",
    "/anchor-labeler",
    "/webhooks/hubspot",
    "/ws/live",
]

# Spot-check of the shared surface that must survive the kill switch.
SHARED_PREFIXES = [
    "/auth/",
    "/users/me",
    "/meetings",
    "/mcp/v1",
    "/quota",
    "/api/workspaces/{workspace_id}/consent",
    "/webhooks/cal",
    "/onboarding",
]

# FastAPI >=0.139 keeps include_router results as lazy _IncludedRouter
# wrappers (no .path) until first request — recurse into original_router so
# the dump works on both old (flattened) and new (lazy) versions.
_DUMP_ROUTES = (
    "import json, sys\n"
    "from app.main import app\n"
    "def walk(routes):\n"
    "    for r in routes:\n"
    "        p = getattr(r, 'path', None)\n"
    "        if p is not None:\n"
    "            yield p\n"
    "        orig = getattr(r, 'original_router', None)\n"
    "        if orig is not None:\n"
    "            yield from walk(orig.routes)\n"
    "json.dump(sorted(set(walk(app.router.routes))), sys.stdout)\n"
)


def _route_paths(sales_surface_enabled: bool) -> list[str]:
    env = dict(os.environ)
    env["SALES_SURFACE_ENABLED"] = "true" if sales_surface_enabled else "false"
    out = subprocess.run(
        [sys.executable, "-c", _DUMP_ROUTES],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return json.loads(out.stdout)


def _matching(paths: list[str], prefix: str) -> list[str]:
    return [p for p in paths if p == prefix or p.startswith(prefix.rstrip("/") + "/") or p.startswith(prefix)]


def test_flag_off_unmounts_every_legacy_router():
    paths = _route_paths(sales_surface_enabled=False)
    mounted_legacy = {
        prefix: _matching(paths, prefix)
        for prefix in LEGACY_PREFIXES
        if _matching(paths, prefix)
    }
    assert mounted_legacy == {}, (
        "legacy sales routes are mounted with SALES_SURFACE_ENABLED=false: "
        f"{mounted_legacy}"
    )
    for prefix in SHARED_PREFIXES:
        assert _matching(paths, prefix), f"shared route {prefix} missing with flag off"


def test_flag_on_mounts_full_sales_surface():
    paths = _route_paths(sales_surface_enabled=True)
    for prefix in LEGACY_PREFIXES:
        assert _matching(paths, prefix), f"legacy route {prefix} missing with flag on"
    for prefix in SHARED_PREFIXES:
        assert _matching(paths, prefix), f"shared route {prefix} missing with flag on"
