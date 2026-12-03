"""NUM-1699: external model-vendor credential guard + outage probe.

The cutover off the self-hosted model box onto Mistral La Plateforme is an
env-var change, which means the two things that can silently break it are also
env-shaped: a carried-over placeholder key, and a vendor outage nobody notices.
These tests pin both, plus the rule that keeps a vendor outage from failing the
deploy smoke check.
"""

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import model_vendors
from app.core.model_vendors import (
    ModelVendorMisconfigured,
    VendorStatus,
    is_external_vendor,
    require_vendor_credentials,
)
from app.main import app


# ---------------------------------------------------------------------------
# is_external_vendor — decides whether the credential guard applies at all
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "base_url",
    [
        "http://192.0.2.10:8080/v1",  # the model box we are migrating off
        "http://192.0.2.10:8081/v1",  # bge-m3 on the same box
        "http://localhost:8080/v1",
        "http://127.0.0.1:8080/v1",
        "http://embeddings:8080/v1",  # docker compose service name
        "http://172.17.0.4:8000/v1",  # docker bridge
        "http://192.168.1.10/v1",
    ],
)
def test_internal_endpoints_are_not_external(base_url):
    assert is_external_vendor(base_url) is False


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.mistral.ai/v1",
        "https://api.openai.com/v1",
        "https://api.anthropic.com/v1",
    ],
)
def test_public_vendors_are_external(base_url):
    assert is_external_vendor(base_url) is True


def test_unparseable_base_url_is_treated_as_external():
    """Err toward demanding a real key when we cannot tell where we're calling."""
    assert is_external_vendor("not-a-url") is True


# ---------------------------------------------------------------------------
# require_vendor_credentials — the placeholder-key footgun this cutover creates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("placeholder", ["", "sk-local", "  SK-Local  ", "changeme"])
def test_placeholder_key_against_external_vendor_raises(placeholder):
    """`sk-local` was correct for llama.cpp and 401s at a real vendor.

    Without this guard the failure is invisible: the deploy goes green (it
    never calls the vendor) and every summary fails afterwards.
    """
    with pytest.raises(ModelVendorMisconfigured) as exc:
        require_vendor_credentials(
            vendor="Mistral La Plateforme",
            env_var="MEETING_LLM_API_KEY",
            base_url="https://api.mistral.ai/v1",
            api_key=placeholder,
        )
    # The message has to name the env var to fix — that is its whole job.
    assert "MEETING_LLM_API_KEY" in str(exc.value)


def test_placeholder_key_against_internal_endpoint_is_allowed():
    """Rollback to the self-hosted box must not trip the guard (two-way door)."""
    require_vendor_credentials(
        vendor="self-hosted Ministral",
        env_var="MEETING_LLM_API_KEY",
        base_url="http://192.0.2.10:8080/v1",
        api_key="sk-local",
    )


def test_real_key_against_external_vendor_is_allowed():
    require_vendor_credentials(
        vendor="Mistral La Plateforme",
        env_var="MEETING_LLM_API_KEY",
        base_url="https://api.mistral.ai/v1",
        api_key="D9TESTKEYnotreal0000000000000000",
    )


# ---------------------------------------------------------------------------
# /healthz/model-vendors — the payload num1743-vendor-health-monitor.yml reads
# (NUM-1743). tests/test_probe_model_vendors.py owns the other half: what that
# monitor concludes from each of these shapes.
# ---------------------------------------------------------------------------


def _client():
    return TestClient(app, raise_server_exceptions=False)


def test_healthz_stays_200_when_vendor_is_down(monkeypatch):
    """A Mistral outage must NOT fail `/healthz`.

    `/healthz` gates the deploy smoke check in build-staging-images.yml and the
    container restart policy. Coupling it to a third party would let a vendor
    blip fail our deploys and restart-loop the api.
    """

    def must_not_be_called():
        raise AssertionError("/healthz must not probe external vendors")

    monkeypatch.setattr("app.main.probe_vendors", must_not_be_called)
    assert _client().get("/healthz").status_code == 200
    assert _client().get("/health").status_code == 200


