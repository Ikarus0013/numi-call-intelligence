"""tests/test_passwords.py — unit tests for app.core.passwords.

Covers
------
- argon2id roundtrip (hash + verify)
- bcrypt legacy verify + needs_rehash signal
- pepper support (current, rotation via PREVIOUS)
- dummy_verify constant-time bound (within 5% of real verify)

These tests are offline-only — no DB connection needed.
"""

from __future__ import annotations

import os
import time

import bcrypt as _bcrypt
import pytest

from app.core.passwords import (
    dummy_verify,
    hash_password,
    verify_password,
)


# ---------------------------------------------------------------------------
# argon2id roundtrip
# ---------------------------------------------------------------------------


class TestArgon2Roundtrip:
    def test_hash_returns_phc_string(self):
        h = hash_password("correct-horse-battery-staple")
        assert h.startswith("$argon2id$"), f"Expected PHC argon2id string, got: {h[:30]}"

    def test_verify_correct_password(self):
        h = hash_password("hunter2")
        ok, needs_rehash = verify_password("hunter2", h)
        assert ok is True
        assert needs_rehash is False

    def test_verify_wrong_password(self):
        h = hash_password("hunter2")
        ok, _ = verify_password("not-hunter2", h)
        assert ok is False

    def test_two_hashes_differ(self):
        """Random salts ensure the same plaintext never produces the same hash."""
        h1 = hash_password("same-password")
        h2 = hash_password("same-password")
        assert h1 != h2

    def test_empty_plaintext_raises(self):
        with pytest.raises(ValueError, match="empty"):
            hash_password("")

    def test_unicode_password(self):
        pw = "pässwörد密码🔑"
        h = hash_password(pw)
        ok, _ = verify_password(pw, h)
        assert ok is True

    def test_verify_returns_false_false_on_garbage_hash(self):
        ok, needs_rehash = verify_password("anything", "not-a-valid-hash")
        assert ok is False
        assert needs_rehash is False


# ---------------------------------------------------------------------------
# bcrypt legacy support
# ---------------------------------------------------------------------------


class TestBcryptLegacy:
    @staticmethod
    def _bcrypt_hash(plaintext: str) -> str:
        return _bcrypt.hashpw(plaintext.encode(), _bcrypt.gensalt(rounds=4)).decode()

    def test_verify_bcrypt_hash_succeeds(self):
        stored = self._bcrypt_hash("oldpassword")
        ok, needs_rehash = verify_password("oldpassword", stored)
        assert ok is True
        assert needs_rehash is True, "bcrypt verify must always signal needs_rehash=True"

    def test_verify_bcrypt_wrong_password(self):
        stored = self._bcrypt_hash("oldpassword")
        ok, _ = verify_password("wrongpassword", stored)
        assert ok is False

    def test_bcrypt_2a_prefix_recognised(self):
        """$2a$ prefixed hashes (older bcrypt variant) are also accepted."""
        # bcrypt library always emits $2b$ but the prefix check covers $2a$ too
        stored = self._bcrypt_hash("legacy")
        # Simulate a $2a$ hash by replacing the prefix
        stored_2a = stored.replace("$2b$", "$2a$", 1)
        ok, needs_rehash = verify_password("legacy", stored_2a)
        assert ok is True
        assert needs_rehash is True

    def test_bcrypt_always_needs_rehash(self):
        """Even a high-round bcrypt hash should signal needs_rehash."""
        stored = _bcrypt.hashpw(b"strong", _bcrypt.gensalt(rounds=6)).decode()
        _, needs_rehash = verify_password("strong", stored)
        assert needs_rehash is True


# ---------------------------------------------------------------------------
# Pepper support
# ---------------------------------------------------------------------------


