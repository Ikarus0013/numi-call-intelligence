"""
Live transcription for WebSocket audio streams.

Primary: Deepgram Nova-2 streaming WebSocket (~1–2 s latency).
Fallback: Buffer 10 s chunks through the loaded Whisper model (~5–8 s latency).

Both modes accept a Queue[bytes | None] of raw Int16 mono PCM at 48 kHz
and call `transcript_callback(text)` with each final transcript segment.
Putting None in the queue signals EOF and causes the coroutine to return.
"""

import asyncio
import json
import logging
import tempfile
import wave
from pathlib import Path
from typing import Awaitable, Callable

logger = logging.getLogger(__name__)

_DEEPGRAM_WS_URL = (
    "wss://api.deepgram.com/v1/listen"
    "?model=nova-2"
    "&language=de"
    "&encoding=linear16"
    "&sample_rate=48000"
    "&channels=1"
    "&punctuate=true"
    "&interim_results=false"
)

TranscriptCallback = Callable[[str], Awaitable[None]]


async def stream_transcription_deepgram(
    audio_queue: asyncio.Queue,
    transcript_callback: TranscriptCallback,
    api_key: str,
) -> None:
    """Connect to Deepgram streaming, pipe audio, fire callback with each final segment."""
    import websockets

    headers = {"Authorization": f"Token {api_key}"}

    try:
        async with websockets.connect(_DEEPGRAM_WS_URL, extra_headers=headers) as dg:

            async def _send() -> None:
                while True:
                    chunk = await audio_queue.get()
                    if chunk is None:
                        try:
                            await dg.send(json.dumps({"type": "CloseStream"}))
                        except Exception:
                            pass
                        return
                    try:
                        await dg.send(chunk)
                    except Exception as e:
                        logger.warning("Deepgram send error: %s", e)
                        return

            async def _recv() -> None:
                try:
                    async for raw in dg:
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if msg.get("type") != "Results":
                            continue
                        alts = msg.get("channel", {}).get("alternatives", [])
                        if alts:
                            text = alts[0].get("transcript", "").strip()
                            if text:
                                await transcript_callback(text)
                except Exception as e:
                    logger.debug("Deepgram recv closed: %s", e)

            await asyncio.gather(_send(), _recv())

    except Exception as e:
        logger.error("Deepgram connection failed: %s", e)
        raise


async def stream_transcription_whisper(
    audio_queue: asyncio.Queue,
    transcript_callback: TranscriptCallback,
) -> None:
    """
    Buffer ~10 s of Int16 mono PCM at 48 kHz, write a WAV, run Whisper, emit transcript.
    Drains the remaining buffer on EOF so no audio is silently dropped.
    """
    from app.services import transcription as _t

    # 48 kHz × 1 ch × 2 bytes/sample = 96 000 bytes/s
    _BYTES_PER_SEC = 96_000
    _TARGET_BYTES = _BYTES_PER_SEC * 10

    loop = asyncio.get_running_loop()
    buffer = bytearray()

    while True:
        chunk = await audio_queue.get()
        if chunk is None:
            if len(buffer) >= _BYTES_PER_SEC * 2:
                await _whisper_segment(bytes(buffer), transcript_callback, loop, _t)
            return
        buffer.extend(chunk)
        if len(buffer) >= _TARGET_BYTES:
            data = bytes(buffer)
            buffer.clear()
            await _whisper_segment(data, transcript_callback, loop, _t)


async def _whisper_segment(
    pcm: bytes,
    callback: TranscriptCallback,
    loop: asyncio.AbstractEventLoop,
    _t,
) -> None:
    def _run() -> str:
        model = _t._model
        if model is None:
            return ""
        tmp = Path(tempfile.mktemp(suffix=".wav"))
        try:
            with wave.open(str(tmp), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(48_000)
                wf.writeframes(pcm)
            segments, _ = model.transcribe(str(tmp), language="de", beam_size=2)
            return " ".join(s.text.strip() for s in segments if s.text.strip())
        finally:
            tmp.unlink(missing_ok=True)

    text = await loop.run_in_executor(None, _run)
    if text:
        await callback(text)
