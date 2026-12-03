#!/usr/bin/env python3
"""Seed the planted-flaw fixture corpus as fully-analyzed v3 calls (NUM-855).

The corpus (tests/fixtures/v3_planted_flaw_corpus) is event-timeline-only;
this script makes it inspectable end to end in a local workspace:

  * synthesizes transcript segments from each case's flat events, so every
    `cited_event_ids` entry resolves to a highlightable verbatim quote in
    the transcript pane (the click-to-evidence done-when),
  * attaches the real tribunal outputs recorded under evals/runs/tribunal/
    (rubrics = final_output, critic_deltas, score_audit_ledger = ledger),
  * computes real deterministic metrics over the synthesized segments,
  * seeds FP_DE_11 (no_show) / FP_DE_12 (internal) as cannot_assess rows
    with trust_gate_metadata, exercising the RefusalCard.

Idempotent: call ids are uuid5 of the case id, so re-runs update in place.

Usage (inside the API container or a venv with backend deps + DB up):

    python scripts/seed_v3_fixture_corpus.py --email manager@acme.test
    python scripts/seed_v3_fixture_corpus.py --export-e2e   # no DB needed

--export-e2e writes GET /calls/{id}-shaped JSON for two representative
cases into frontend/e2e/fixtures/num855/ for the Playwright spec. Only the
exported payloads carry a synthetic `coaching_point` (D4 shape) so the
apex card is testable before NUM-854 lands; DB rows never fake one.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.services.coaching_v2.metrics import compute_metrics
from app.services.triage import build_score_context
from tests.fixtures.v3_planted_flaw_corpus import PLANTED_FLAW_CASES

BACKEND_DIR = Path(__file__).resolve().parent.parent
TRIBUNAL_RUNS = BACKEND_DIR / "evals" / "runs" / "tribunal"
E2E_FIXTURE_DIR = (
    BACKEND_DIR.parent / "frontend" / "e2e" / "fixtures" / "num855"
)

NAMESPACE = uuid.UUID("00000000-0000-0000-0000-00000000a855")

REFUSAL_CASES = {
    "FP_DE_11": "no_show",
    "FP_DE_12": "internal_call",
}

# Speaker fallback per event type when the event itself carries none:
# objections / pains / buying signals are prospect statements.
_PROSPECT_TYPES = {"objection", "pain_point", "buying_signal"}

_LEAD_INS = ("Also, ", "Ehrlich gesagt: ", "")


def case_call_id(case_id: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"num855-fixture-{case_id}")


def synthesize_segments(case) -> list[dict]:
    """One segment per timeline event plus a neutral opener; the verbatim
    quote is embedded verbatim so the UI substring highlight always lands."""
    flat = sorted(case.timeline["flat"], key=lambda e: e["timestamp_seconds"])
    segments: list[dict] = [
        {
            "speaker": "rep",
            "text": "Schön, dass es geklappt hat. Lassen Sie uns direkt einsteigen.",
            "start": 0.0,
            "end": min(12.0, flat[0]["timestamp_seconds"]) if flat else 12.0,
            "asr_confidence": 0.95,
        }
    ]
    for i, event in enumerate(flat):
        start = float(event["timestamp_seconds"])
        next_start = (
            float(flat[i + 1]["timestamp_seconds"]) if i + 1 < len(flat) else start + 14.0
        )
        speaker = event.get("speaker") or (
            "prospect" if event["type"] in _PROSPECT_TYPES else "rep"
        )
        # FP_DE_02, second event: a low-ASR span, so caution propagation
        # (dotted underline + chip ~ mark) is demonstrable on the corpus.
        low_asr = case.case_id == "FP_DE_02" and i == 1
        segments.append(
            {
                "speaker": speaker,
                "text": _LEAD_INS[i % len(_LEAD_INS)] + event["verbatim_quote"],
                "start": start,
                "end": min(start + 14.0, next_start) if next_start > start else start + 14.0,
                "asr_confidence": 0.52 if low_asr else round(0.93 + (i % 5) * 0.01, 2),
            }
        )
    return segments


def gate_metadata(case, segments: list[dict]) -> dict:
    asr_values = [s["asr_confidence"] for s in segments]
    prospect_talk = sum(
        (s["end"] - s["start"]) for s in segments if s["speaker"] == "prospect"
    )
    speaker_count = 3 if case.case_id == "FP_DE_12" else 2
    meta = {
        "language_detected": case.lang,
        "asr_mean_confidence": round(sum(asr_values) / len(asr_values), 4),
        "speaker_count": speaker_count,
        "prospect_talk_seconds": round(prospect_talk, 1),
    }
    if case.case_id == "FP_DE_12":
        meta["all_speakers_same_company"] = True
    return meta


def load_tribunal_record(case_id: str) -> dict | None:
    path = TRIBUNAL_RUNS / f"{case_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text())


def synthetic_coaching_point(case) -> dict | None:
    """D4-shaped coaching point derived from the planted flaw — e2e export
    only (the wire field ships with NUM-854); never written to the DB."""
    if not case.flaw_manifest:
        return None
    flaw = case.flaw_manifest[0]
    if not flaw.evidence_event_id:
        return None
    flat = sorted(case.timeline["flat"], key=lambda e: e["timestamp_seconds"])
    said_next = next(
        (
            e
            for e in flat
            if e["timestamp_seconds"] > flaw.timestamp_seconds
            and (e.get("speaker") or "rep") == "rep"
        ),
        None,
    )
    return {
        "title": flaw.expected_finding.split(". ")[0].rstrip(".") + ".",
        "cited_event_ids": [flaw.evidence_event_id],
        "what_you_said_event_id": said_next["event_id"] if said_next else None,
        "should_have_said_text": (
            "Was müsste passieren, damit das intern freigegeben wird, "
            "und wer entscheidet das?"
        ),
        "drill": (
            "Nächste 3 Calls: sobald das Thema auftaucht, erst die "
            "Klärungsfrage stellen, dann weiterführen."
        ),
    }


def build_call_payload(case, include_coaching_point: bool) -> dict:
    """GET /calls/{id}-shaped payload for one fixture case (e2e export)."""
    segments = synthesize_segments(case)
    record = load_tribunal_record(case.case_id)
    refusal_reason = REFUSAL_CASES.get(case.case_id)
    duration = int(max(s["end"] for s in segments)) + 20
    meta = gate_metadata(case, segments)

    trust_gates = {
        "classified_call_type": (
            "internal" if refusal_reason == "internal_call" else
            "no_show" if refusal_reason == "no_show" else case.call_type
        ),
        "call_type_confidence": 0.94,
        "scorability_verdict": "cannot_assess" if refusal_reason else "scorable",
        "scorability_reason": refusal_reason,
        "metadata": meta,
    }

    payload: dict = {
        "call_id": str(case_call_id(case.case_id)),
        "rep_id": None,
        "rep_name": "Jonas K.",
        "source": "manual_upload",
        "call_date": "2026-06-09T10:00:00",
        "duration_seconds": duration,
        "prospect_type": case.title,
        "call_type": "discovery" if case.call_type == "negotiation" else (
            case.call_type if case.call_type in
            {"cold_call", "discovery", "demo", "follow_up", "closing", "other"}
            else None
        ),
        "status": "done",
        "trust_gates": trust_gates,
        "transcript": {
            "full_text": "\n".join(s["text"] for s in segments),
            "segments": segments,
            "language": case.lang,
            "asr_mean_confidence": meta["asr_mean_confidence"],
            "language_confidence": 0.99,
        },
        "coaching": None,
    }

    if record is not None and not refusal_reason:
        final = record["final_output"]
        scores = final.get("scores") or {}
        coaching = {
            "overall_score": scores.get("overall") or 0,
            "summary": case.description,
            "strengths": [],
            "improvements": [f.expected_finding for f in case.flaw_manifest],
            "objection_handling_score": scores.get("objection_handling") or 0,
            "discovery_score": scores.get("discovery") or 0,
            "issue_tags": [],
            "follow_up_email": None,
            "metrics": compute_metrics(segments),
            "score_audit_ledger": record["ledger"],
            "pipeline_version": "v3",
        }
        if include_coaching_point:
            point = synthetic_coaching_point(case)
            if point:
                coaching["coaching_point"] = point
        payload["coaching"] = coaching
        payload["event_timeline"] = case.timeline
        payload["rubrics"] = final
        payload["critic_deltas"] = record["critic_deltas"]

    return payload


def export_e2e_fixtures() -> None:
    E2E_FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    scored = PLANTED_FLAW_CASES["FP_DE_01"]
    refused = PLANTED_FLAW_CASES["FP_DE_11"]

    scored_payload = build_call_payload(scored, include_coaching_point=True)
    refused_payload = build_call_payload(refused, include_coaching_point=False)
    overall = (scored_payload["rubrics"]["scores"] or {}).get("overall")
    score_context = build_score_context(overall, [])

    for name, data in (
        ("call-scored.json", scored_payload),
        ("call-refused.json", refused_payload),
        ("score-context.json", score_context),
    ):
        path = E2E_FIXTURE_DIR / name
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        print(f"wrote {path}")


def seed_db(email: str) -> None:
    from app.core.database import SessionLocal
    from app.models.call import Call
    from app.models.coaching_result import CoachingResult
    from app.models.transcript import Transcript
    from app.models.user import User
    from app.models.workspace import WorkspaceMember

    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        if user is None:
            raise SystemExit(f"No user with email {email!r} — sign up first.")
        workspace_id = user.active_workspace_id
        if workspace_id is None:
            member = (
                db.query(WorkspaceMember)
                .filter(WorkspaceMember.user_id == user.id)
                .first()
            )
            if member is None:
                raise SystemExit(f"{email!r} has no workspace membership.")
            workspace_id = member.workspace_id
        base_date = datetime.now(timezone.utc) - timedelta(days=1)

        seeded = 0
        for offset, (case_id, case) in enumerate(sorted(PLANTED_FLAW_CASES.items())):
            payload = build_call_payload(case, include_coaching_point=False)
            call_id = case_call_id(case_id)
            refusal_reason = REFUSAL_CASES.get(case_id)

            call = db.get(Call, call_id)
            if call is None:
                call = Call(id=call_id, workspace_id=workspace_id, source="manual_upload")
                db.add(call)
            call.rep_id = user.id
            call.duration_seconds = payload["duration_seconds"]
            call.call_date = base_date - timedelta(hours=offset)
            call.prospect_type = case.title
            call.call_type = payload["call_type"]
            call.status = "done"
            tg = payload["trust_gates"]
            call.classified_call_type = tg["classified_call_type"]
            call.call_type_confidence = tg["call_type_confidence"]
            call.scorability_verdict = tg["scorability_verdict"]
            call.scorability_reason = tg["scorability_reason"]
            call.trust_gate_metadata = tg["metadata"]

            tr = payload["transcript"]
            transcript = (
                db.query(Transcript).filter(Transcript.call_id == call_id).first()
            )
            if transcript is None:
                transcript = Transcript(call_id=call_id, workspace_id=workspace_id)
                db.add(transcript)
            transcript.language = tr["language"]
            transcript.language_confidence = tr["language_confidence"]
            transcript.full_text = tr["full_text"]
            transcript.segments = tr["segments"]
            transcript.asr_mean_confidence = tr["asr_mean_confidence"]
            transcript.asr_min_confidence = min(
                s["asr_confidence"] for s in tr["segments"]
            )

            coaching_payload = payload["coaching"]
            if coaching_payload is not None and not refusal_reason:
                coaching = (
                    db.query(CoachingResult)
                    .filter(CoachingResult.call_id == call_id)
                    .first()
                )
                if coaching is None:
                    coaching = CoachingResult(
                        call_id=call_id, workspace_id=workspace_id
                    )
                    db.add(coaching)
                coaching.overall_score = coaching_payload["overall_score"]
                coaching.summary = coaching_payload["summary"]
                coaching.strengths = coaching_payload["strengths"]
                coaching.improvements = coaching_payload["improvements"]
                coaching.objection_handling_score = coaching_payload[
                    "objection_handling_score"
                ]
                coaching.discovery_score = coaching_payload["discovery_score"]
                coaching.issue_tags = coaching_payload["issue_tags"]
                coaching.metrics = coaching_payload["metrics"]
                coaching.score_audit_ledger = coaching_payload["score_audit_ledger"]
                coaching.event_timeline = payload["event_timeline"]
                coaching.rubrics = payload["rubrics"]
                coaching.critic_deltas = payload["critic_deltas"]
                coaching.pipeline_version = "v3"
            seeded += 1

        db.commit()
        print(f"Seeded {seeded} fixture calls into workspace {workspace_id} ({email}).")
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", help="Workspace user to attach fixture calls to")
    parser.add_argument(
        "--export-e2e",
        action="store_true",
        help="Write frontend/e2e/fixtures/num855/*.json instead of touching the DB",
    )
    args = parser.parse_args()
    if args.export_e2e:
        export_e2e_fixtures()
    elif args.email:
        seed_db(args.email)
    else:
        parser.error("pass --email to seed the DB or --export-e2e")


if __name__ == "__main__":
    main()
