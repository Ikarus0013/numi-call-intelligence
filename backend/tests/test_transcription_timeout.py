"""Tests for the duration-scaled transcription timeout + real worker kill
(NUM-1551).

Background: Ron's 46:17 meeting transcribed fine in ~1500 s but was killed at
the flat 900 s timeout, twice. Two defects:

  1. The budget was a flat env value, not scaled to the recording. A 46-min
     file needs ~25 min wall clock on the 2-core prod box (~0.54x realtime),
     so any flat value tuned against a 5-min file re-kills long recordings.
  2. `_terminate_pool` snapshotted `pool._processes` AFTER `shutdown()`, which
     nulls that map — so the kill was a no-op and the in-flight CTranslate2
     loop ran to completion (`whisper_done` logged ~10 min AFTER the timeout).

These tests exercise the pure budget math and the worker-snapshot ordering
without a real Whisper model, box, or DB.

Run:  python -m pytest tests/test_transcription_timeout.py -q
"""

from __future__ import annotations

import math

import app.services.transcription as tr
from app.core.config import settings


def _budget(monkeypatch, duration_s, *, floor=900, ceiling=14400):
    monkeypatch.setattr(settings, "transcription_timeout_seconds", floor)
    monkeypatch.setattr(settings, "transcription_timeout_ceiling_seconds", ceiling)
    return tr._timeout_for_duration(duration_s)


def test_short_file_gets_floor(monkeypatch):
    # 5-min file: 3x = 900 s == floor. Never below the floor.
    timeout, capped = _budget(monkeypatch, 300)
    assert timeout == 900
    assert capped is False


def test_medium_file_scales_above_floor(monkeypatch):
    # The exact incident shape: 46:17 audio. 3x = 8334 s, well under the
    # ceiling, and far above the flat 900 s that killed it twice.
    timeout, capped = _budget(monkeypatch, 2777)
    assert timeout == math.ceil(2777 * 3.0)
    assert timeout > 900
    assert capped is False


def test_long_file_capped_and_flagged(monkeypatch):
    # 3-hour file: 3x = 32400 s exceeds the 14400 s ceiling. Budget is the
    # ceiling and `capped` is True so the caller marks it a capacity failure
    # and the UI hides re-run.
    timeout, capped = _budget(monkeypatch, 3 * 3600)
    assert timeout == 14400
    assert capped is True


def test_at_ceiling_boundary_not_capped(monkeypatch):
    # duration where 3x lands exactly on the ceiling: allowed, not capped.
    timeout, capped = _budget(monkeypatch, 14400 / 3.0)
    assert timeout == 14400
    assert capped is False


def test_unknown_duration_grants_ceiling(monkeypatch):
    # Unreadable/unprobeable file: grant the full ceiling (never re-kill a
    # readable-but-unprobeable long recording against the floor) and do NOT
    # flag it capacity — a genuinely corrupt file fails fast in the worker.
    timeout, capped = _budget(monkeypatch, None)
    assert timeout == 14400
    assert capped is False


def test_ceiling_below_floor_is_clamped(monkeypatch):
    # Misconfiguration guard: a ceiling below the floor must not produce a
    # negative/degenerate budget. Floor wins.
    timeout, capped = _budget(monkeypatch, 300, floor=900, ceiling=100)
    assert timeout == 900


class _FakeProc:
    """Mimics the multiprocessing.Process objects in `pool._processes`.

    `alive_calls` scripts successive `is_alive()` returns so a test can model
    "SIGTERM did not stop it, SIGKILL did"."""

    def __init__(self, pid, alive_calls):
        self.pid = pid
        self._alive = list(alive_calls)
        self.terminated = False
        self.killed = False
        self.joins = 0

    def is_alive(self):
        return self._alive.pop(0) if self._alive else False

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def join(self, timeout=None):
        self.joins += 1


class _FakePool:
    def __init__(self, procs):
        self._processes = {p.pid: p for p in procs}
        self.shutdown_calls = 0

    def shutdown(self, wait=False, cancel_futures=False):
        # The real bug: shutdown() nulls _processes. Reproduce it so the test
        # proves we snapshot BEFORE calling shutdown.
        self.shutdown_calls += 1
        self._processes = None


def test_terminate_pool_kills_workers_despite_shutdown_nulling(monkeypatch, caplog):
    # is_alive: [pre-check True -> terminate], then join, then True again
    # (SIGTERM didn't take) -> kill, then False.
    proc = _FakeProc(pid=4242, alive_calls=[True, True, False])
    pool = _FakePool([proc])

    import logging

    with caplog.at_level(logging.INFO):
        tr._terminate_pool(pool)

    assert pool.shutdown_calls == 1
    assert proc.terminated is True
    assert proc.killed is True  # escalated to SIGKILL after grace
    assert "transcribe:worker_killed" in caplog.text
    assert "pid=4242" in caplog.text


def test_terminate_pool_sigterm_sufficient(monkeypatch, caplog):
    # SIGTERM stops it: pre-check alive, then dead after join -> no SIGKILL.
    proc = _FakeProc(pid=7, alive_calls=[True, False])
    pool = _FakePool([proc])

    import logging

    with caplog.at_level(logging.INFO):
        tr._terminate_pool(pool)

    assert proc.terminated is True
    assert proc.killed is False
    assert "sigkill=False" in caplog.text
