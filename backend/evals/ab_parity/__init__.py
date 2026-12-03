"""NUM-1701 — Ministral-vs-La-Plateforme hosting-parity harness.

The real eval gate for NUM-1699 (repoint meeting summaries + RAG embeddings at
Mistral La Plateforme so NUM-1700 can destroy `model-box`).

Why this exists instead of the gate NUM-1699 specified
------------------------------------------------------
NUM-1699 said to run "the NUM-1289 Dutch/German quality-benchmark harness ...
no regression on the pilot gold set". Neither half is available:

* `evals/meeting_summary_eval.py` is the right *rubric* (NUM-1062:
  faithfulness / extraction / attribution / language_quality, Claude judge)
  but `evals/meeting_fixtures/` holds only `_example.json`, flagged
  `is_corpus: false` and dropped by `load_fixtures()`. There is no gold set.
* `spikes/num1289-nl-quality-benchmark/` scores ASR/WER against competitors,
  not summary quality, and is itself blocked on Ron for trial signups plus a
  native-NL gold transcript.

A correction to the framing in NUM-1699/NUM-1701: the empty-corpus gate does
**not** pass vacuously. `meeting_summary_eval.run()` returns exit code 2 on an
empty corpus ("No corpus fixtures found"), so `--check` fails closed, not open.
It could never have green-lit the teardown. The problem is narrower but still
blocking: the gate is **unrunnable**, so there is no evidence either way.

How this harness answers the question without a gold set
--------------------------------------------------------
"No regression vs current Ministral output" is a *comparative* claim, so the
comparator is current production output, not absolute truth. Both arms get the
same transcripts, the same prompt, the same schema and the same judge; the only
variable is where the weights are hosted. `ministral-3-8b-25-12` on La
Plateforme is Mistral's hosted build of the same Apache-2.0 2512 weights the box
serves (NUM-1236), so a material per-dimension delta isolates a **hosting**
defect — chat templating, `response_format=json_schema` grammar support,
tokenizer drift, context truncation — which is precisely the risk worth gating
on before the rollback door closes.

Three checks, each with its own verdict:

1. `summary_ab`  — paired per-meeting A/B over the NUM-1062 rubric.
2. `rag_parity`  — top-k retrieval overlap between the bge-m3 and
   `mistral-embed` vector spaces, including the cross-space probe that tests
   NUM-1699's "same width, so no reindex" claim.
3. the live end-to-end meeting, which is a human step, not code (see the doc).

Sequencing constraint (hard)
----------------------------
Check 1 needs both endpoints serving **simultaneously**. The window closes the
moment NUM-1700 destroys the box. Order is: key -> cutover -> A/B -> teardown.
Never teardown -> A/B.

Data handling
-------------
The transcript source is real customer meetings from the staging DB (no new
human labelling, per NUM-1701). Exported transcripts and generated summaries
are therefore customer data: they are written to a run directory that is
git-ignored, and the committed/uploaded report carries **scores only** unless
`--include-samples` is passed explicitly. See `report.py`.
"""

from evals.ab_parity.arms import ARM_A, ARM_B, ArmConfig, arm_from_env, arm_overrides
from evals.ab_parity.rag_parity import RagParityResult, run_rag_parity
from evals.ab_parity.report import build_report, verdict_lines
from evals.ab_parity.summary_ab import SummaryAbResult, run_summary_ab
from evals.ab_parity.transcripts import (
    export_from_db,
    load_transcript_fixtures,
)

__all__ = [
    "ARM_A",
    "ARM_B",
    "ArmConfig",
    "RagParityResult",
    "SummaryAbResult",
    "arm_from_env",
    "arm_overrides",
    "build_report",
    "export_from_db",
    "load_transcript_fixtures",
    "run_rag_parity",
    "run_summary_ab",
    "verdict_lines",
]
