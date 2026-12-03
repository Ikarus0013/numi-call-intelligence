# v1 Coaching Regression Fixtures

Frozen inputs/outputs captured against the v1 coaching pipeline as of
NUM-336 (Phase −1). Used by `tests/test_coaching_v1_stable.py` to detect
any drift in v1 behavior while v2 is built alongside.

## Fixture format

One `*.json` file per captured call. Schema:

```jsonc
{
  "name": "human_readable_name",
  "call": {
    "call_type": "cold_call" | "discovery" | "demo" | "follow_up" | "closing" | "other" | null,
    "source": "hubspot" | "manual_upload" | "numi_capture" | "fathom",
    "crm_engagement_id": "..." | null
  },
  "transcript": "full transcript text fed to v1",
  "claude_tool_response": {
    "overall_score": 0,
    "summary": "...",
    "strengths": ["..."],
    "improvements": ["..."],
    "objection_handling_score": 0,
    "discovery_score": 0,
    "issue_tags": ["..."],
    "follow_up_email": { ... },
    "deal_intelligence": { ... },
    "bant_coverage_score": 0,
    "demo_engagement_score": 0
  },
  "expected_persisted": {
    // exact subset of CoachingResultModel columns that v1 must persist
    "overall_score": 0,
    "summary": "...",
    "strengths": ["..."],
    "improvements": ["..."],
    "objection_handling_score": 0,
    "discovery_score": 0,
    "issue_tags": ["..."],
    "follow_up_email_subject": "...",
    "follow_up_email_body": "...",
    "bant_coverage_score": 0,
    "demo_engagement_score": 0,
    "deal_intelligence": { ... },
    "pipeline_version": "v1"
  }
}
```

## Capturing real fixtures

Phase −1 ships with one synthetic fixture (`sample_cold_call.json`) so
the test passes in CI without DB access. Before merging to main, capture
10 real calls against the staging DB using
`scripts/capture_v1_fixtures.py` and commit the resulting JSON files
here.

The capture script:
1. Picks the N most recent calls with completed transcripts.
2. Runs v1's analyze_call against them.
3. Persists the (call metadata + transcript + Claude response +
   resulting `CoachingResultModel` dict) as a fixture file.

Run it against staging — not prod — and never use real prospect names.
