"""Unit tests for the embeddings liveness probe (NUM-1704).

The probe is the thing that is supposed to turn a silent embeddings outage into
a failed CI run, so the probe's own discrimination is what has to be tested:
every failure class must exit 2, and a healthy endpoint must exit 0. A probe
that cannot tell those apart is worse than no probe, because a green run then
reads as "RAG works" when nothing checked it.

Each test here maps to one assertion in ``scripts/probe_embeddings.py``. The
two that matter most are ``wrong_dimension`` and the degenerate-output pair:
they are the cases a TCP connect or a ``/health`` 200 cannot distinguish from
health, and they are why this ticket exists rather than a port check.

No embeddings server is needed — ``embed_texts`` is patched. The real endpoint
is exercised separately by ``num1704-embeddings-monitor.yml``.
"""

from __future__ import annotations

import builtins
import importlib.util
import math
import sys
from pathlib import Path

import pytest

from app.services import embeddings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROBE_PATH = BACKEND_ROOT / "scripts" / "probe_embeddings.py"


def _load_probe():
    """Load scripts/probe_embeddings.py as a throwaway module.

    ``scripts/`` is not a package, and the module is executed as a CLI in the
    api container. sys.modules registration before ``exec_module`` is required
    for file-loaded modules on newer Pythons (same note as
    tests/test_default_product_mode.py).
    """
    spec = importlib.util.spec_from_file_location(
        "probe_embeddings_under_test", PROBE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


probe = _load_probe()

DIM = 8


@pytest.fixture
def configured(monkeypatch):
    """A configured endpoint with a small dimension, so vectors stay readable."""
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8081/v1"
    )
    monkeypatch.setattr(embeddings.settings, "embeddings_dim", DIM)
    monkeypatch.setattr(embeddings.settings, "embeddings_model", "BAAI/bge-m3")
    return embeddings.settings


def _returns(vectors):
    """Patch the real client to answer with ``vectors``."""
    return lambda texts: vectors


def _healthy_pair():
    """Two distinct, finite, non-zero vectors of the expected width."""
    a = [0.1] * DIM
    b = [0.1] * (DIM - 1) + [0.9]
    return [a, b]


def _run(monkeypatch, vectors=None, raises=None):
    if raises is not None:
        def _boom(texts):
            raise raises
        monkeypatch.setattr(embeddings, "embed_texts", _boom)
    else:
        monkeypatch.setattr(embeddings, "embed_texts", _returns(vectors))
    return probe.main()


# ---------------------------------------------------------------------------
# the healthy path
# ---------------------------------------------------------------------------

def test_healthy_endpoint_exits_zero(configured, monkeypatch, capsys):
    assert _run(monkeypatch, _healthy_pair()) == probe.OK
    assert "RESULT: ok" in capsys.readouterr().out


def test_healthy_run_logs_the_endpoint_it_checked(configured, monkeypatch, capsys):
    """Every run names its target.

    After NUM-1700 moves bge-m3 off model-box, this line is how anyone
    confirms the check is covering the new box and not the torn-down one.
    """
    _run(monkeypatch, _healthy_pair())
    out = capsys.readouterr().out
    assert "endpoint: http://embeddings:8081/v1" in out
    assert f"expected dim: {DIM}" in out


def test_probe_sends_two_distinct_inputs(configured, monkeypatch):
    """The degenerate-output check needs two different inputs to compare."""
    seen = []
    monkeypatch.setattr(
        embeddings,
        "embed_texts",
        lambda texts: seen.append(list(texts)) or _healthy_pair(),
    )
    probe.main()
    assert len(seen[0]) == 2
    assert seen[0][0] != seen[0][1]


def test_probe_inputs_stay_under_the_truncation_cap(configured):
    """A probe must not depend on NUM-1708 truncation behaviour."""
    cap = embeddings.settings.embeddings_max_input_chars
    assert cap > 0
    assert all(len(t) < cap for t in probe.PROBE_INPUTS)


# ---------------------------------------------------------------------------
# failure classes — each must exit 2
# ---------------------------------------------------------------------------

def test_unset_base_url_alerts(configured, monkeypatch, capsys):
    """Unconfigured is DOWN, not idle.

    The backend raises EmbeddingsNotConfigured on every RAG call in this state,
    so a blank var must not read as a benign default.
    """
    monkeypatch.setattr(embeddings.settings, "embeddings_base_url", "")
    assert _run(monkeypatch, _healthy_pair()) == probe.ALERT
    assert "reason=not_configured" in capsys.readouterr().out


def test_whitespace_only_base_url_alerts(configured, monkeypatch, capsys):
    monkeypatch.setattr(embeddings.settings, "embeddings_base_url", "   ")
    assert _run(monkeypatch, _healthy_pair()) == probe.ALERT
    assert "reason=not_configured" in capsys.readouterr().out


def test_unreachable_endpoint_alerts(configured, monkeypatch, capsys):
    """The literal NUM-1702 outage: nothing listening on the port."""
    import httpx

    err = httpx.ConnectError("[Errno 111] Connection refused")
    assert _run(monkeypatch, raises=err) == probe.ALERT
    out = capsys.readouterr().out
    assert "reason=endpoint_unreachable_or_erroring" in out
    assert "Connection refused" in out


