"""Speaker diarization for cold-call recordings (NUM-337, Phase 0).

Wraps `pyannote.audio`'s speaker-diarization pipeline and merges its
speaker labels onto the Whisper transcript segments produced earlier in
the pipeline. The result is a list of segments with a `speaker` field of
`"rep" | "prospect" | "unknown"`.

Rep identification heuristic: the rep typically opens cold calls, so the
first chronological diarization speaker is labelled `"rep"`. All other
speakers become `"prospect"`. Segments that fall outside any diarization
turn (e.g. low-confidence pyannote regions) are labelled `"unknown"`.

The pyannote model is loaded lazily on first use to keep test/import
paths free of the heavy torch + HF download.
"""

from __future__ import annotations

import inspect
import logging
import os
import tempfile
import wave
from threading import Lock
from typing import Any

from minio import Minio

from app.core.config import settings

logger = logging.getLogger(__name__)

_pipeline: Any | None = None
_pipeline_lock = Lock()


def _load_pipeline() -> Any:
    """Lazy-load the pyannote speaker-diarization pipeline.

    Requires `HUGGINGFACE_TOKEN` to be set; raises a clear RuntimeError
    otherwise. The pipeline is cached for the process lifetime.
    """
    global _pipeline
    if _pipeline is not None:
        return _pipeline
    with _pipeline_lock:
        if _pipeline is not None:
            return _pipeline
        token = settings.huggingface_token
        if not token:
            raise RuntimeError(
                "HUGGINGFACE_TOKEN is not set. pyannote.audio requires a HF "
                "token to download speaker-diarization-3.1 weights."
            )
        from pyannote.audio import Pipeline  # local import; heavy dep

        logger.info("Loading pyannote/speaker-diarization-3.1…")
        # NUM-1182: pyannote.audio renamed the auth kwarg `use_auth_token` ->
        # `token`. Our dependency is pinned open (`pyannote.audio>=3.1.0`), so a
        # rebuild silently moved the image onto the newer major and every
        # `from_pretrained` raised `TypeError: unexpected keyword argument
        # 'use_auth_token'` — which meeting_pipeline swallowed as a fall-open to
        # "Speaker 1". Pick the kwarg the installed version actually accepts
        # rather than betting on a version we do not control.
        params = inspect.signature(Pipeline.from_pretrained).parameters
        auth_kwarg = "token" if "token" in params else "use_auth_token"
        try:
            _pipeline = Pipeline.from_pretrained(
                "pyannote/speaker-diarization-3.1",
                **{auth_kwarg: token},
            )
        except TypeError:
            # Signature introspection is defeated by a **kwargs-only wrapper;
            # fall back to the other spelling before giving up.
            other = "use_auth_token" if auth_kwarg == "token" else "token"
            logger.warning(
                "pyannote from_pretrained rejected %r; retrying with %r",
                auth_kwarg, other,
            )
            _pipeline = Pipeline.from_pretrained(
                "pyannote/speaker-diarization-3.1",
                **{other: token},
            )
        if _pipeline is None:
            # pyannote returns None (not an exception) when the token is valid
            # but the account has not accepted the gated-model terms.
            raise RuntimeError(
                "pyannote returned no pipeline for speaker-diarization-3.1. "
                "The HF token is set but almost certainly lacks access: accept "
                "the gated terms on BOTH pyannote/speaker-diarization-3.1 and "
                "pyannote/segmentation-3.0 with the account that owns it."
            )
        logger.info("pyannote pipeline ready.")
    return _pipeline


def _decode_to_wav_16k_mono(src_path: str, dst_path: str) -> None:
    """Decode any container PyAV can open into 16 kHz mono 16-bit PCM WAV.

    NUM-1182: pyannote wants plain PCM (the community-1 model card specifies
    mono 16 kHz), and giving it the raw upload container is how diarization
    silently died. PyAV is already in the image via faster-whisper, and it is
    the same decoder Whisper itself uses — so if transcription could read the
    file, this can too.
    """
    import av  # local import; heavy dep, mirrors the pyannote import below

    with av.open(src_path) as container:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        with wave.open(dst_path, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            for frame in container.decode(audio=0):
                for resampled in resampler.resample(frame):
                    # s16 mono is packed into a single plane; trim to the
                    # frame's real sample count (the plane may be padded).
                    out.writeframes(
                        bytes(resampled.planes[0])[: resampled.samples * 2]
                    )


def _get_minio() -> Minio:
    return Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=False,
    )


def _as_annotation(result: Any) -> Any:
    """Return the pyannote.core `Annotation` from a pipeline call.

    NUM-1182: pyannote.audio 4.x wraps the result in a `DiarizeOutput`
    (fields `speaker_diarization` / `exclusive_speaker_diarization`) instead
    of returning the `Annotation` directly, so `.itertracks` raised
    AttributeError — swallowed by meeting_pipeline as an all-Speaker-1
    fall-open. Accept either shape; we do not pin the major.
    """
    if hasattr(result, "itertracks"):
        return result  # pyannote.audio 3.x: already an Annotation
    annotation = getattr(result, "speaker_diarization", None)
    if annotation is None or not hasattr(annotation, "itertracks"):
        raise RuntimeError(
            "pyannote returned "
            f"{type(result).__name__} with no usable speaker_diarization "
            "Annotation; the pipeline output shape changed again."
        )
    return annotation


