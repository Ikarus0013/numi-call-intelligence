"""
WebSocket endpoint for real-time coaching during live calls.

URL: ws://{host}/ws/live/{rep_id}

Protocol:
  1. Client connects.
  2. Client sends first TEXT frame (JSON):
       {"token": "<jwt>", "call_type": "cold_call|discovery|demo|..."}
  3. Backend validates JWT and checks rep_id matches.
  4. Client sends audio as binary frames:
       Raw Int16 mono PCM, 48 kHz, accumulated in ~4 s chunks.
  5. Backend transcribes (Deepgram if DEEPGRAM_API_KEY set, else Whisper) and,
     when enough new words accumulate, calls Claude Haiku for a hint.
  6. Hints are pushed back as TEXT frames (JSON):
       {"hint": "...", "type": "discovery|objection|positive"}
  7. On call end the client closes normally; backend drains queues and exits.
"""

import asyncio
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from jose import JWTError, jwt

from app.core.config import settings
from app.services.live_coaching_hints import (
    MIN_HINT_INTERVAL,
    MIN_NEW_WORDS,
    generate_hint,
)
from app.services.live_transcription import (
    stream_transcription_deepgram,
    stream_transcription_whisper,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_AUTH_TIMEOUT = 10.0   # seconds to wait for the initial auth frame
_AUDIO_QUEUE_MAX = 60  # ~4 minutes of 4-second chunks


async def _hint_loop(
    websocket: WebSocket,
    transcript_queue: asyncio.Queue,
    call_type: str,
) -> None:
    """Accumulate transcript segments and push throttled hints back to the client."""
    rolling = ""
    words_at_last_hint = 0
    time_of_last_hint = 0.0

    while True:
        segment = await transcript_queue.get()
        if segment is None:
            return

        rolling = (rolling + " " + segment).strip()
        words_now = len(rolling.split())
        now = time.monotonic()

        new_words = words_now - words_at_last_hint
        elapsed = now - time_of_last_hint

        if new_words >= MIN_NEW_WORDS and elapsed >= MIN_HINT_INTERVAL:
            hint = await generate_hint(rolling, call_type)
            if hint:
                words_at_last_hint = words_now
                time_of_last_hint = time.monotonic()
                try:
                    await websocket.send_json(hint)
                except Exception:
                    logger.warning("Failed to push hint — client likely disconnected")
                    return


@router.websocket("/ws/live/{rep_id}")
async def live_coaching_ws(websocket: WebSocket, rep_id: str) -> None:
    await websocket.accept()

    # Step 1: receive auth frame
    try:
        auth = await asyncio.wait_for(websocket.receive_json(), timeout=_AUTH_TIMEOUT)
    except asyncio.TimeoutError:
        await websocket.close(code=4000, reason="auth timeout")
        return
    except Exception:
        await websocket.close(code=4000, reason="invalid auth frame")
        return

    token: str = auth.get("token", "")
    call_type: str = auth.get("call_type", "cold_call")

    # Step 2: validate JWT
    try:
        payload = jwt.decode(
            token, settings.jwt_secret, algorithms=[settings.jwt_algorithm]
        )
        token_rep_id = str(payload.get("rep_id", ""))
    except JWTError:
        await websocket.close(code=4001, reason="invalid token")
        return

    if token_rep_id != rep_id:
        await websocket.close(code=4001, reason="rep_id mismatch")
        return

    # Step 3: wire up queues and background tasks
    audio_queue: asyncio.Queue = asyncio.Queue(maxsize=_AUDIO_QUEUE_MAX)
    transcript_queue: asyncio.Queue = asyncio.Queue()

    async def on_transcript(text: str) -> None:
        await transcript_queue.put(text)

    use_deepgram = bool(settings.deepgram_api_key)
    if use_deepgram:
        transcription_coro = stream_transcription_deepgram(
            audio_queue, on_transcript, settings.deepgram_api_key
        )
    else:
        logger.info("DEEPGRAM_API_KEY not set — falling back to Whisper for rep %s", rep_id)
        transcription_coro = stream_transcription_whisper(audio_queue, on_transcript)

    transcription_task = asyncio.create_task(transcription_coro)
    hint_task = asyncio.create_task(_hint_loop(websocket, transcript_queue, call_type))

    logger.info(
        "Live coaching session started: rep=%s call_type=%s deepgram=%s",
        rep_id, call_type, use_deepgram,
    )

    # Step 4: receive audio chunks until disconnect
    try:
        while True:
            chunk = await websocket.receive_bytes()
            try:
                audio_queue.put_nowait(chunk)
            except asyncio.QueueFull:
                logger.warning("Audio queue full — dropping chunk for rep %s", rep_id)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.error("Live coaching error for rep %s: %s", rep_id, e)
    finally:
        # Signal both background tasks to drain and exit
        await audio_queue.put(None)
        await transcript_queue.put(None)
        await asyncio.gather(transcription_task, hint_task, return_exceptions=True)
        logger.info("Live coaching session ended: rep=%s", rep_id)