def test_http_error_from_the_endpoint_alerts(configured, monkeypatch, capsys):
    """A 400/500 is reached-but-broken, and must alert as loudly as a dead port."""
    err = RuntimeError("embeddings 400 from http://embeddings:8081/v1/embeddings")
    assert _run(monkeypatch, raises=err) == probe.ALERT
    assert "reason=endpoint_unreachable_or_erroring" in capsys.readouterr().out


def test_wrong_vector_count_alerts(configured, monkeypatch, capsys):
    assert _run(monkeypatch, [[0.1] * DIM]) == probe.ALERT
    assert "reason=wrong_vector_count" in capsys.readouterr().out


def test_wrong_dimension_alerts(configured, monkeypatch, capsys):
    """The assertion a reachability check cannot make.

    This endpoint is TCP-open and answering HTTP 200 with well-formed JSON. It
    is simply not serving the model transcripts.embedding was indexed with, so
    a port check calls it healthy and the RAG path is broken.
    """
    wrong = [[0.1] * (DIM + 1), [0.2] * (DIM + 1)]
    assert _run(monkeypatch, wrong) == probe.ALERT
    out = capsys.readouterr().out
    assert "reason=wrong_dimension" in out
    assert f"expected EMBEDDINGS_DIM={DIM}" in out


def test_dimension_is_read_from_config_not_hardcoded(configured, monkeypatch):
    """1024 must not be baked in: the gate is EMBEDDINGS_DIM, per done-when #1."""
    monkeypatch.setattr(embeddings.settings, "embeddings_dim", DIM + 1)
    wide = [[0.1] * (DIM + 1), [0.2] * (DIM + 1)]
    assert _run(monkeypatch, wide) == probe.OK


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_component_alerts(configured, monkeypatch, capsys, bad):
    """NaN/inf corrupt cosine ranking without raising anywhere downstream."""
    a, b = _healthy_pair()
    a[0] = bad
    assert _run(monkeypatch, [a, b]) == probe.ALERT
    assert "reason=non_finite_component" in capsys.readouterr().out


def test_non_numeric_component_alerts(configured, monkeypatch, capsys):
    a, b = _healthy_pair()
    a[0] = "0.1"
    assert _run(monkeypatch, [a, b]) == probe.ALERT
    assert "reason=non_numeric_component" in capsys.readouterr().out


def test_zero_vector_alerts(configured, monkeypatch, capsys):
    """Correctly shaped, completely unusable."""
    zeros = [0.0] * DIM
    assert _run(monkeypatch, [zeros, _healthy_pair()[1]]) == probe.ALERT
    assert "reason=zero_vector" in capsys.readouterr().out


def test_constant_output_for_different_inputs_alerts(configured, monkeypatch, capsys):
    """A stub or a warming model: right shape, no signal, no error.

    Non-zero norm and correct width, so every other check passes. By cosine
    distance this ranks every document identically.
    """
    same = [0.5] * DIM
    assert _run(monkeypatch, [list(same), list(same)]) == probe.ALERT
    assert "reason=degenerate_constant_output" in capsys.readouterr().out


def test_import_failure_alerts_instead_of_crashing(configured, monkeypatch, capsys):
    """A broken image must produce the same exit 2 as an outage, not a stack.

    The probe imports its dependencies inside ``main()`` precisely so that an
    unimportable app package is reported through the same alert channel as a
    dead endpoint. A bare traceback and an arbitrary exit code would still fail
    the run, but with nothing in the summary saying which half broke.
    """
    real_import = builtins.__import__

    def _fail(name, *args, **kwargs):
        if name.startswith("app."):
            raise ImportError(f"no module named {name!r} (simulated broken image)")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _fail)
    assert probe.main() == probe.ALERT
    out = capsys.readouterr().out
    assert "reason=probe_import_failed" in out
    assert "simulated broken image" in out


# ---------------------------------------------------------------------------
# the contract the workflow depends on
# ---------------------------------------------------------------------------

def test_alert_exit_code_matches_the_drift_alert_convention():
    """2 = ALERT, as deploy/vexa-bot/monitor/drift_alert.py already uses.

    The workflow turns a non-zero exit into a failed run, which is the
    notification. Changing these numbers silently disarms the alert.
    """
    assert probe.OK == 0
    assert probe.ALERT == 2


def test_every_alert_reason_is_greppable_on_one_line(configured, monkeypatch, capsys):
    """`RESULT: alert reason=<slug>` is what the workflow lifts into its summary."""
    _run(monkeypatch, [[0.1] * DIM])
    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[-1].startswith("RESULT: alert reason=")
    assert " " not in lines[-1].split("reason=")[1]


def test_healthy_pair_fixture_is_actually_healthy():
    """Guards the tests themselves: the "good" vectors must pass every check."""
    a, b = _healthy_pair()
    assert len(a) == len(b) == DIM
    assert a != b
    assert all(math.isfinite(v) for v in a + b)
    assert math.sqrt(sum(v * v for v in a)) > 0
    assert math.sqrt(sum(v * v for v in b)) > 0
