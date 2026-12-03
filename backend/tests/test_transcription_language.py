"""Tests for constrained language detection (NUM-1159).

Ron spoke Dutch and Whisper's blind global auto-detect mis-read it as Spanish,
then "transcribed" gibberish. `_detect_constrained_language` fixes that by
detecting *only* among the languages the product targets (en/de/nl), so the pick
can never land outside the set, and by weighted-voting across several windows so
a silent/one-speaker opening does not decide the whole recording.

The helper uses the module-level `_model` and window-size globals, so these
tests monkeypatch tiny windows + a fake model — no real Whisper, box, or DB.

Run:  python -m pytest tests/test_transcription_language.py -q
"""

from __future__ import annotations

import app.services.transcription as tr


class _FakeModel:
    """Returns a pre-scripted probability distribution per `detect_language`
    call, in order, mimicking faster-whisper's `(lang, prob, all_probs)`."""

    def __init__(self, dists: list[dict[str, float]]):
        self._dists = list(dists)
        self.window_lengths: list[int] = []

    def detect_language(self, audio=None, **_kw):
        self.window_lengths.append(len(audio))
        dist = self._dists.pop(0)
        top_lang, top_prob = max(dist.items(), key=lambda kv: kv[1])
        return top_lang, top_prob, list(dist.items())


def _install(monkeypatch, dists, *, window=3, sr=1, max_windows=3):
    # Shrink the 30s/16kHz windows to a few elements so `audio` can be a tiny
    # Python list; the helper reads these as module globals at call time.
    monkeypatch.setattr(tr, "_LANG_WINDOW_SAMPLES", window)
    monkeypatch.setattr(tr, "_LANG_SR", sr)
    monkeypatch.setattr(tr, "_LANG_MAX_WINDOWS", max_windows)
    fake = _FakeModel(dists)
    monkeypatch.setattr(tr, "_model", fake)
    return fake


# --- the guarantee: never picks outside en/de/nl ----------------------------

def test_never_picks_unsupported_language(monkeypatch):
    """The Dutch->Spanish bug: even when the model's top pick is Spanish, the
    constrained detector must return the best-fitting *supported* language."""
    es_heavy = {"es": 0.70, "nl": 0.20, "de": 0.05, "en": 0.03}
    _install(monkeypatch, [es_heavy, es_heavy, es_heavy])
    audio = [0] * 9  # length 9 > window 3 -> three windows

    lang, confidence = tr._detect_constrained_language(audio)

    assert lang == "nl"  # best of the three, NOT "es"
    assert lang in tr.SUPPORTED_LANGUAGES


def test_low_confidence_when_true_language_unsupported(monkeypatch):
    """When the true language is outside the set, the chosen language's absolute
    probability is low — that is the signal the UI surfaces ('not sure?')."""
    es_heavy = {"es": 0.70, "nl": 0.20, "de": 0.05, "en": 0.03}
    _install(monkeypatch, [es_heavy, es_heavy, es_heavy])

    _lang, confidence = tr._detect_constrained_language([0] * 9)

    assert confidence < 0.6  # below the UI's surfacing threshold


# --- multi-window vote beats a single opening window ------------------------

def test_multi_window_vote_overrides_ambiguous_opening(monkeypatch):
    """A near-coin-flip opening (slightly German) must not decide the recording
    when the bulk of it is clearly Dutch."""
    opening = {"de": 0.35, "nl": 0.33, "en": 0.30}   # single-window -> "de"
    dutch = {"nl": 0.90, "de": 0.05, "en": 0.03}
    _install(monkeypatch, [opening, dutch, dutch])

    lang, confidence = tr._detect_constrained_language([0] * 9)

    assert lang == "nl"
    assert confidence > 0.6  # aggregate mass is confidently Dutch


def test_all_three_windows_sampled(monkeypatch):
    fake = _install(monkeypatch, [{"nl": 0.9}, {"nl": 0.9}, {"nl": 0.9}])
    tr._detect_constrained_language([0] * 9)
    assert len(fake.window_lengths) == 3  # opening, middle, tail


# --- short audio uses a single window ---------------------------------------

def test_short_audio_single_window(monkeypatch):
    fake = _install(monkeypatch, [{"nl": 0.95, "de": 0.03, "en": 0.02}])
    lang, confidence = tr._detect_constrained_language([0, 0])  # <= window 3
    assert lang == "nl"
    assert confidence == 0.95
    assert len(fake.window_lengths) == 1


# --- degenerate audio falls back rather than raising ------------------------

def test_degenerate_audio_falls_back(monkeypatch):
    # sr=5 makes the 2-sample window sub-"1s", so no window is usable.
    _install(monkeypatch, [{"nl": 0.9}], sr=5, window=3)
    lang, confidence = tr._detect_constrained_language([0, 0])
    assert lang == tr.SUPPORTED_LANGUAGES[0]
    assert confidence == 0.0


def test_supported_set_is_en_de_nl():
    assert tr.SUPPORTED_LANGUAGES == ("en", "de", "nl")
