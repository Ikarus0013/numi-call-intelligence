"""Recover WAV-wrapped headerless-WebM captures into decodable WebM (NUM-1178).

Vexa v012's record-chunker stored WebM chunks WITHOUT the init segment
(EBML header + Segment + Info + Tracks), and the pre-#361 pull adapter wrapped
those raw bytes in a 44-byte PCM WAV header before uploading (NUM-1158 root
cause). The result sits in MinIO looking like a WAV but containing compressed
Opus-in-WebM Cluster data that ffmpeg refuses outright.

This module rebuilds a decodable file from such bytes, offline and stdlib-only:

  1. strip the fake RIFF/WAV header,
  2. re-align to the first complete Cluster — recovering the truncated
     ``1f`` lead byte when the stream starts exactly at ``43 b6 75`` (the
     chunker cut mid element-ID), or scanning past leading garbage / the
     zero-hole some captures carry at stream start,
  3. sniff the track number and Opus channel count from the first
     SimpleBlock's own bytes (never guessed from config),
  4. synthesize a minimal Opus init segment (EBML + unknown-size Segment +
     Info + Tracks w/ OpusHead CodecPrivate) and prepend it,
  5. walk every Cluster, keeping only structurally-complete elements, so a
     truncated tail or a mid-stream hole cannot poison the decode.

Honesty contract: recovered bytes are NOT recovered speech. The result
carries the skipped-byte counts so callers can report partial loss plainly,
and a successful remux still goes through the normal pipeline's NUM-1157
silence guard before anyone sees a transcript.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

# Matroska element IDs (as raw big-endian byte strings, including the ID's
# own length-marker bits — EBML IDs are stored verbatim).
_CLUSTER_ID = b"\x1f\x43\xb6\x75"
_EBML_MAGIC = b"\x1a\x45\xdf\xa3"
_RIFF_MAGIC = b"RIFF"
_WAV_HEADER_LEN = 44  # canonical PCM header the adapter prepended (NUM-1158)

# Cluster child IDs we accept while walking. Anything else terminates the
# cluster (either the next top-level element or garbage/hole bytes).
_CLUSTER_CHILD_IDS = {
    b"\xe7",  # Timecode
    b"\xa3",  # SimpleBlock
    b"\xa0",  # BlockGroup
    b"\xab",  # PrevSize
    b"\xbf",  # CRC-32
    b"\xec",  # Void
}


class RemuxError(ValueError):
    """Input bytes do not contain a recoverable WebM Cluster stream."""


@dataclass
class RemuxResult:
    webm: bytes
    # Diagnostics for honest reporting (bytes lost != speech lost, but the
    # caller must be able to say exactly what was skipped).
    wav_header_stripped: bool = False
    lead_byte_recovered: bool = False
    leading_bytes_skipped: int = 0  # garbage/zero-hole before first Cluster
    trailing_bytes_dropped: int = 0  # truncated tail after last complete element
    clusters: int = 0
    track_number: int = 1
    channels: int = 1
    first_cluster_timecode_ms: int | None = None
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# EBML primitives
# ---------------------------------------------------------------------------

def _read_vint(data: bytes, pos: int, *, mask_marker: bool) -> tuple[int, int] | None:
    """Read an EBML variable-length integer at ``pos``.

    Returns (value, width) or None when truncated/invalid. ``mask_marker``
    strips the length-descriptor bit (element *sizes*); element *IDs* keep it.
    """
    if pos >= len(data):
        return None
    first = data[pos]
    if first == 0:
        return None
    width = 8 - first.bit_length() + 1
    if pos + width > len(data):
        return None
    value = first & (0xFF >> width) if mask_marker else first
    for i in range(1, width):
        value = (value << 8) | data[pos + i]
    return value, width


def _size_is_unknown(size: int, width: int) -> bool:
    # Unknown size = all size bits set (e.g. 0x01 FF.. or 0xFF for width 1).
    return size == (1 << (7 * width)) - 1


def _encode_vint(value: int, width: int) -> bytes:
    marker = 1 << (7 * width)
    return (marker | value).to_bytes(width, "big")


def _element(element_id: bytes, payload: bytes) -> bytes:
    return element_id + _encode_vint(len(payload), _size_width(len(payload))) + payload


def _size_width(n: int) -> int:
    width = 1
    while n >= (1 << (7 * width)) - 1:  # all-ones value is reserved (unknown)
        width += 1
    return width


# ---------------------------------------------------------------------------
# Step 1-2: strip the WAV wrapper, align to the first complete Cluster
# ---------------------------------------------------------------------------

def _strip_wav(data: bytes, result: RemuxResult) -> bytes:
    if data[:4] == _RIFF_MAGIC and data[8:12] == b"WAVE":
        result.wav_header_stripped = True
        return data[_WAV_HEADER_LEN:]
    return data


def _align_to_cluster(body: bytes, result: RemuxResult) -> bytes:
    if body[:4] == _EBML_MAGIC:
        raise RemuxError(
            "input already carries an EBML init segment — nothing to recover"
        )
    # The chunker's signature cut: stream begins exactly at the Cluster ID
    # minus its 1f lead byte (NUM-1158 forensics, box objects `43 b6 75…`).
    if body[:3] == _CLUSTER_ID[1:]:
        result.lead_byte_recovered = True
        result.notes.append("recovered truncated 1f Cluster lead byte")
        return _CLUSTER_ID[:1] + body
    idx = body.find(_CLUSTER_ID)
    if idx < 0:
        raise RemuxError("no WebM Cluster marker found in input")
    if idx > 0:
        result.leading_bytes_skipped = idx
        zeros = len(body[:idx]) - len(body[:idx].lstrip(b"\x00"))
        result.notes.append(
            f"skipped {idx} bytes before first Cluster"
            + (f" ({zeros} of them zero-hole)" if zeros else "")
        )
    return body[idx:]


# ---------------------------------------------------------------------------
# Step 3: sniff track number + channel count from the first SimpleBlock
# ---------------------------------------------------------------------------

def _sniff_first_block(stream: bytes, result: RemuxResult) -> None:
    pos = 0
    end = min(len(stream), 1 << 20)
    while pos < end:
        if stream[pos : pos + 1] == b"\xa3":
            size = _read_vint(stream, pos + 1, mask_marker=True)
            if size is None:
                pos += 1
                continue
            _, size_w = size
            block = pos + 1 + size_w
            track = _read_vint(stream, block, mask_marker=True)
            if track is None:
                pos += 1
                continue
            track_no, track_w = track
            # SimpleBlock: track vint, s16 relative timecode, flags byte,
            # then the first Opus packet. TOC byte bit 0x04 = stereo.
            toc_at = block + track_w + 3
            if 0 < track_no < 128 and toc_at < len(stream):
                result.track_number = track_no
                result.channels = 2 if stream[toc_at] & 0x04 else 1
                return
        pos += 1
    result.notes.append("no SimpleBlock sniffed; defaulting track 1 mono")


# ---------------------------------------------------------------------------
# Step 4: synthesize the Opus init segment
# ---------------------------------------------------------------------------

def _build_init_segment(track_number: int, channels: int) -> bytes:
    ebml = _element(
        _EBML_MAGIC,
        _element(b"\x42\x86", b"\x01")  # EBMLVersion
        + _element(b"\x42\xf7", b"\x01")  # EBMLReadVersion
        + _element(b"\x42\xf2", b"\x04")  # EBMLMaxIDLength
        + _element(b"\x42\xf3", b"\x08")  # EBMLMaxSizeLength
        + _element(b"\x42\x82", b"webm")  # DocType
        + _element(b"\x42\x87", b"\x04")  # DocTypeVersion
        + _element(b"\x42\x85", b"\x02"),  # DocTypeReadVersion
    )
    info = _element(
        b"\x15\x49\xa9\x66",
        _element(b"\x2a\xd7\xb1", (1_000_000).to_bytes(3, "big"))  # 1 ms scale
        + _element(b"\x4d\x80", b"numi-webm-remux")  # MuxingApp
        + _element(b"\x57\x41", b"numi-webm-remux NUM-1178"),  # WritingApp
    )
    # RFC 7845 identification header; PreSkip 312 samples (libopus default).
    opus_head = (
        b"OpusHead"
        + struct.pack("<BBHIhB", 1, channels, 312, 48000, 0, 0)
    )
    track_entry = _element(
        b"\xae",
        _element(b"\xd7", bytes([track_number]))  # TrackNumber
        + _element(b"\x73\xc5", bytes([track_number]))  # TrackUID
        + _element(b"\x83", b"\x02")  # TrackType: audio
        + _element(b"\x86", b"A_OPUS")  # CodecID
        + _element(b"\x63\xa2", opus_head)  # CodecPrivate
        + _element(
            b"\xe1",  # Audio
            _element(b"\xb5", struct.pack(">f", 48000.0))  # SamplingFrequency
            + _element(b"\x9f", bytes([channels])),  # Channels
        ),
    )
    tracks = _element(b"\x16\x54\xae\x6b", track_entry)
    # Segment with UNKNOWN size so the Cluster stream can simply follow.
    segment_header = b"\x18\x53\x80\x67" + b"\x01" + b"\xff" * 7
    return ebml + segment_header + info + tracks


# ---------------------------------------------------------------------------
# Step 5: keep only structurally complete Cluster content
# ---------------------------------------------------------------------------

def _walk_cluster_children(stream: bytes, pos: int, end: int) -> int:
    """Walk cluster children from ``pos``; return the end of the last
    complete child (a truncated/garbage child is excluded)."""
    while pos < end:
        cid = stream[pos : pos + 1]
        if cid not in _CLUSTER_CHILD_IDS:
            break
        size = _read_vint(stream, pos + 1, mask_marker=True)
        if size is None:
            break
        size_v, size_w = size
        child_end = pos + 1 + size_w + size_v
        if _size_is_unknown(size_v, size_w) or child_end > end:
            break
        pos = child_end
    return pos


def _extract_clusters(stream: bytes, result: RemuxResult) -> bytes:
    out = bytearray()
    pos = 0
    dropped = 0
    while pos < len(stream):
        idx = stream.find(_CLUSTER_ID, pos)
        if idx < 0:
            dropped += len(stream) - pos
            break
        if idx > pos:
            dropped += idx - pos
        header = _read_vint(stream, idx + 4, mask_marker=True)
        if header is None:
            dropped += 4
            pos = idx + 4
            continue
        size_v, size_w = header
        body_start = idx + 4 + size_w
        if _size_is_unknown(size_v, size_w):
            # Streaming cluster: ends at the next Cluster ID (or EOF).
            nxt = stream.find(_CLUSTER_ID, body_start)
            declared_end = nxt if nxt >= 0 else len(stream)
        else:
            declared_end = min(body_start + size_v, len(stream))
        content_end = _walk_cluster_children(stream, body_start, declared_end)
        if content_end > body_start:
            payload = stream[body_start:content_end]
            # Re-emit with a KNOWN size: we may have shortened the cluster,
            # and a known size keeps the output seekable-parser friendly.
            out += _CLUSTER_ID + _encode_vint(len(payload), _size_width(len(payload)))
            out += payload
            result.clusters += 1
            if result.first_cluster_timecode_ms is None and payload[:1] == b"\xe7":
                tc = _read_vint(payload, 1, mask_marker=True)
                if tc is not None:
                    tc_v, tc_w = tc
                    if 1 + tc_w + tc_v <= len(payload):
                        result.first_cluster_timecode_ms = int.from_bytes(
                            payload[1 + tc_w : 1 + tc_w + tc_v], "big"
                        )
            dropped += declared_end - content_end
        else:
            dropped += declared_end - idx
        pos = max(declared_end, body_start)
    result.trailing_bytes_dropped = dropped
    if dropped:
        result.notes.append(
            f"dropped {dropped} bytes of incomplete/garbage element data"
        )
    return bytes(out)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def remux_wav_wrapped_webm(data: bytes) -> RemuxResult:
    """Rebuild a decodable Opus WebM from a WAV-wrapped headerless capture.

    Raises RemuxError when the bytes contain no recoverable Cluster stream
    (e.g. a real PCM WAV — which must NOT be run through this tool).
    """
    if len(data) < 64:
        raise RemuxError("input too short to be a capture")
    result = RemuxResult(webm=b"")
    body = _strip_wav(data, result)
    stream = _align_to_cluster(body, result)
    _sniff_first_block(stream, result)
    clusters = _extract_clusters(stream, result)
    if not clusters:
        raise RemuxError("no complete Cluster survived extraction")
    result.webm = (
        _build_init_segment(result.track_number, result.channels) + clusters
    )
    return result