def test_model_vendors_health_503_when_configured_vendor_unreachable(monkeypatch):
    monkeypatch.setattr(
        "app.main.probe_vendors",
        lambda: [
            VendorStatus(
                name="meeting-summary-llm",
                configured=True,
                external=True,
                ok=False,
                detail="unreachable (ConnectTimeout)",
            ),
            VendorStatus(
                name="embeddings",
                configured=True,
                external=True,
                ok=True,
                detail="ok",
            ),
        ],
    )
    resp = _client().get("/healthz/model-vendors")
    assert resp.status_code == 503
    assert resp.json()["status"] == "degraded"


def test_model_vendors_health_200_when_all_ok(monkeypatch):
    monkeypatch.setattr(
        "app.main.probe_vendors",
        lambda: [
            VendorStatus(
                name="meeting-summary-llm",
                configured=True,
                external=True,
                ok=True,
                detail="ok",
            ),
            VendorStatus(
                name="embeddings", configured=True, external=True, ok=True, detail="ok"
            ),
        ],
    )
    resp = _client().get("/healthz/model-vendors")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_unconfigured_vendor_does_not_make_health_degraded(monkeypatch):
    """Embeddings have always been inert-by-default; that must stay deployable.

    An empty EMBEDDINGS_BASE_URL raises at the call site (NUM-1049), which is
    the intended "not wired yet" state — not an outage to page someone about.
    """
    monkeypatch.setattr(
        "app.main.probe_vendors",
        lambda: [
            VendorStatus(
                name="meeting-summary-llm",
                configured=True,
                external=True,
                ok=True,
                detail="ok",
            ),
            VendorStatus(
                name="embeddings",
                configured=False,
                external=False,
                ok=False,
                detail="EMBEDDINGS_BASE_URL is unset",
            ),
        ],
    )
    resp = _client().get("/healthz/model-vendors")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# _probe_one — classification of what the vendor actually said
# ---------------------------------------------------------------------------


def test_probe_reports_rejected_credentials_distinctly(monkeypatch):
    """401 is a config bug on our side, not a vendor outage — say so."""
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **k: httpx.Response(401, request=httpx.Request("GET", "https://x/")),
    )
    status = model_vendors._probe_one(
        name="meeting-summary-llm",
        base_url="https://api.mistral.ai/v1",
        api_key="D9TESTKEYnotreal0000000000000000",
        env_var="MEETING_LLM_API_KEY",
    )
    assert status.ok is False
    assert "credentials rejected" in status.detail
    assert "MEETING_LLM_API_KEY" in status.detail


def test_probe_does_not_leak_the_url_or_key_on_transport_error(monkeypatch):
    """httpx embeds the full request URL in its exception strings.

    The probe reports the exception *class* only, so a key that ever lands in a
    query string cannot ride into the logs or the health payload.
    """
    secret = "D9SUPERSECRETKEY0000000000000000"

    def boom(*a, **k):
        raise httpx.ConnectTimeout(f"timed out for https://api.mistral.ai/v1?key={secret}")

    monkeypatch.setattr(httpx, "get", boom)
    status = model_vendors._probe_one(
        name="meeting-summary-llm",
        base_url="https://api.mistral.ai/v1",
        api_key=secret,
        env_var="MEETING_LLM_API_KEY",
    )
    assert status.ok is False
    assert status.detail == "unreachable (ConnectTimeout)"
    assert secret not in status.detail


