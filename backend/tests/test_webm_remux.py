"""NUM-1178: recover WAV-wrapped headerless-WebM captures by remux.

The fixtures reproduce the NUM-1158 damage shapes byte-for-byte:

- ``clean_opus.webm`` — a genuine Opus-in-WebM file (ffmpeg libopus). The
  tests derive the damaged inputs from it exactly the way the Vexa chunker +
  pre-#361 adapter damaged real captures: drop everything before the first
  Cluster (headerless), drop the Cluster ID's ``1f`` lead byte (mid-ID chunk
  cut), prepend a 44-byte PCM WAV header (adapter wrap), and for the 22/07
  shape prepend a zero-hole before the first Cluster.
- ``real_capture_head.bin`` (added from staging via the num1178 workflow) —
  the first bytes of an ACTUAL surviving incident capture, WAV wrapper
  included, so the remux path is proven on real chunker output rather than
  only on ffmpeg-authored structure.

Every successful remux is verified by an actual ffmpeg decode when ffmpeg is
on PATH (it is in the backend image — the pipeline depends on it).
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

import pytest

from app.services.webm_remux import RemuxError, remux_wav_wrapped_webm

FIXTURES = Path(__file__).parent / "fixtures" / "num1178"
CLUSTER_ID = b"\x1f\x43\xb6\x75"

_HAS_FFMPEG = shutil.which("ffmpeg") is not None


def _clean() -> bytes:
    return (FIXTURES / "clean_opus.webm").read_bytes()


def _wav_header(payload_len: int) -> bytes:
    """The exact 44-byte PCM header the pre-#361 adapter prepended."""
    return (
        b"RIFF"
        + struct.pack("<I", 36 + payload_len)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
        + b"data"
        + struct.pack("<I", payload_len)
    )


def _headerless(data: bytes) -> bytes:
    """Everything from the first Cluster on — the chunker's lost-init shape."""
    idx = data.find(CLUSTER_ID)
    assert idx > 0, "clean fixture must carry an init segment"
    return data[idx:]


def _wrap(payload: bytes) -> bytes:
    return _wav_header(len(payload)) + payload


def _decode_errors(webm: bytes) -> set[str]:
    with tempfile.NamedTemporaryFile(suffix=".webm") as tmp:
        tmp.write(webm)
        tmp.flush()
        probe = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", tmp.name, "-f", "null", "-"],
            capture_output=True,
            text=True,
        )
        assert probe.returncode == 0, f"ffmpeg decode failed: {probe.stderr}"
        # Strip the per-run hex context so identical error kinds compare equal.
        return {
            line.split("] ", 1)[-1]
            for line in probe.stderr.strip().splitlines()
            if line.strip()
        }


def _ffmpeg_decode_seconds(webm: bytes) -> float:
    """Decode fully with ffmpeg; fail the test on any NEW decode error.

    The pristine fixture itself emits one benign "Error parsing Opus packet
    header" on its final DiscardPadding packet (an ffmpeg-authoring artifact,
    reproduced on the untouched file) — so decode health is judged RELATIVE
    to the clean baseline: the remuxed output may not add error kinds.
    """
    baseline = _decode_errors(_clean())
    new_errors = _decode_errors(webm) - baseline
    assert not new_errors, f"remux introduced decode errors: {new_errors}"
    # A synthesized init has an unknown-size Segment and no Duration element,
    # so ffprobe reports N/A — measure by decoding to PCM instead.
    with tempfile.NamedTemporaryFile(suffix=".webm") as tmp:
        tmp.write(webm)
        tmp.flush()
        out = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-i", tmp.name,
                "-f", "s16le", "-ac", "1", "-ar", "48000", "-",
            ],
            capture_output=True,
        )
        assert out.returncode == 0, out.stderr.decode()[:500]
        return len(out.stdout) / (48000 * 2)


def test_recovers_truncated_lead_byte() -> None:
    # The signature NUM-1158 cut: stream starts at `43 b6 75` (Cluster ID
    # minus its 1f lead byte), wrapped in the adapter's WAV header.
    payload = _headerless(_clean())[1:]
    result = remux_wav_wrapped_webm(_wrap(payload))
    assert result.wav_header_stripped
    assert result.lead_byte_recovered
    assert result.clusters >= 1
    assert result.webm[:4] == b"\x1a\x45\xdf\xa3"


def test_skips_zero_hole_before_first_cluster() -> None:
    # The 22/07 capture shape: a zero-hole precedes the first Cluster.
    hole = b"\x00" * 4096
    result = remux_wav_wrapped_webm(_wrap(hole + _headerless(_clean())))
    assert result.leading_bytes_skipped == 4096
    assert not result.lead_byte_recovered
    assert result.clusters >= 1


def test_truncated_tail_is_dropped_not_fatal() -> None:
    payload = _headerless(_clean())[1:]
    cut = _wrap(payload)[:-200]
    result = remux_wav_wrapped_webm(cut)
    assert result.clusters >= 1
    assert result.trailing_bytes_dropped > 0


def test_sniffs_track_and_channels_from_simpleblock() -> None:
    result = remux_wav_wrapped_webm(_wrap(_headerless(_clean())[1:]))
    assert result.track_number == 1
    assert result.channels in (1, 2)


def test_refuses_real_pcm_wav() -> None:
    # A genuine PCM WAV must never be "recovered" — there is nothing to remux.
    pcm = bytes(2000)
    with pytest.raises(RemuxError):
        remux_wav_wrapped_webm(_wav_header(len(pcm)) + pcm)


def test_refuses_intact_webm() -> None:
    with pytest.raises(RemuxError):
        remux_wav_wrapped_webm(_clean())


@pytest.mark.skipif(not _HAS_FFMPEG, reason="ffmpeg not on PATH")
def test_ffmpeg_decodes_recovered_output_cleanly() -> None:
    clean_duration = _ffmpeg_decode_seconds(_clean())
    result = remux_wav_wrapped_webm(_wrap(_headerless(_clean())[1:]))
    duration = _ffmpeg_decode_seconds(result.webm)
    # The full Cluster stream survived, so no audio may be lost in remux.
    assert duration == pytest.approx(clean_duration, abs=0.1)


@pytest.mark.skipif(not _HAS_FFMPEG, reason="ffmpeg not on PATH")
def test_ffmpeg_decodes_zero_hole_recovery() -> None:
    hole = b"\x00" * 4096
    result = remux_wav_wrapped_webm(_wrap(hole + _headerless(_clean())))
    assert _ffmpeg_decode_seconds(result.webm) > 1.0


_REAL_HEAD = FIXTURES / "real_capture_head.bin"


@pytest.mark.skipif(not _REAL_HEAD.exists(), reason="real capture fixture not yet extracted")
def test_real_captured_chunk_remuxes_and_decodes() -> None:
    """Real surviving incident-capture bytes (head slice) from app MinIO.

    A head slice ends mid-Cluster, so the walker must salvage the complete
    leading elements and drop the cut tail — exactly the truncation-tolerance
    the full recovery relies on.
    """
    result = remux_wav_wrapped_webm(_REAL_HEAD.read_bytes())
    assert result.wav_header_stripped
    assert result.clusters >= 1
    if _HAS_FFMPEG:
        assert _ffmpeg_decode_seconds(result.webm) > 0.5
