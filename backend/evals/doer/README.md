# NUM-1443 — Doer v1 extraction eval (action items + decisions)

Merge gate for the Doer v1 build (`app.services.meeting_doer.extract_doer_objects`):
**no-eval-no-flag-on**. The DB tables + read surfaces ship regardless, but
`DOER_EXTRACTION_ENABLED` stays OFF for open-signup users until this scorecard is
green. Same shape and EU-box discipline as the NUM-1367 chat gate.

## The bar (published BEFORE first measurement — CTO signs the final values)

| Metric | Bar | Definition |
|---|---|---|
| Action item precision | >= 0.80 | matched predicted action items / all predicted action items |
| Action item recall | >= 0.70 | matched predicted action items / all gold action items |
| Decision precision | >= 0.75 | matched predicted decisions / all predicted decisions |
| Owner-attribution accuracy | reported | correct owner on matched items / matched items with a gold owner (NOT gated in v1) |

A **null gated metric fails** (missing run records, a 0/0 denominator): "no data"
is never green (`scoring.gate_failures`). If any gate fails, report the gap to
the CTO — the pre-agreed escalation options are a bigger EU model or the Mistral
EU API, exactly as for the chat gate. Never silently flip the flag.

## Corpus + gold

* **Corpus:** the committed 15-meeting fixture corpus the NUM-1367 chat gate
  uses (`evals/chat/corpus/*.json`), reused verbatim (`corpus.load_corpus`) so
  the two gates never drift onto different transcripts. Each fixture carries a
  `full_text` transcript; `corpus.full_text_to_segments` reconstructs the
  diarized `segments` the extractor consumes. The extractor runs over each
  meeting on the EU box (Ministral on model-box), producing
  `{action_items, decisions}` per meeting. (These fixtures are the reproducible,
  in-repo derivative of the staging corpus — a live 58-meeting DB pull is not
  committable and would make the gate non-replayable.)
* **Gold:** hand-label the action items + decisions on a **10-meeting subset**.
  Owner: this ticket, paired with the ICP Intern for labeling capacity (per the
  ticket). Copy `gold/cases.template.json` to `gold/cases.json` and fill it,
  keyed by the corpus `meeting_id`s. Until it exists, `score`/`gate` fail closed
  (`load_gold` raises — "no data" is never green).

### Labeling protocol (keep it faithful, not generous)

1. Read the meeting's diarized transcript.
2. An **action item** is a concrete task someone owns or agreed to do. Not a
   topic, not a hypothetical ("we could…"), not a question. Phrase the `title`
   as a short imperative. Set `owner_speaker` to the neutral acoustic label
   ("Speaker 2") only when the transcript actually assigns it; omit otherwise.
   Add `due_date` copied as said only if a due-date is stated.
3. A **decision** is a resolution the participants reached ("we will…", "let's
   go with…"), not a proposal still under discussion.
4. For every item, paste an exact `verbatim_quote` substring from the transcript
   that grounds it. If you can't ground it, it isn't a gold item.
5. Two labelers per meeting where capacity allows; reconcile disagreements
   before scoring. Log reconciliation notes alongside the run.

## Matching + scoring (deterministic layer, replayable in CI)

`scoring.py` matches a predicted item to a gold item greedily 1:1 by content-token
overlap of their titles (cross-language stopwords stripped, threshold 0.5), so N
predictions collapsing onto one gold correctly count as 1 TP + (N-1) FP. This
deterministic layer is the ONLY input to the gate and is byte-reproducible
offline. The cross-family LLM judge (`judge.py`, Anthropic off-box) adjudicates
the near-misses `scoring.near_misses` flags as unmatched; a human spot-checks the
judge's disagreements. The judge's verdicts are RECORDED alongside the scorecard
but never folded into the gated numbers — three layers, same as the chat gate,
with the deterministic floor kept replayable.

## Run steps (fast-follow once gold is labeled)

The extractor is the SAME sovereign, Ministral-first path as `summarize_meeting`.
Collect runs the real `extract_doer_objects` inside the numi-api image on the box
(no DB — pure LLM). All commands run from `cc-intelligence/backend`:

1. **Collect** — dispatch `.github/workflows/num1443-doer-eval.yml` (self-hosted
   `vexa-box` runner, Ministral at `192.0.2.10:8080`). Download the artifact and
   commit `evals/doer/runs/box-direct/`. Equivalent manual command on the box:
   `python -m evals.doer.runner run --target box-direct --base-url http://192.0.2.10:8080/v1`.
2. **Judge** (advisory, off-box, needs `CLAUDE_API_KEY` + `anthropic`):
   `python -m evals.doer.runner judge --target box-direct` → commit `runs/box-direct-judge/`.
3. **Score** (deterministic, offline): `python -m evals.doer.runner score --target box-direct`
   → `runs/box-direct/scorecard.{json,md}`. CI replays with `score --target box-direct --check`.
4. **Gate**: `python -m evals.doer.runner gate --target box-direct` (non-zero exit on any
   failed OR null metric). Post the scorecard on NUM-1443; green iff all three
   bars clear. Then, and only then, flip `DOER_EXTRACTION_ENABLED` for open-signup users.

## Failure modes the gate defends (named in the PR)

* **Model regression** — a weaker box model drops recall/precision below bar; the
  gate catches it before the flag flips.
* **Empty / low-signal meeting** — a social or near-silent call must yield an
  empty extraction, never a hallucinated action. `extract_doer_objects` returns
  empty lists and the pipeline persists none (unit-tested); score such meetings
  as precision-preserving (0 predicted, 0 gold → no FP).
* **Attribution error** — owner is best-effort. It is REPORTED, not gated, and
  surfaced in-product as best-effort (never asserted), so a wrong "Speaker 2 →
  Ruben" mapping is a soft miss, not a hard failure.