def _run_pyannote(audio_path: str) -> list[dict]:
    """Run pyannote on a local audio file. Returns a list of
    `{start, end, speaker_id}` turns in chronological order."""
    pipeline = _load_pipeline()
    annotation = _as_annotation(pipeline(audio_path))
    turns: list[dict] = []
    for turn, _, label in annotation.itertracks(yield_label=True):
        turns.append({"start": float(turn.start), "end": float(turn.end), "speaker_id": str(label)})
    turns.sort(key=lambda t: (t["start"], t["end"]))
    return turns


def _label_map_from_turns(turns: list[dict]) -> dict[str, str]:
    """Map raw pyannote speaker_ids to `rep` / `prospect` labels.

    Heuristic: first chronological speaker is the rep (rep opens cold
    calls). Everyone else is the prospect. With 2 speakers this is
    typically correct; with 3+ speakers everything past the first is
    bucketed as `prospect`.
    """
    label_for: dict[str, str] = {}
    for turn in turns:
        sid = turn["speaker_id"]
        if sid not in label_for:
            label_for[sid] = "rep" if not label_for else "prospect"
    return label_for


def _neutral_label_map_from_turns(turns: list[dict]) -> dict[str, str]:
    """Map raw pyannote speaker_ids to neutral `Speaker 1..N` labels.

    NUM-1064: the meeting/upload path has no rep/prospect roster — an
    uploaded recording is just N voices. We keep pyannote's N-speaker
    separation but drop the sales-call rep/prospect *labeler* (which
    assumed the opener is the rep). Speakers are numbered in order of first
    appearance, so the same voice is always the same `Speaker k` across the
    transcript. Named attribution ("Ruben", "client") is a later ticket
    that needs a roster source (Teams bot / manual) — see plan §7.5.
    """
    label_for: dict[str, str] = {}
    for turn in turns:
        sid = turn["speaker_id"]
        if sid not in label_for:
            label_for[sid] = f"Speaker {len(label_for) + 1}"
    return label_for


def _speaker_for_segment(
    seg: dict, turns: list[dict], label_for: dict[str, str]
) -> tuple[str, float]:
    """Pick the diarization speaker label with the largest time overlap
    against `seg`. Returns (label, diarization_confidence).

    diarization_confidence is the fraction of the segment's duration covered
    by the winning turn: 1.0 means a clean single-speaker segment; 0.0 means
    no turn overlaps (unknown speaker). NUM-845.
    """
    seg_start = float(seg["start"])
    seg_end = float(seg["end"])
    seg_duration = seg_end - seg_start
    best_label = "unknown"
    best_overlap = 0.0
    for turn in turns:
        overlap = max(0.0, min(seg_end, turn["end"]) - max(seg_start, turn["start"]))
        if overlap > best_overlap:
            best_overlap = overlap
            best_label = label_for.get(turn["speaker_id"], "unknown")
    confidence = round(min(1.0, best_overlap / seg_duration), 4) if seg_duration > 0 else 0.0
    return best_label, confidence


def diarize_segments(
    recording_key: str,
    whisper_segments: list[dict],
    *,
    neutral_speakers: bool = False,
) -> list[dict]:
    """Diarize a call recording and merge speaker labels onto Whisper segments.

    Downloads `recording_key` from MinIO, runs pyannote, then for each
    Whisper segment picks the diarization speaker with the largest time
    overlap. Returns a new list of segments — Whisper segments are not
    mutated. Order is preserved.

    NUM-845: each segment now carries `diarization_confidence` (overlap
    fraction [0, 1]) so the V3 L0 gate can inspect speaker-assignment quality.

    NUM-1064: pass `neutral_speakers=True` on the meeting/upload path to get
    `Speaker 1..N` labels instead of the sales-call `rep`/`prospect`
    heuristic. Same pyannote engine (already N-speaker) — only the labeler
    differs. Unknown-speaker segments stay `"unknown"` under either scheme.
    """
    if not whisper_segments:
        return []

    minio = _get_minio()
    # NUM-1182: download under the REAL extension, then hand pyannote a plain
    # 16 kHz mono WAV rather than the source container. The old `.audio` suffix
    # left pyannote unable to infer a format, so `torchaudio.info` reported
    # duration=None and pyannote died deep in `get_num_samples` with
    # "unsupported operand type(s) for *: 'NoneType' and 'int'" — swallowed by
    # meeting_pipeline as yet another all-Speaker-1 fall-open. Decoding here
    # also drops the dependency on whatever container formats the installed
    # pyannote/torchaudio happens to support (uploads are WebM/Opus).
    suffix = os.path.splitext(recording_key)[1] or ".audio"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as src, \
            tempfile.NamedTemporaryFile(suffix=".wav", delete=True) as wav:
        minio.fget_object("call-recordings", recording_key, src.name)
        _decode_to_wav_16k_mono(src.name, wav.name)
        turns = _run_pyannote(wav.name)

    if not turns:
        logger.warning("pyannote returned no turns for %s; labelling segments as unknown", recording_key)
        return [{**seg, "speaker": "unknown", "diarization_confidence": 0.0} for seg in whisper_segments]

    label_for = (
        _neutral_label_map_from_turns(turns)
        if neutral_speakers
        else _label_map_from_turns(turns)
    )
    result = []
    for seg in whisper_segments:
        label, conf = _speaker_for_segment(seg, turns, label_for)
        result.append({**seg, "speaker": label, "diarization_confidence": conf})
    return result
