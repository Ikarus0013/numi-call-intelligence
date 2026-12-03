"""Credential guards + outage probes for the external model vendors (NUM-1699).

NUM-1698/1699 moves meeting summaries off self-hosted Ministral 8B onto an
EU-managed pay-per-token endpoint (Mistral La Plateforme) so the EUR 70/mo
``model-box`` box can be destroyed. The call site already spoke
OpenAI-compatible HTTP (``app/services/meeting_summary.py``), so the cutover
itself is an env-var change.

**Embeddings are deliberately NOT part of that move.** The CTO ruling on
NUM-1698 (2026-10-07) keeps ``BAAI/bge-m3`` self-hosted: a vendor's vectors are
not comparable with ours even at an identical 1024 width, so the swap would
force a full reindex of live customer vectors - and it degrades German
manager-RAG silently, with a green health check. This module is still written
against *both* endpoints on purpose, because it is the latch that makes a later
ops-driven embeddings move an env edit: every guard here is keyed off whether
the configured base URL is external, so it is inert for the private-net TEI
endpoint today and arms itself the moment that URL changes.

What is NOT just an env-var change is the failure surface. Swapping a
private-net box we control for a metered third party introduces two modes the
private network never had, and both of them fail *quietly*:

1. **Placeholder credentials.** The self-hosted endpoints accepted a literal
   ``sk-local`` (llama.cpp ignores the key) or no key at all (TEI, private net).
   Carrying those defaults over to a real vendor yields a 401 on every call - a
   total feature outage that reads like a model bug and can survive a green
   deploy, because the deploy never calls the vendor.
   ``require_vendor_credentials`` converts that into a loud config error.

2. **Vendor outage.** A box we own becomes a vendor we do not.
   ``probe_vendors`` backs the ``/healthz/model-vendors`` endpoint, which is
   polled by ``.github/workflows/num1743-vendor-health-monitor.yml`` so an
   outage pages us rather than showing up weeks later as inexplicably empty
   insights. It probes the embeddings endpoint too: bge-m3 staying in-house
   does not make it immune to being down (NUM-1702), and liveness is worth
   watching wherever it runs.

   Until NUM-1743 that sentence read "the endpoint Uptime-Kuma watches", and
   no such watcher existed - every reference to the path in the repo was
   inside a ``workflow_dispatch``-only workflow. A health signal with no
   consumer is the same defect as the compose ``healthcheck`` that said
   ``unhealthy`` for 30 days while nothing read it (NUM-1702/NUM-1704), so
   naming the consumer here is load-bearing: if that file is ever deleted,
   this paragraph is how the next reader finds out the endpoint went
   unwatched again. The monitor asserts ``meeting-summary-llm`` specifically,
   not just the overall status, because of the ``configured: false`` case
   ``probe_vendors`` reports below.

Neither guard ever fails over to a different provider. A missing key or a
vendor outage is a real error state that propagates to the caller - the
no-silent-fallback contract from NUM-1049 / NUM-1062 is unchanged by this
cutover, it just now protects against a vendor instead of a dead box.
"""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

# Keys that mean "this endpoint does not check credentials". Fine against
# llama.cpp / TEI on the private net, fatal against a metered vendor.
PLACEHOLDER_API_KEYS: frozenset[str] = frozenset(
    {"", "sk-local", "sk-no-key-required", "sk-placeholder", "changeme", "none"}
)

# How long a health probe may take before we call the vendor degraded. Short on
# purpose: this backs a monitor, not a user request.
PROBE_TIMEOUT_SECONDS = 8.0


class ModelVendorMisconfigured(RuntimeError):
    """An external model vendor is configured without usable credentials."""


def is_external_vendor(base_url: str) -> bool:
    """True when ``base_url`` points outside our own infrastructure.

    Internal means: loopback, an RFC-1918 / link-local / otherwise non-global
    IP (the ``192.0.2.10`` model box, a Docker bridge address), or a bare
    hostname with no dot (a Docker Compose service name like ``embeddings``).
    Everything else - notably ``api.mistral.ai`` - is a third party, so the
    credential guard applies and an outage is somebody else's incident.

    A URL we cannot parse is treated as external: the guard then errs toward
    demanding a real key, which is the safe direction.
    """
    host = urlsplit(base_url).hostname
    if not host:
        return True
    host = host.lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        # Not an IP literal. A dotless name can only resolve inside a Docker
        # network or a search domain; a dotted name is a public FQDN.
        return "." in host


def require_vendor_credentials(
    *,
    vendor: str,
    env_var: str,
    base_url: str,
    api_key: str,
) -> None:
    """Raise if an external vendor is configured with a placeholder key.

    No-op for internal endpoints, which legitimately run keyless. Called from
    the client constructors so the error lands on the first real use with the
    exact env var to fix, rather than as an opaque upstream 401.
    """
    if not is_external_vendor(base_url):
        return
    if api_key.strip().lower() in PLACEHOLDER_API_KEYS:
        raise ModelVendorMisconfigured(
            f"{env_var} is unset or still a local placeholder, but "
            f"{vendor} ({base_url}) is an external vendor that requires a real "
            f"API key. Set {env_var} in the deploy .env (never in the compose "
            "file or a commit) and restart the api. Refusing to call the "
            "vendor unauthenticated - every request would 401 (NUM-1699)."
        )


