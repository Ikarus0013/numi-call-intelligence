"""v2 coaching pipeline (NUM-327).

Phase 0 (NUM-337) delivers the deterministic foundation:

- Speaker diarization (pyannote.audio) labels every Whisper segment as
  rep/prospect/unknown and persists onto `Transcript.segments`.
- A pure-Python metrics module computes call-level statistics
  (talk_ratio, longest_monologue, wpm, silences, questions, fillers,
  interruptions) and writes them to `coaching_results.metrics`.

Later phases will layer event timelines, rubrics, critic deltas,
confidence, and priority coaching on top. Until then the primary v2
entry point (`analyze_call`) raises NotImplementedError — flipping the
pipeline to v2 must fail loudly, not silently degrade.

In shadow mode v1 remains user-visible; `run_v2_shadow` runs after v1
commits and merges diarization + metrics onto the same coaching_results
row. Errors are swallowed by the dispatcher.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.orm.attributes import flag_modified

from app.core.database import SessionLocal
from app.models.call import Call
from app.models.coaching_result import CoachingResult as CoachingResultModel
from app.services.coaching_v2.calibration import build_calibration
from app.models.transcript import Transcript
from app.models.workspace import Workspace
from app.schemas.coaching import CoachingResult
from app.services.coaching_v2 import diarization
from app.services.coaching_v2.critic import apply_critic, critique_rubric
from app.services.coaching_v2.derived_detections import run_derived_detections
from app.services.coaching_v2.event_extraction import build_event_timeline, extract_events
from app.services.coaching_v2.ledger import build_audit_ledger
from app.services.coaching_v2.metrics import compute_metrics
from app.services.coaching_v2.rater import rate_rubric
from app.services.coaching_v2.rubrics import DEFAULT_TEMPLATE_ID

logger = logging.getLogger(__name__)


async def analyze_call(call_id: uuid.UUID, db) -> CoachingResult:
    """v2 primary pipeline — not implemented yet.

    Phase 0 only delivers the deterministic metrics sublayer; the full
    v2 result (rubrics, critic deltas, confidence, priority coaching)
    lands in Phase 1+. Flipping `coaching_pipeline_version=v2` before
    then raises explicitly rather than producing partial output.
    """
    raise NotImplementedError(
        "coaching_v2.analyze_call is not implemented yet. Phase 0 only "
        "ships the deterministic metrics layer via run_v2_shadow. Keep "
        "settings.coaching_pipeline_version='v1' until Phase 1 lands."
    )


async def run_v2_shadow(call_id: uuid.UUID, _db_unused=None) -> None:
    """Phase 0 shadow run: diarize + persist + compute metrics.

    Opens its own database session so it is independent of the caller's
    session lifecycle (the dispatcher runs this after v1 has committed).
    Any failure is the caller's problem to swallow — typically the
    dispatcher's `_safe_shadow` wrapper.
    """
    with SessionLocal() as db:
        call = db.query(Call).filter(Call.id == call_id).first()
        if call is None:
            logger.warning("run_v2_shadow: call %s not found", call_id)
            return
        # NUM-844: L0 trust gate — downstream layers skip unscorable calls.
        if call.scorability_verdict == "cannot_assess":
            logger.info(
                "run_v2_shadow: call %s is unscorable (%s); skipping",
                call_id, call.scorability_reason,
            )
            return

        transcript = db.query(Transcript).filter(Transcript.call_id == call_id).first()
        if transcript is None or not transcript.segments:
            logger.warning("run_v2_shadow: transcript missing or empty for call %s", call_id)
            return

        if call.recording_url:
            try:
                diarized = diarization.diarize_segments(call.recording_url, list(transcript.segments))
            except Exception:
                logger.exception("run_v2_shadow: diarization failed for call %s; falling back to unknown", call_id)
                diarized = [{**seg, "speaker": "unknown"} for seg in transcript.segments]
        elif all(seg.get("speaker") for seg in transcript.segments):
            # NUM-868: transcript-ingested call — no audio exists, the
            # speaker labels arrived with the transcript. Nothing to
            # diarize; enter the stack at L2 with the labels as-is.
            diarized = list(transcript.segments)
        else:
            logger.warning(
                "run_v2_shadow: call %s has no recording_url and unlabeled "
                "segments; skipping", call_id,
            )
            return

        transcript.segments = diarized
        flag_modified(transcript, "segments")

        metrics_payload = compute_metrics(diarized)

        coaching_row = (
            db.query(CoachingResultModel)
            .filter(CoachingResultModel.call_id == call_id)
            .first()
        )
        if coaching_row is None:
            logger.info(
                "run_v2_shadow: no coaching_results row for call %s yet; "
                "skipping metrics persistence (v1 has not committed)",
                call_id,
            )
            db.commit()
            return

        coaching_row.metrics = metrics_payload
        flag_modified(coaching_row, "metrics")

        # Phase 1 (NUM-338): extract event timeline. LLM call — isolate so
        # an extractor failure does not lose the deterministic metrics we
        # just computed.
        try:
            extracted = await extract_events(diarized, call_type=call.call_type)
            coaching_row.event_timeline = build_event_timeline(extracted)
            flag_modified(coaching_row, "event_timeline")
        except Exception:
            logger.exception(
                "run_v2_shadow: event extraction failed for call %s; "
                "metrics persisted, event_timeline left null",
                call_id,
            )

        # Phase 1.5 (NUM-848): derived detections — deterministic, no LLM.
        # Runs immediately after Phase 1 so findings can inform Phase 2 if needed.
        if coaching_row.event_timeline:
            try:
                findings = run_derived_detections(coaching_row.event_timeline)
                coaching_row.derived_findings = findings
                flag_modified(coaching_row, "derived_findings")
            except Exception:
                logger.exception(
                    "run_v2_shadow: derived detections failed for call %s; "
                    "event_timeline persisted, derived_findings left null",
                    call_id,
                )

        # Phase 2 (NUM-339): rubric scoring. Depends on Phase 1's timeline;
        # if the extractor failed above we skip rather than rate against a
        # null timeline. Isolated so a rater failure does not roll back the
        # metrics/timeline we already persisted.
        #
        # In shadow mode the row was authored by v1 — DO NOT overwrite the
        # legacy numeric score columns or v1's user-visible scores change.
        # We write the full rubric output (including derived `scores`) to
        # `coaching_results.rubrics` JSONB so v1 vs v2 can be compared
        # side-by-side. When v2 flips to the primary pipeline (Phase 5+),
        # the score-column backfill happens in `analyze_call`.
        if coaching_row.event_timeline:
            # NUM-431: resolve the rubric template for this call. Per-call
            # override beats workspace default; if neither is set we use
            # `generic_discovery` so newly-uploaded calls in workspaces
            # that pre-date the column are still rated against a sane
            # rubric.
            workspace = (
                db.query(Workspace).filter(Workspace.id == call.workspace_id).first()
            )
            template_id = (
                call.rubric_template_id
                or (workspace.default_rubric_template_id if workspace else None)
                or DEFAULT_TEMPLATE_ID
            )
            try:
                rubric_output = await rate_rubric(
                    call_type=call.call_type,
                    event_timeline=coaching_row.event_timeline,
                    template_id=template_id,
                )
                coaching_row.rubrics = rubric_output
                flag_modified(coaching_row, "rubrics")
            except Exception:
                logger.exception(
                    "run_v2_shadow: rubric rating failed for call %s; "
                    "metrics + event_timeline persisted, rubrics left null",
                    call_id,
                )

        # Phase 3 (NUM-340): adversarial critic. Asymmetric — confirms or
        # downgrades yes/partial items, never upgrades. Persists the
        # post-critic rubric back to `rubrics` (so v2's user-visible
        # numbers reflect the final synthesis) and the deltas to
        # `critic_deltas` for QA + drift tracking. Isolated so a critic
        # failure leaves the Phase 2 rubric intact.
        pre_critic_rubrics = coaching_row.rubrics
        if coaching_row.rubrics:
            try:
                deltas = await critique_rubric(
                    rubric_output=coaching_row.rubrics,
                    event_timeline=coaching_row.event_timeline,
                )
                synthesized = apply_critic(coaching_row.rubrics, deltas)
                coaching_row.rubrics = synthesized
                coaching_row.critic_deltas = deltas
                flag_modified(coaching_row, "rubrics")
                flag_modified(coaching_row, "critic_deltas")
            except Exception:
                logger.exception(
                    "run_v2_shadow: critic pass failed for call %s; "
                    "Phase 2 rubrics persisted, critic_deltas left null",
                    call_id,
                )

        # Phase 3.5 (NUM-850): score audit ledger. Pure function of the
        # artifacts above — built even when the critic failed (critic
        # blocks are then null) so every scored call has an inspectable
        # decision trail. Isolated so a ledger bug never rolls back the
        # rubric/critic state we just persisted.
        if pre_critic_rubrics:
            try:
                coaching_row.score_audit_ledger = build_audit_ledger(
                    rater_output=pre_critic_rubrics,
                    critic_deltas=coaching_row.critic_deltas,
                    final_output=coaching_row.rubrics,
                )
                flag_modified(coaching_row, "score_audit_ledger")
            except Exception:
                logger.exception(
                    "run_v2_shadow: audit ledger build failed for call %s; "
                    "rubrics + critic_deltas persisted, ledger left null",
                    call_id,
                )

        # Phase 4 (NUM-852): calibration — percentile mapping, praise budget,
        # uncertainty labels. Pure function; runs after the critic so it sees
        # the final post-critic scores. Stores calibration envelope as
        # rubrics["calibration"] so it travels with the rubric payload.
        if coaching_row.rubrics:
            try:
                n_team = (
                    db.query(CoachingResultModel)
                    .filter(
                        CoachingResultModel.workspace_id == call.workspace_id,
                        CoachingResultModel.rubrics.isnot(None),
                    )
                    .count()
                )
                cal = build_calibration(coaching_row.rubrics, n_team_calls=n_team)
                coaching_row.rubrics = {**coaching_row.rubrics, "calibration": cal}
                flag_modified(coaching_row, "rubrics")
            except Exception:
                logger.exception(
                    "run_v2_shadow: calibration failed for call %s; "
                    "post-critic rubrics persisted, calibration left absent",
                    call_id,
                )

        # L5 (NUM-854): synthesis — ONE priority coaching point with
        # should-have-said replay, ranked remaining findings, praise
        # budget, own-best/team-median baselines. Pure function over the
        # artifacts above plus two aggregate score lists; isolated so a
        # synthesis bug never rolls back the evidence layers.
        if coaching_row.event_timeline or coaching_row.rubrics:
            try:
                from app.repos import coaching as coaching_repo
                from app.services.coaching_v2.synthesis import (
                    build_baselines,
                    build_synthesis,
                )

                team_scores = coaching_repo.list_rubric_overall_scores(
                    call.workspace_id, db
                )
                own_scores = (
                    coaching_repo.list_rep_rubric_overall_scores(
                        call.workspace_id,
                        call.rep_id,
                        db,
                        exclude_call_id=call_id,
                    )
                    if call.rep_id
                    else []
                )
                overall = (
                    (coaching_row.rubrics or {}).get("scores") or {}
                ).get("overall")
                coaching_row.synthesis = build_synthesis(
                    event_timeline=coaching_row.event_timeline,
                    derived_findings=coaching_row.derived_findings,
                    rubric_output=coaching_row.rubrics,
                    baselines=build_baselines(overall, own_scores, team_scores),
                )
                flag_modified(coaching_row, "synthesis")
            except Exception:
                logger.exception(
                    "run_v2_shadow: synthesis failed for call %s; "
                    "evidence layers persisted, synthesis left null",
                    call_id,
                )

        # L6 (NUM-857): deal memory. Deterministic full rebuild over the
        # deal's analyzed timelines — pure logic, no LLM. Isolated so a
        # memory bug never rolls back the per-call artifacts above.
        if call.deal_id and coaching_row.event_timeline:
            try:
                from app.repos import deals as deals_repo

                deals_repo.rebuild_deal_memory(call.workspace_id, call.deal_id, db)
            except Exception:
                logger.exception(
                    "run_v2_shadow: deal memory rebuild failed for call %s "
                    "(deal %s); per-call artifacts persisted, memory left stale",
                    call_id,
                    call.deal_id,
                )

        # C9 (NUM-858/NUM-864): CRM-vs-reality. Two artifacts, each in its
        # own try/except (same isolation pattern as L6 above) so a HubSpot
        # outage, an invalid token, a missing engagement mapping, or an LLM
        # failure never rolls back the per-call artifacts already computed.
        #
        # C9a: CRM snapshot + happy-ears delta. Requires an engagement
        # mapping (calls.crm_engagement_id, stamped at HubSpot ingest) and
        # the L3 timeline to compare against. HubSpot-down / bad-token /
        # no-associated-deal all resolve to deal=None inside the adapter:
        # skip + log, the call's analysis is never failed by CRM trouble.
        if call.crm_engagement_id and coaching_row.event_timeline:
            try:
                from dataclasses import asdict

                from app.services.coaching_v2.crm_delta import compute_happy_ears_delta
                from app.services.hubspot_adapter import fetch_deal_for_engagement

                deal = await fetch_deal_for_engagement(call.crm_engagement_id)
                if deal is None:
                    logger.info(
                        "run_v2_shadow: no CRM deal resolved for engagement %s "
                        "(call %s); crm_snapshot + happy_ears_delta skipped",
                        call.crm_engagement_id,
                        call_id,
                    )
                else:
                    coaching_row.crm_snapshot = asdict(deal)
                    flag_modified(coaching_row, "crm_snapshot")
                    coaching_row.happy_ears_delta = await compute_happy_ears_delta(
                        deal, coaching_row.event_timeline
                    )
                    flag_modified(coaching_row, "happy_ears_delta")
            except Exception:
                logger.exception(
                    "run_v2_shadow: happy-ears delta failed for call %s "
                    "(engagement %s); per-call artifacts persisted, CRM "
                    "columns left null",
                    call_id,
                    call.crm_engagement_id,
                )

        # C9b: grounded follow-up email — ledger-citation-only draft over
        # the L3 timeline. Independent of the CRM block above: a call with
        # no CRM linkage still gets a grounded draft. Preview-only artifact
        # (NUM-747 email guard); never auto-sent. V1's
        # follow_up_email_subject/body columns are not touched.
        if coaching_row.event_timeline:
            try:
                from app.models.user import User
                from app.services.coaching_v2.grounded_email import draft_grounded_email

                rep = (
                    db.query(User).filter(User.id == call.rep_id).first()
                    if call.rep_id
                    else None
                )
                coaching_row.grounded_follow_up_email = await draft_grounded_email(
                    coaching_row.event_timeline,
                    call_type=call.call_type,
                    rep_name=rep.name if rep else None,
                )
                flag_modified(coaching_row, "grounded_follow_up_email")
            except Exception:
                logger.exception(
                    "run_v2_shadow: grounded email draft failed for call %s; "
                    "per-call artifacts persisted, grounded_follow_up_email "
                    "left null",
                    call_id,
                )

        db.commit()
        logger.info(
            "run_v2_shadow: persisted metrics + event_timeline + rubrics + "
            "critic + audit ledger + calibration + synthesis + C9 for call %s",
            call_id,
        )