class TestPepperSupport:
    def test_pepper_changes_stored_hash(self, monkeypatch):
        """Enabling pepper must produce a different stored hash for the same plaintext."""
        monkeypatch.setenv("PASSWORD_PEPPER", "pepper-abc-123")
        peppered = hash_password("mypassword")
        monkeypatch.delenv("PASSWORD_PEPPER")
        plain = hash_password("mypassword")
        assert peppered != plain

    def test_verify_with_current_pepper(self, monkeypatch):
        monkeypatch.setenv("PASSWORD_PEPPER", "secret-pepper")
        h = hash_password("letmein")
        ok, needs_rehash = verify_password("letmein", h)
        assert ok is True
        assert needs_rehash is False

    def test_verify_fails_without_matching_pepper(self, monkeypatch):
        """A hash created with a pepper must not verify without that pepper."""
        monkeypatch.setenv("PASSWORD_PEPPER", "secret-pepper")
        h = hash_password("letmein")
        monkeypatch.delenv("PASSWORD_PEPPER")
        ok, _ = verify_password("letmein", h)
        assert ok is False

    def test_pepper_rotation_previous_pepper_verifies_with_needs_rehash(self, monkeypatch):
        """Hash with old pepper; after rotation, verify with PREVIOUS set triggers needs_rehash."""
        monkeypatch.setenv("PASSWORD_PEPPER", "old-pepper")
        h = hash_password("secure123")
        # Rotate: new pepper becomes current, old becomes PREVIOUS
        monkeypatch.setenv("PASSWORD_PEPPER", "new-pepper")
        monkeypatch.setenv("PASSWORD_PEPPER_PREVIOUS", "old-pepper")
        ok, needs_rehash = verify_password("secure123", h)
        assert ok is True
        assert needs_rehash is True, "Matched previous pepper must signal needs_rehash=True"

    def test_pepper_rotation_current_pepper_no_rehash(self, monkeypatch):
        """After rotation, hashes created with the new pepper verify normally."""
        monkeypatch.setenv("PASSWORD_PEPPER", "new-pepper")
        monkeypatch.setenv("PASSWORD_PEPPER_PREVIOUS", "old-pepper")
        h = hash_password("secure123")
        ok, needs_rehash = verify_password("secure123", h)
        assert ok is True
        assert needs_rehash is False

    def test_bcrypt_verifies_without_pepper_even_when_pepper_is_set(self, monkeypatch):
        """Legacy bcrypt hashes (no pepper) must still verify after pepper is introduced."""
        # Bcrypt hash created before pepper was configured
        stored = _bcrypt.hashpw(b"legacy-pass", _bcrypt.gensalt(rounds=4)).decode()
        monkeypatch.setenv("PASSWORD_PEPPER", "new-pepper-introduced-later")
        ok, needs_rehash = verify_password("legacy-pass", stored)
        assert ok is True
        assert needs_rehash is True  # upgrade both to argon2id + pepper


# ---------------------------------------------------------------------------
# Dummy verify — constant-time
# ---------------------------------------------------------------------------


class TestDummyVerify:
    def test_dummy_verify_does_not_raise(self):
        """dummy_verify() must complete silently."""
        dummy_verify()  # must not raise

    @pytest.mark.skipif(
        os.environ.get("CI") == "true",
        reason=(
            "NUM-455: explicit quarantine on CI only. A 5-rep wall-clock mean "
            "with a 5% threshold flakes under any CPU contention (~1 in 6 even "
            "on an idle dev machine) and shared runners are never idle. The "
            "timing-parity invariant itself comes from dummy_verify running a "
            "real argon2id verify with identical parameters; making this "
            "measurement statistically robust enough for CI is NUM-455."
        ),
    )
    def test_dummy_verify_timing_within_5_percent_of_real(self):
        """dummy_verify timing must be within 5% of a real argon2id verify."""
        REPS = 5

        # Pre-compute hashes so timing loop only measures verify, not hash
        hashes = [hash_password(f"timing-probe-{i}") for i in range(REPS)]

        # Warm-up JIT / caches
        verify_password("timing-probe-0", hashes[0])
        dummy_verify()

        # Measure real verify
        real_times: list[float] = []
        for i in range(REPS):
            t0 = time.perf_counter()
            verify_password(f"timing-probe-{i}", hashes[i])
            real_times.append(time.perf_counter() - t0)
        avg_real = sum(real_times) / REPS

        # Measure dummy verify
        dummy_times: list[float] = []
        for _ in range(REPS):
            t0 = time.perf_counter()
            dummy_verify()
            dummy_times.append(time.perf_counter() - t0)
        avg_dummy = sum(dummy_times) / REPS

        ratio = abs(avg_dummy - avg_real) / avg_real
        assert ratio < 0.05, (
            f"dummy_verify ({avg_dummy * 1000:.1f} ms) deviates "
            f"{ratio * 100:.1f}% from real verify ({avg_real * 1000:.1f} ms)."
            " Must be within 5%."
        )
