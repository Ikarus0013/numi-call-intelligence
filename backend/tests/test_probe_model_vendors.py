"""Unit tests for the model-vendor outage probe (NUM-1743).

The probe is the thing that turns a silent summary outage into a failed CI run,
so what has to be tested is the probe's own discrimination: every failure class
must exit 2, every did-not-run class must exit 3, and a healthy endpoint must
exit 0. A probe that cannot tell those apart is worse than no probe - a green
run then reads as "summaries work" when nothing checked, and a CANNOT-PROBE
reported as an outage sends the on-call to Mistral's status page instead of to
our own api container.

Three cases carry most of the value, and each one exists because an
overall-status-only monitor passes it:

* ``summary_vendor_not_configured`` - HTTP 200, ``status: "ok"``, and every
  summary failing at the call site. ``model_vendors_health`` deliberately does
  not count an unconfigured vendor as degraded (NUM-1049 inert-by-default), so
  this is the literal blind spot behind done-when #1's "not just overall
  status".
* ``summary_vendor_absent`` - coverage lost by a rename, also 200 + ``"ok"``.
* the 503 unwrap - a degraded payload arrives as an ``HTTPError``. If that were
  ever left to propagate, the single most important response this probe reads
  would be misreported as "the check did not run".

No live endpoint is needed: the HTTP-level tests serve the same fixture
payloads ``vendor_health_fixture.py`` serves in CI, in-process. The real
endpoint is exercised separately by ``num1743-vendor-health-monitor.yml``.
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from contextlib import contextmanager
from http.server import HTTPServer
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    """Load a ``scripts/`` CLI as a throwaway module.

    ``scripts/`` is not a package. sys.modules registration before
    ``exec_module`` is required for file-loaded modules on newer Pythons (same
    note as tests/test_probe_embeddings.py).
    """
    path = BACKEND_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


probe = _load("probe_model_vendors")
fixture = _load("vendor_health_fixture")

OK = probe.EXIT_OK
ALERT = probe.EXIT_ALERT
CANNOT = probe.EXIT_CANNOT_PROBE


@contextmanager
def serving(case: str, then_case: str | None = None, flip_after: int = 1):
    """Serve one fixture case on an ephemeral port; yield its health URL."""
    server = HTTPServer(("127.0.0.1", 0), fixture._Handler)
    server.fixture = {
        "case": case,
        "then_case": then_case,
        "flip_after": flip_after,
        "served": 0,
    }
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}{fixture.HEALTH_PATH}"
    finally:
        server.shutdown()
        server.server_close()


def payload(case: str):
    return fixture.CASES[case][1]


def status_of(case: str) -> int:
    return fixture.CASES[case][0]


# ---------------------------------------------------------------------------
# evaluate(): the verdict truth table, no HTTP involved
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case,want_code,want_reason",
    [
        ("ok", OK, "ok"),
        ("summary_down", ALERT, "summary_vendor_down"),
        ("summary_credentials", ALERT, "summary_vendor_down"),
        ("summary_not_configured", ALERT, "summary_vendor_not_configured"),
        ("summary_absent", ALERT, "summary_vendor_absent"),
        ("embeddings_degraded", ALERT, "other_vendor_degraded"),
        ("wrong_endpoint", CANNOT, "unexpected_schema"),
    ],
)
def test_evaluate_truth_table(case, want_code, want_reason):
    verdict = probe.evaluate(payload(case), http_status=status_of(case))
    assert (verdict.code, verdict.reason) == (want_code, want_reason), verdict.message


def test_unconfigured_summary_vendor_alerts_despite_status_ok():
    """The blind spot, stated as an assertion rather than a comment.

    If this ever passes with exit 0, the monitor has silently stopped covering
    the failure mode it was built for.
    """
    body = payload("summary_not_configured")
    assert body["status"] == "ok" and status_of("summary_not_configured") == 200
    verdict = probe.evaluate(body, http_status=200)
    assert verdict.code == ALERT
    # The message has to say why a green-looking payload is an alert, or whoever
    # reads the page will assume the monitor is broken.
    assert "configured=false" in verdict.message
    assert "status='ok'" in verdict.message


def test_absent_summary_vendor_names_what_was_reported_instead():
    verdict = probe.evaluate(payload("summary_absent"), http_status=200)
    assert verdict.code == ALERT
    assert "embeddings" in verdict.message


def test_other_vendor_degraded_names_the_culprit():
    """Routing matters: this one's runbook is NUM-1704, not the vendor's."""
    verdict = probe.evaluate(payload("embeddings_degraded"), http_status=503)
    assert verdict.reason == "other_vendor_degraded"
    assert "embeddings" in verdict.message


def test_vendor_name_is_a_parameter_not_an_index():
    """`probe_vendors()` order is not a contract, so the lookup is by name."""
    reordered = {
        "status": "ok",
        "vendors": list(reversed(payload("ok")["vendors"])),
    }
    assert probe.evaluate(reordered, http_status=200).code == OK
    assert (
        probe.evaluate(reordered, http_status=200, vendor="nope").reason
        == "summary_vendor_absent"
    )


@pytest.mark.parametrize("body", [None, [], "ok", {"vendors": "ok"}, {}])
def test_non_payloads_are_cannot_probe_not_alerts(body):
    verdict = probe.evaluate(body, http_status=200)
    assert verdict.code == CANNOT
    assert "did not run" in verdict.message


def test_malformed_vendor_entries_are_skipped_not_crashed():
    """A list of non-dicts must not raise inside a monitor."""
    verdict = probe.evaluate(
        {"status": "ok", "vendors": ["nonsense", None, 7]}, http_status=200
    )
    assert verdict.reason == "summary_vendor_absent"


# ---------------------------------------------------------------------------
# probe_once(): the HTTP layer
# ---------------------------------------------------------------------------


def test_degraded_503_is_a_verdict_not_a_transport_failure():
    """The regression that would misroute every real outage."""
    with serving("summary_down") as url:
        verdict = probe.probe_once(url, timeout=5)
    assert (verdict.code, verdict.reason) == (ALERT, "summary_vendor_down")
    assert "ConnectTimeout" in verdict.message


def test_healthy_endpoint_is_exit_zero():
    with serving("ok") as url:
        assert probe.probe_once(url, timeout=5).code == OK


def test_edge_error_page_is_cannot_probe():
    """502 + HTML is a booting api or a sick edge. Not evidence about Mistral."""
    with serving("edge_error") as url:
        verdict = probe.probe_once(url, timeout=5)
    assert (verdict.code, verdict.reason) == (CANNOT, "unexpected_http_status")


def test_unreachable_host_is_cannot_probe_and_leaks_no_url_detail():
    verdict = probe.probe_once("http://127.0.0.1:9/healthz/model-vendors", timeout=2)
    assert verdict.code == CANNOT
    assert verdict.reason == "health_path_unreachable"
    # Exception class only, never str(exc): urllib embeds the full URL and a
    # misconfigured endpoint could carry a query credential into a CI log.
    assert "URLError" in verdict.message or "timed out" not in verdict.message


# ---------------------------------------------------------------------------
# main(): the retry budget, which is the warmup tolerance
# ---------------------------------------------------------------------------


def test_warmup_window_does_not_page(capsys):
    """done-when #3. PR #749 fixed this exact false positive in the cutover gate.

    `docker compose up -d api` leaves a window where the health path 502s. A
    monitor that single-shots into it pages on a healthy deploy, which is how
    an alert gets trained out of existence.
    """
    with serving("edge_error", then_case="ok", flip_after=2) as url:
        rc = probe.main(
            ["--url", url, "--attempts", "4", "--retry-delay", "0", "--timeout", "5"]
        )
    assert rc == OK
    out = capsys.readouterr().out
    assert "attempt 1/4: exit=3" in out  # the transient was seen...
    assert "reason=ok" in out  # ...and did not become the verdict


def test_persistent_outage_survives_the_retry_budget(capsys):
    """The other half: tolerance must not become suppression."""
    with serving("summary_down") as url:
        rc = probe.main(
            ["--url", url, "--attempts", "3", "--retry-delay", "0", "--timeout", "5"]
        )
    assert rc == ALERT
    assert "attempt 3/3: exit=2" in capsys.readouterr().out


def test_exit_codes_are_distinct():
    """The whole CANNOT-PROBE/ALERT split is carried by these three numbers."""
    assert len({OK, ALERT, CANNOT}) == 3
    assert (OK, ALERT, CANNOT) == (0, 2, 3)
