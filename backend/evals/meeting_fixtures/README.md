# Meeting-summary eval corpus (NUM-1064 / NUM-1062 gate)

One JSON per meeting. The runner (`evals/meeting_summary_eval.py`) generates a
sovereign summary for each and LLM-judges it on the NUM-1062 rubric
(faithfulness / extraction / attribution / language_quality), gating on
Fathom-parity for the Dutch (`nl`) set.

## Fixture schema

```jsonc
{
  "fixture_id": "nl-podcast-01",       // unique, becomes the runs/ filename
  "language": "nl",                     // nl | de | en — drives the gate + output language
  "is_corpus": true,                    // false = shape reference, excluded from scoring
  "segments": [                         // diarized Whisper output, neutral Speaker N labels
    {"start": 0.0, "end": 6.0, "speaker": "Speaker 1", "text": "..."}
  ],
  "reference_action_items": ["..."],    // human-labeled ground truth — extraction recall
  "reference_decisions": ["..."]        // human-labeled ground truth
}
```

## Filling the corpus (P1 #1 — separate deliverable)

Ron's source: short excerpts from **EN / DE / NL YouTube podcasts** as a free
meeting proxy (plan §6). Caveat baked into the plan: podcasts use good mics and
less crosstalk than real Teams calls, so WER/quality here is a **ceiling** —
real meetings will be worse. Internal eval only; don't republish transcripts.

Target: **8–12 fixtures, NL-weighted** (Zaandata is NL). Produce `segments` by
running the real pipeline (Whisper → `diarize_segments(..., neutral_speakers=True)`)
so the eval reflects production diarization, then hand-label `reference_*`.

`_example.json` (`is_corpus: false`) is a shape reference only and is not scored.
