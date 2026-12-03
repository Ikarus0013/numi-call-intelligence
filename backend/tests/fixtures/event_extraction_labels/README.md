# Hand-labels for the Phase 1 event extractor (NUM-344)

Each `<call_id>.json` in this directory is a human-authored ground-truth label set for one call. Together they form the acceptance corpus for `app/services/coaching_v2/event_extraction.py`.

The companion fixture dirs are:

- `tests/fixtures/event_extraction_transcripts/<call_id>.json` — diarized transcript dumped from the DB, the thing you label against.
- `tests/fixtures/event_extraction_runs/<call_id>.json` — the extractor's output for that transcript, the thing being graded.

## Label format

```json
{
  "call_id": "<uuid>",
  "call_type": "discovery",
  "duration_seconds": 1185,
  "labeler": "ron",
  "labeled_at": "2026-05-19",
  "notes": "optional free-text on edge cases or judgement calls",
  "events": [
    {
      "type": "objection",
      "subtype": "price",
      "timestamp_seconds": 234.5,
      "verbatim_quote": "Das ist schon eine Menge Geld."
    }
  ]
}
```

- `type` is required. One of: `question`, `objection`, `claim`, `buying_signal`, `commitment`, `pain_point`, `stakeholder_mention`, `competitor_mention`, `pricing_mention`, or (since NUM-847) `rep_promise`, `timeline_statement`, `budget_mention`, `discount_moment`, `consent_moment`, `sensitive_data_flag`, `feature_request`, `risk_statement`, `meta_statement`.
- `covered_types` (optional, since NUM-847) lists the types this file labeled exhaustively. Predictions of types outside the list are ignored for this call (neither TP nor FP). Files without it default to the legacy 9-type taxonomy above, so pre-NUM-847 labels don't punish new-type extractions. The `synthetic-taxonomy-*` fixtures cover exactly the 9 new types; their transcripts were authored together with their labels, so those labels are exact by construction.
- `subtype` is optional — use the enum that matches the type (`objection_type` for objections, `signal_type` for buying signals, etc., per `app/services/coaching_v2/event_extraction.py`).
- `timestamp_seconds` should be the start of the segment the quote came from. The eval allows ±5s tolerance.
- `verbatim_quote` is copied character-for-character out of the transcript. The eval matches via substring containment or token Jaccard ≥ 0.5, so don't paraphrase.

## Labeling rules (for a consistent corpus)

1. Walk the transcript end to end. For each prospect turn, ask: is this an objection or a buying signal? Label both with the same care.
2. **Objections** = anything the prospect raises as a reason not to move forward (price, timing, authority, fit, status quo, trust, competitor, need). Use the enum nearest to the surface meaning.
3. **Buying signals** = prospect statements that imply intent or evaluation depth (asking about pricing, implementation, timeline, references, legal/security). "Schicken Sie mir was zu" is a soft signal; "Wann können wir anfangen?" is a strong one — label both.
4. **Don't label** rep statements as objections or buying signals — those are claims, questions, or commitments.
5. **Don't grade.** Don't write "this was a weak signal" — the field is extracted, not scored. Just capture what was said.
6. Other event types (`question`, `claim`, `pain_point`, etc.) are optional but encouraged — the eval reports precision/recall for all types, only `objection` and `buying_signal` are acceptance-gated.

## Running the eval

```bash
# from cc-intelligence/backend, inside the docker api container or with the same env:
python scripts/eval_event_extractor.py --eval
```

Exit code 0 = `objection` and `buying_signal` recall both ≥ 85%, 1 = gate fails.

If recall is below the gate, iterate the prompt in `app/services/coaching_v2/event_extraction.py`, then re-run the extractor against the snapshots (`--run`) and re-eval. Record the prompt diff and resulting recall delta on the NUM-344 issue thread.
