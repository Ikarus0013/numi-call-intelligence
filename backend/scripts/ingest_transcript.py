#!/usr/bin/env python3
"""Seed a speaker-labeled transcript (no audio) as a fully analyzed call (NUM-868).

Production ingestion is audio-only (POST /calls/upload → Whisper → pyannote).
This ops tool ingests a transcript that already carries speaker labels —
Ron's P4 dogfood on third-party transcripts, NUM-859 demo-workspace seeding —
and enters the V3 stack at L1: Call + Transcript rows are created from the
transcript turns, L0 trust gates run on the real signals, then the standard
post-transcription flow (v1 ``analyze_call`` + ``run_v2_shadow``) runs
exactly as the production dispatcher would.

Honesty rules (the point of the tool, not incidental):

  * ASR-confidence fields stay NULL everywhere — segments carry no
    ``asr_confidence``, ``Transcript.asr_mean_confidence``/``asr_min_confidence``
    stay NULL, and fail-open gate substitutions (``run_trust_gates`` swaps
    1.0 in for a missing ASR signal) are nulled back out of the persisted
    ``trust_gate_metadata``. The report's trust strip then omits the ASR
    fact (NUM-853 R3 fallback) instead of showing an invented "ASR 1.00".
  * Segment timing without source timestamps is synthesized at a fixed
    speaking rate, so pace/silence metrics on these calls are estimates.

Input formats (by file extension):

  * ``.txt`` — one turn per line, ``Speaker Name: text``. An optional
    leading ``[hh:mm:ss]`` / ``[mm:ss]`` timestamp is used for segment
    timing when present. Lines without a ``Name:`` prefix continue the
    previous turn. German content is the expected case.
  * ``.json`` — an eval-corpus fixture (evals/fixtures/*.json schema):
    ``transcript.segments`` with start/end/text/speaker plus top-level
    language/call_type/duration_seconds. Fixture ``asr_confidence`` values
    are stripped (synthetic, and this tool's contract is ASR-absent).

Speaker → role mapping: ``--rep-speaker`` names the rep's transcript label
(case-insensitive); default is the first speaker. Every other speaker is
labeled ``prospect`` (same heuristic as the pyannote path).

``--pseudonymize`` replaces participant names BEFORE anything is persisted:
each speaker label and its name tokens are replaced with Rep / Prospect in
all segment text. ``--alias "Original=Replacement"`` (repeatable) covers
extra names (companies, colleagues mentioned in passing). Check the result
with ``--dry-run`` before seeding third-party data.

Usage (inside the API container — staging or local compose):

    docker compose exec api python scripts/ingest_transcript.py \
        path/to/call.txt --email manager@acme.test \
        --call-type discovery --call-date 2026-06-10 --pseudonymize

    # eval-fixture smoke test (the NUM-868 done-when path):
    docker compose exec api python scripts/ingest_transcript.py \
        evals/fixtures/contrast-discovery-weak-01.json --email manager@acme.test

Idempotent: the call id is a uuid5 of (workspace, normalized turns), so
re-running the same file updates the call in place (the previous coaching
row is replaced).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import re
import os
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

NAMESPACE = uuid.UUID("00000000-0000-0000-0000-00000000a868")

CALL_TYPES = ("cold_call", "discovery", "demo", "follow_up", "closing", "other")

# Synthesized timing: ~138 wpm German conversational rate + a short
# inter-turn gap. Estimates by construction — see module docstring.
_WORDS_PER_SECOND = 2.3
_MIN_TURN_SECONDS = 0.8
_TURN_GAP_SECONDS = 0.4

# trust_gate_metadata keys that run_trust_gates fills with fail-open
# substitutions when the signal is absent (named in gates_skipped). The
# substitution is correct gate INPUT but must not be persisted as if
# measured — the trust strip renders metadata values verbatim.
_SUBSTITUTED_KEY_FOR_GATE = {
    "low_asr_confidence": "asr_mean_confidence",
    "wrong_language": "language_detected",
    "no_show": "prospect_talk_seconds",
}

_TIMESTAMP_RE = re.compile(r"^\s*[\[\(]?(?:(\d{1,2}):)?(\d{1,3}):(\d{2})[\]\)]?\s*")
_SPEAKER_LINE_RE = re.compile(r"^([^:]{1,60}?)\s*:\s*(.*)$")


@dataclass
class Turn:
    speaker_label: str
    text: str
    timestamp_seconds: float | None = None


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _parse_timestamp(line: str) -> tuple[float | None, str]:
    m = _TIMESTAMP_RE.match(line)
    if not m:
        return None, line
    hours = int(m.group(1)) if m.group(1) else 0
    seconds = hours * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return float(seconds), line[m.end():]


def _candidate_label(prefix: str) -> bool:
    return len(prefix.split()) <= 4 and not re.search(r"[.?!,;]", prefix)


def parse_txt_transcript(text: str) -> list[Turn]:
    """Parse ``Speaker: text`` lines into turns.

    Two passes: a prefix counts as a speaker label only when it looks like
    a name (≤ 4 words, no sentence punctuation) AND either opens the file
    or recurs. A mid-sentence colon on a continuation line ("Also: das
    passt dann") therefore continues the previous turn instead of minting
    a one-off speaker called "Also". Verify parsing with --dry-run.
    """
    lines: list[tuple[float | None, str]] = []
    for raw_line in text.splitlines():
        ts, line = _parse_timestamp(raw_line)
        line = line.strip()
        if line:
            lines.append((ts, line))
    if not lines:
        raise SystemExit("No transcript turns found in input file.")

    counts: dict[str, int] = {}
    for _, line in lines:
        m = _SPEAKER_LINE_RE.match(line)
        if m and _candidate_label(m.group(1).strip()):
            label = m.group(1).strip()
            counts[label] = counts.get(label, 0) + 1
    speakers = {label for label, n in counts.items() if n >= 2}
    first = _SPEAKER_LINE_RE.match(lines[0][1])
    if first and _candidate_label(first.group(1).strip()):
        speakers.add(first.group(1).strip())

    turns: list[Turn] = []
    for ts, line in lines:
        m = _SPEAKER_LINE_RE.match(line)
        if m and m.group(1).strip() in speakers:
            turns.append(
                Turn(
                    speaker_label=m.group(1).strip(),
                    text=m.group(2).strip(),
                    timestamp_seconds=ts,
                )
            )
        elif turns:
            turns[-1].text = (turns[-1].text + " " + line).strip()
        else:
            raise SystemExit(
                f"First content line has no 'Speaker:' prefix: {line!r}"
            )
    if not turns:
        raise SystemExit("No transcript turns found in input file.")
    return turns


def assign_roles(turns: list[Turn], rep_speaker: str | None) -> dict[str, str]:
    """Map each transcript speaker label to rep/prospect."""
    labels: list[str] = []
    for turn in turns:
        if turn.speaker_label not in labels:
            labels.append(turn.speaker_label)
    if rep_speaker is not None:
        rep_label = next(
            (l for l in labels if l.lower() == rep_speaker.lower()),
            None,
        ) or next((l for l in labels if rep_speaker.lower() in l.lower()), None)
        if rep_label is None:
            raise SystemExit(
                f"--rep-speaker {rep_speaker!r} matches no speaker; "
                f"speakers found: {labels}"
            )
    else:
        rep_label = labels[0]
    return {l: ("rep" if l == rep_label else "prospect") for l in labels}


def synthesize_segments(
    turns: list[Turn], role_for: dict[str, str], duration_seconds: int | None
) -> list[dict]:
    """Turns → transcript segments with start/end/text/speaker.

    Source timestamps are used when every turn has one; otherwise timing is
    synthesized at the fixed speaking rate (and linearly scaled to
    ``duration_seconds`` when given). No asr_confidence is ever attached.
    """
    have_timestamps = all(t.timestamp_seconds is not None for t in turns)
    segments: list[dict] = []
    cursor = 0.0
    for i, turn in enumerate(turns):
        est = max(len(turn.text.split()) / _WORDS_PER_SECOND, _MIN_TURN_SECONDS)
        if have_timestamps:
            start = float(turn.timestamp_seconds)
            next_ts = (
                float(turns[i + 1].timestamp_seconds) if i + 1 < len(turns) else None
            )
            end = start + est if next_ts is None else min(next_ts, start + est)
            end = max(end, start + _MIN_TURN_SECONDS)
        else:
            start = cursor
            end = start + est
            cursor = end + _TURN_GAP_SECONDS
        segments.append(
            {
                "start": round(start, 2),
                "end": round(end, 2),
                "text": turn.text,
                "speaker": role_for[turn.speaker_label],
            }
        )
    if not have_timestamps and duration_seconds:
        total = segments[-1]["end"]
        if total > 0:
            scale = duration_seconds / total
            for seg in segments:
                seg["start"] = round(seg["start"] * scale, 2)
                seg["end"] = round(seg["end"] * scale, 2)
    return segments


def load_fixture_segments(path: Path) -> tuple[list[dict], dict]:
    """Load an evals/fixtures/*.json file. Strips asr_confidence."""
    data = json.loads(path.read_text())
    raw = (data.get("transcript") or {}).get("segments")
    if not raw:
        raise SystemExit(f"{path} has no transcript.segments")
    segments = [
        {
            "start": float(seg["start"]),
            "end": float(seg["end"]),
            "text": seg["text"],
            "speaker": seg.get("speaker") or "unknown",
        }
        for seg in raw
    ]
    meta = {
        "language": data.get("language"),
        "call_type": data.get("call_type"),
        "duration_seconds": data.get("duration_seconds"),
        "title": data.get("title"),
        "source_id": data.get("fixture_id"),
    }
    return segments, meta


# ---------------------------------------------------------------------------
# Pseudonymization
# ---------------------------------------------------------------------------


def build_pseudonym_map(
    role_for: dict[str, str], extra_aliases: list[str]
) -> list[tuple[str, str]]:
    """(original, replacement) pairs, longest originals first.

    Each speaker label maps to its role name; individual name tokens
    (>= 3 chars) map there too so "Herr Mustermann" in running text is
    caught, not just the exact label.
    """
    alias_for: dict[str, str] = {}
    prospect_n = 0
    for label, role in role_for.items():
        if role == "rep":
            alias = "Rep"
        else:
            prospect_n += 1
            alias = "Prospect" if prospect_n == 1 else f"Prospect {prospect_n}"
        alias_for[label] = alias
    for spec in extra_aliases:
        if "=" not in spec:
            raise SystemExit(f"--alias must be 'Original=Replacement', got {spec!r}")
        original, replacement = spec.split("=", 1)
        alias_for[original.strip()] = replacement.strip()

    pairs: list[tuple[str, str]] = []
    for original, alias in alias_for.items():
        pairs.append((original, alias))
        for token in original.split():
            if len(token) >= 3 and token.lower() != alias.lower():
                pairs.append((token, alias))
    # Longest first so "Max Mustermann" wins over the bare "Max".
    pairs.sort(key=lambda p: len(p[0]), reverse=True)
    return pairs


def pseudonymize_segments(
    segments: list[dict], pairs: list[tuple[str, str]]
) -> list[dict]:
    def replace(text: str) -> str:
        for original, alias in pairs:
            text = re.sub(
                rf"(?<!\w){re.escape(original)}(?!\w)", alias, text, flags=re.IGNORECASE
            )
        return text

    return [{**seg, "text": replace(seg["text"])} for seg in segments]


# ---------------------------------------------------------------------------
# Trust-gate metadata hygiene
# ---------------------------------------------------------------------------


def gate_metadata_without_substitutions(gate) -> dict:
    """Persistable trust_gate_metadata: fail-open substitutions nulled out.

    ``run_trust_gates`` swaps neutral values in for absent signals (e.g.
    asr_mean_confidence=1.0) so the scorability check can run; persisting
    those as-is would render as measurements in the trust strip. The
    skipped-gate names stay, the invented values do not.
    """
    meta = {**gate.metadata, "gates_skipped": list(gate.gates_skipped)}
    for gate_name in gate.gates_skipped:
        key = _SUBSTITUTED_KEY_FOR_GATE.get(gate_name)
        if key is not None:
            meta[key] = None
    return meta


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------


def deterministic_call_id(workspace_id: uuid.UUID, segments: list[dict]) -> uuid.UUID:
    digest = hashlib.sha256(
        json.dumps(
            [(s["speaker"], s["text"]) for s in segments], ensure_ascii=False
        ).encode()
    ).hexdigest()
    return uuid.uuid5(NAMESPACE, f"num868:{workspace_id}:{digest}")


async def seed(args: argparse.Namespace) -> None:
    from app.core.database import SessionLocal
    from app.core.scope import with_unscoped
    from app.models.call import Call
    from app.models.coaching_result import CoachingResult
    from app.models.transcript import Transcript
    from app.models.user import User
    from app.models.workspace import WorkspaceMember
    from app.services.coaching import analyze_call
    from app.services.coaching_v2 import run_v2_shadow
    from app.services.trust_gates import run_trust_gates

    path = Path(args.path)
    if not path.exists():
        raise SystemExit(f"No such file: {path}")

    fixture_meta: dict = {}
    if path.suffix == ".json":
        segments, fixture_meta = load_fixture_segments(path)
        role_for = {}  # fixture segments are role-labeled already
    else:
        turns = parse_txt_transcript(path.read_text())
        role_for = assign_roles(turns, args.rep_speaker)
        segments = synthesize_segments(turns, role_for, args.duration)

    if args.pseudonymize:
        pairs = build_pseudonym_map(role_for, args.alias)
        if pairs:
            segments = pseudonymize_segments(segments, pairs)

    language = args.language or fixture_meta.get("language") or "de"
    call_type = args.call_type or fixture_meta.get("call_type")
    if call_type not in CALL_TYPES:
        call_type = "other" if call_type else None
    duration = int(
        args.duration
        or fixture_meta.get("duration_seconds")
        or math.ceil(segments[-1]["end"])
    )

    gate = run_trust_gates(
        segments,
        duration_seconds=duration,
        language=language,
        asr_mean_confidence=None,  # no audio, no ASR — never invent one
    )

    if args.dry_run:
        print(f"Parsed {len(segments)} segments from {path.name}:")
        for seg in segments:
            print(f"  [{seg['start']:7.1f}-{seg['end']:7.1f}] {seg['speaker']:>8}: {seg['text']}")
        print(
            f"\nL0 gate: type={gate.call_type} ({gate.call_type_confidence:.2f}) "
            f"verdict={gate.verdict} reason={gate.reason} "
            f"skipped={list(gate.gates_skipped)}"
        )
        return

    with SessionLocal() as db, with_unscoped():
        user = db.query(User).filter(User.email == args.email).first()
        if user is None:
            raise SystemExit(f"No user with email {args.email!r}")
        workspace_id = user.active_workspace_id
        if workspace_id is None:
            member = (
                db.query(WorkspaceMember)
                .filter(WorkspaceMember.user_id == user.id)
                .first()
            )
            if member is None:
                raise SystemExit(f"{args.email!r} has no workspace membership")
            workspace_id = member.workspace_id

        call_id = deterministic_call_id(workspace_id, segments)
        call = db.get(Call, call_id)
        if call is None:
            call = Call(id=call_id, workspace_id=workspace_id, source="manual_upload")
            db.add(call)
        call.rep_id = user.id
        call.recording_url = None  # transcript-only ingest: no audio exists
        call.duration_seconds = duration
        call.call_date = (
            datetime.fromisoformat(args.call_date)
            if args.call_date
            else datetime.now(timezone.utc).replace(tzinfo=None)
        )
        call.call_type = call_type
        call.prospect_type = args.title or fixture_meta.get("title")
        call.status = "analyzing"
        call.classified_call_type = gate.call_type
        call.call_type_confidence = gate.call_type_confidence
        call.scorability_verdict = gate.verdict
        call.scorability_reason = gate.reason
        call.trust_gate_metadata = gate_metadata_without_substitutions(gate)

        transcript = (
            db.query(Transcript).filter(Transcript.call_id == call_id).first()
        )
        if transcript is None:
            transcript = Transcript(call_id=call_id, workspace_id=workspace_id)
            db.add(transcript)
        transcript.language = language
        transcript.language_confidence = None
        transcript.full_text = "\n".join(
            f"{seg['speaker'].capitalize()}: {seg['text']}" for seg in segments
        )
        transcript.segments = segments
        transcript.asr_mean_confidence = None
        transcript.asr_min_confidence = None

        # Re-ingest replaces the previous analysis (analyze_call inserts a
        # fresh row and coaching_results.call_id is unique).
        db.query(CoachingResult).filter(CoachingResult.call_id == call_id).delete()

        if gate.verdict == "cannot_assess":
            call.status = "done"
            db.commit()
            print(
                f"Seeded call {call_id} as REFUSED ({gate.reason}); "
                "no scoring layers run (by design)."
            )
            return
        db.commit()

        print(f"Seeded call {call_id}; running v1 coaching…")
        await analyze_call(call_id, db)
        print("v1 done; running v3 shadow stack (L1+)…")
        await run_v2_shadow(call_id)

        coaching = (
            db.query(CoachingResult).filter(CoachingResult.call_id == call_id).first()
        )
        db.refresh(coaching)
        layers = {
            "metrics": coaching.metrics is not None,
            "event_timeline": coaching.event_timeline is not None,
            "rubrics": coaching.rubrics is not None,
            "critic_deltas": coaching.critic_deltas is not None,
            "score_audit_ledger": coaching.score_audit_ledger is not None,
            "synthesis": coaching.synthesis is not None,
            "grounded_follow_up_email": coaching.grounded_follow_up_email is not None,
        }
        print(f"Done. Call {call_id} in workspace {workspace_id}")
        print("V3 layers persisted: " + ", ".join(k for k, v in layers.items() if v))
        missing = [k for k, v in layers.items() if not v]
        if missing:
            print("MISSING (check api logs): " + ", ".join(missing))
        print(f"Report: /calls/{call_id}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("path", help="Transcript file (.txt speaker-labeled, or evals/fixtures/*.json)")
    parser.add_argument("--email", help="Workspace user to attach the call to (rep)")
    parser.add_argument("--rep-speaker", help="Transcript speaker label of the rep (default: first speaker)")
    parser.add_argument("--call-type", choices=CALL_TYPES, help="User-facing call type")
    parser.add_argument("--call-date", help="ISO date(-time) of the call (default: now)")
    parser.add_argument("--duration", type=int, help="Call duration in seconds (default: derived from timing)")
    parser.add_argument("--language", help="Transcript language code (default: de, or fixture value)")
    parser.add_argument("--title", help="Display label (stored as prospect_type)")
    parser.add_argument(
        "--pseudonymize", action="store_true",
        help="Replace participant names with Rep/Prospect before persisting",
    )
    parser.add_argument(
        "--alias", action="append", default=[], metavar="ORIGINAL=REPLACEMENT",
        help="Extra name replacement (repeatable); only applied with --pseudonymize",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print parsed segments + gate verdict, no DB writes")
    args = parser.parse_args()
    if not args.dry_run and not args.email:
        parser.error("--email is required unless --dry-run")
    asyncio.run(seed(args))


if __name__ == "__main__":
    main()