def test_probe_sends_no_auth_header_for_placeholder_key(monkeypatch):
    """Keyless internal endpoints (TEI/llama.cpp) must stay probeable."""
    seen = {}

    def capture(url, headers=None, timeout=None):
        seen["headers"] = headers or {}
        return httpx.Response(200, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", capture)
    status = model_vendors._probe_one(
        name="embeddings",
        base_url="http://192.0.2.10:8081/v1",
        api_key="sk-local",
        env_var="EMBEDDINGS_API_KEY",
    )
    assert status.ok is True
    assert "Authorization" not in seen["headers"]


def test_probe_reports_unconfigured_when_base_url_empty():
    status = model_vendors._probe_one(
        name="embeddings", base_url="", api_key="", env_var="EMBEDDINGS_API_KEY"
    )
    assert status.configured is False
    assert status.ok is False


# ---------------------------------------------------------------------------
# The 404 -> /health fallback. This is a regression suite, not a hypothetical:
# the first live run of this probe against bge-m3 reported the endpoint as
# degraded on `HTTP 404` while TEI was serving embeddings perfectly well,
# because TEI has no /v1/models route at all.
# ---------------------------------------------------------------------------


def test_health_url_drops_the_v1_prefix():
    """TEI serves /health at the server root, not under /v1."""
    assert model_vendors._health_url("http://192.0.2.10:8081/v1") == (
        "http://192.0.2.10:8081/health"
    )
    assert model_vendors._health_url("https://api.mistral.ai/v1/") == (
        "https://api.mistral.ai/health"
    )


def test_probe_falls_back_to_health_when_models_is_404(monkeypatch):
    """A missing /models route is not an outage if /health answers."""
    seen = []

    def fake_get(url, headers=None, timeout=None):
        seen.append(url)
        code = 404 if url.endswith("/models") else 200
        return httpx.Response(code, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    status = model_vendors._probe_one(
        name="embeddings",
        base_url="http://192.0.2.10:8081/v1",
        api_key="",
        env_var="EMBEDDINGS_API_KEY",
    )
    assert status.ok is True
    assert status.configured is True
    assert "/health" in status.detail
    assert seen == [
        "http://192.0.2.10:8081/v1/models",
        "http://192.0.2.10:8081/health",
    ]


def test_probe_stays_degraded_when_both_routes_fail(monkeypatch):
    """404 on /models AND a sick /health is a genuine outage — still page."""
    monkeypatch.setattr(
        httpx,
        "get",
        lambda url, **k: httpx.Response(
            404 if url.endswith("/models") else 503,
            request=httpx.Request("GET", url),
        ),
    )
    status = model_vendors._probe_one(
        name="embeddings",
        base_url="http://192.0.2.10:8081/v1",
        api_key="",
        env_var="EMBEDDINGS_API_KEY",
    )
    assert status.ok is False
    assert "503" in status.detail


def test_probe_reports_health_transport_failure_without_leaking(monkeypatch):
    def fake_get(url, headers=None, timeout=None):
        if url.endswith("/models"):
            return httpx.Response(404, request=httpx.Request("GET", url))
        raise httpx.ConnectError("refused for http://192.0.2.10:8081/health")

    monkeypatch.setattr(httpx, "get", fake_get)
    status = model_vendors._probe_one(
        name="embeddings",
        base_url="http://192.0.2.10:8081/v1",
        api_key="",
        env_var="EMBEDDINGS_API_KEY",
    )
    assert status.ok is False
    assert status.detail == "no /models route; /health unreachable (ConnectError)"
    assert "192.0.2.10" not in status.detail


def test_probe_does_not_fall_back_on_5xx(monkeypatch):
    """Only a 404 means "route absent". A 500 means the server is sick."""
    seen = []

    def fake_get(url, headers=None, timeout=None):
        seen.append(url)
        return httpx.Response(500, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    status = model_vendors._probe_one(
        name="meeting-summary-llm",
        base_url="https://api.mistral.ai/v1",
        api_key="D9TESTKEYnotreal0000000000000000",
        env_var="MEETING_LLM_API_KEY",
    )
    assert status.ok is False
    assert status.detail == "HTTP 500"
    assert seen == ["https://api.mistral.ai/v1/models"]