@dataclass(frozen=True)
class VendorStatus:
    """One vendor's health as reported by ``/healthz/model-vendors``."""

    name: str
    configured: bool
    external: bool
    ok: bool
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "configured": self.configured,
            "external": self.external,
            "ok": self.ok,
            "detail": self.detail,
        }


def _health_url(base_url: str) -> str:
    """Root-level ``/health`` for an OpenAI-compatible base URL.

    HF Text Embeddings Inference puts ``/health`` at the server root, NOT under
    the ``/v1`` prefix its OpenAI-compatible routes live on, so this drops the
    whole path rather than appending.
    """
    parts = urlsplit(base_url)
    return f"{parts.scheme}://{parts.netloc}/health"


def _probe_one(
    *, name: str, base_url: str, api_key: str, env_var: str
) -> VendorStatus:
    """Probe a single OpenAI-compatible endpoint, ``GET /models`` first.

    ``/models`` is the cheapest liveness signal on this wire format: it is a
    metadata read, so a probe every 60s costs no tokens. We only care whether
    the endpoint answers and accepts our credentials, so any 2xx is healthy and
    401/403 is explicitly called out - that is the placeholder-key failure this
    module exists to make visible, and it is not a vendor outage.

    **A 404 is not an outage, and assuming it was shipped a false alarm.**
    "OpenAI-compatible" is a claim about the inference route, not the metadata
    ones: HF Text Embeddings Inference serves its vector route but has no
    ``/v1/models`` at all, so the first live run of this probe against bge-m3
    reported `HTTP 404` and the whole endpoint as degraded while the service was
    perfectly healthy. Pointed at Uptime-Kuma that is worse than no monitor - it
    pages continuously and trains everyone to ignore it. So on a 404 we fall
    back to the root-level ``/health`` TEI does serve. The fallback is
    deliberately narrow: only on 404 (route absent), never on 5xx (server sick),
    and a reply to either route is all "is it answering" needs to mean.

    This module names no vector route literally, on purpose: NUM-1708's
    ``test_no_caller_posts_to_embeddings_outside_this_client`` is a source scan
    for that path next to an httpx call, and it is right to be blunt about it.
    This probe only ever GETs metadata, but the guard cannot know that, and
    loosening it so a docstring can quote a URL would be a bad trade.
    """
    if not base_url:
        return VendorStatus(
            name=name,
            configured=False,
            external=False,
            ok=False,
            detail=f"{env_var.replace('_API_KEY', '_BASE_URL')} is unset",
        )

    external = is_external_vendor(base_url)
    headers = {}
    if api_key and api_key.strip().lower() not in PLACEHOLDER_API_KEYS:
        headers["Authorization"] = f"Bearer {api_key}"

    url = f"{base_url.rstrip('/')}/models"
    try:
        resp = httpx.get(url, headers=headers, timeout=PROBE_TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        # Vendor unreachable: DNS, TLS, connect, or read timeout. Report the
        # exception class, never str(exc) - httpx embeds the full URL, and on a
        # misconfigured endpoint that can carry query credentials into a log.
        return VendorStatus(
            name=name,
            configured=True,
            external=external,
            ok=False,
            detail=f"unreachable ({type(exc).__name__})",
        )

    if resp.is_success:
        return VendorStatus(
            name=name, configured=True, external=external, ok=True, detail="ok"
        )
    if resp.status_code in (401, 403):
        return VendorStatus(
            name=name,
            configured=True,
            external=external,
            ok=False,
            detail=f"credentials rejected (HTTP {resp.status_code}) - check {env_var}",
        )
    if resp.status_code == 404:
        # No /models route. Try the TEI-style root /health before calling it
        # degraded; see the docstring. A key is not sent here - /health is
        # unauthenticated on TEI, and a 401 from it would be meaningless.
        try:
            health = httpx.get(_health_url(base_url), timeout=PROBE_TIMEOUT_SECONDS)
        except httpx.HTTPError as exc:
            return VendorStatus(
                name=name,
                configured=True,
                external=external,
                ok=False,
                detail=f"no /models route; /health unreachable ({type(exc).__name__})",
            )
        if health.is_success:
            return VendorStatus(
                name=name,
                configured=True,
                external=external,
                ok=True,
                detail="ok (/health; endpoint serves no /models route)",
            )
        return VendorStatus(
            name=name,
            configured=True,
            external=external,
            ok=False,
            detail=f"no /models route; /health returned HTTP {health.status_code}",
        )
    return VendorStatus(
        name=name,
        configured=True,
        external=external,
        ok=False,
        detail=f"HTTP {resp.status_code}",
    )


def probe_vendors() -> list[VendorStatus]:
    """Probe every configured model vendor. Unconfigured endpoints are skipped.

    An unset base URL is reported as ``configured: false`` and does NOT make
    the health endpoint fail: embeddings were inert-by-default before the
    bge-m3 standup and must stay deployable that way. A *configured* endpoint
    that cannot be reached is a real failure.
    """
    return [
        _probe_one(
            name="meeting-summary-llm",
            base_url=settings.meeting_llm_base_url,
            api_key=settings.meeting_llm_api_key,
            env_var="MEETING_LLM_API_KEY",
        ),
        _probe_one(
            name="embeddings",
            base_url=settings.embeddings_base_url,
            api_key=settings.embeddings_api_key,
            env_var="EMBEDDINGS_API_KEY",
        ),
    ]
