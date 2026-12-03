"""Verdict + the markdown report that gets posted to NUM-1699.

Gate philosophy
---------------
This gate must fail closed. The whole reason NUM-1701 exists is that the
previously-specified gate could not run, and a gate that cannot run must never
read as a pass. So "insufficient evidence" is a FAIL here, not an abstain:
no paired meetings, an empty corpus, or a blindness leak all block.

Thresholds and why these numbers
--------------------------------
`MAX_REGRESSION = 0.05` on the mean per-dimension delta. The rubric is a 0-1
scale from an LLM judge, so sub-0.05 movement on a dozen paired meetings is
within judge noise and calling it a regression would make the gate
unpassable-by-luck. Anything larger on a *paired* comparison of identical
weights is a hosting difference, which is the thing being gated.

`MAX_WORST_REGRESSION = 0.25` catches the shape the mean hides: eleven meetings
identical and one catastrophically broken (a context overflow, a truncated
window) averages to a comfortable -0.02. A single meeting that falls apart is a
real defect, so the worst single-meeting delta is bounded too.

`MIN_OK_RATE = 0.9` and the ok-rate comparison are the structured-output gate.
Arm B must actually return schema-valid JSON; `response_format=json_schema` is
grammar-*enforced* by llama.cpp on arm A and merely *supported* by the vendor
on arm B, and NUM-1068 already found this model needs the grammar path because
it does not reliably emit tool calls. A drop in parse rate is the single most
likely way this cutover breaks, and it would show up as failed summaries in
production, not as lower scores.

RAG: `MIN_IN_SPACE_JACCARD = 0.5` on a corpus this small is a weak-but-real
signal and is reported with its n and its random baseline rather than trusted
blind. The cross-space probe is NOT a pass/fail input — it is a check on a
claim in the parent PR, and it is reported as a finding either way.
"""

from __future__ import annotations

import json
from typing import Any

MAX_REGRESSION = 0.05
MAX_WORST_REGRESSION = 0.25
MIN_OK_RATE = 0.9
MAX_OK_RATE_DROP = 0.05
MIN_PAIRED_MEETINGS = 5
MIN_IN_SPACE_JACCARD = 0.5
# Overlap at or below this multiple of the random baseline is indistinguishable
# from chance.
CHANCE_MULTIPLE = 1.5
# One arm proposing this many times more ungrounded items than the other is a
# behavioural difference worth reading, even though the grounding filter removes
# them and the scores therefore do not move. Advisory, not blocking: what the
# filter catches never reaches a user, so it is not a quality regression — it is
# a signal about how much the two hostings are inventing underneath. Paired with
# an absolute floor so a 2-vs-0 on a tiny corpus does not raise a line.
UNGROUNDED_RATIO = 1.5
UNGROUNDED_MIN_DELTA = 10


def verdict_lines(
    summary: dict[str, Any] | None,
    rag: dict[str, Any] | None,
    *,
    rag_gates: bool = True,
) -> tuple[bool, list[str], list[str]]:
    """Return `(passed, blocking, advisory)`.

    `blocking` lines fail the gate. `advisory` lines are findings that do not
    block but must be read before the teardown — notably the cross-space probe.

    `rag_gates=False` routes every retrieval line to advisory. That is correct
    only while no embeddings vendor swap is in flight: NUM-1698 settled on
    keeping bge-m3 self-hosted, so there is no second embedding space to be in
    parity with and a retrieval failure on `mistral-embed` cannot block a
    summaries-only cutover. The probe still runs and still reports — it is the
    pre-built evidence for any future ops-driven embeddings move — it just
    stops gating a cutover it is no longer about. The summary half always
    gates; this flag can never make a summary regression pass.
    """
    blocking: list[str] = []
    advisory: list[str] = []

    def rag_line(text: str) -> None:
        (blocking if rag_gates else advisory).append(
            text if rag_gates else f"[not gating: embeddings out of scope] {text}"
        )

    if summary is None:
        blocking.append("summary A/B did not run — no evidence, gate fails closed")
    else:
        arms = summary["arms"]
        a_name, b_name = arms["a"]["name"], arms["b"]["name"]

        if summary.get("blindness_leaks"):
            for leak in summary["blindness_leaks"]:
                blocking.append(f"blindness leak: {leak}")

        paired = summary.get("meetings_paired", 0)
        if paired < MIN_PAIRED_MEETINGS:
            blocking.append(
                f"only {paired} paired meeting(s) scored (need >= "
                f"{MIN_PAIRED_MEETINGS}) — insufficient evidence"
            )

        ok_a = summary["ok_rate"].get(a_name, 0.0)
        ok_b = summary["ok_rate"].get(b_name, 0.0)
        if ok_b < MIN_OK_RATE:
            blocking.append(
                f"arm B produced a valid summary on only {ok_b:.0%} of meetings "
                f"(floor {MIN_OK_RATE:.0%}) — structured-output/transport defect"
            )
        if ok_b < ok_a - MAX_OK_RATE_DROP:
            blocking.append(
                f"arm B success rate {ok_b:.0%} is below arm A's {ok_a:.0%} by "
                f"more than {MAX_OK_RATE_DROP:.0%} — hosting regression"
            )

        for dim, row in (summary.get("per_dimension") or {}).items():
            if row["delta_mean"] < -MAX_REGRESSION:
                blocking.append(
                    f"{dim}: mean delta {row['delta_mean']:+.3f} "
                    f"(A={row['arm_a_mean']:.3f} -> B={row['arm_b_mean']:.3f}, "
                    f"n={row['n_paired']}) exceeds the {MAX_REGRESSION} "
                    f"regression tolerance"
                )
            if row["delta_worst"] < -MAX_WORST_REGRESSION:
                line = (
                    f"{dim}: worst single-meeting delta "
                    f"{row['delta_worst']:+.3f} exceeds "
                    f"{MAX_WORST_REGRESSION} — one meeting broke badly even "
                    f"though the mean looks acceptable"
                )
                # Name it. A bound that fires on an anonymous meeting cannot be
                # acted on: there is no way to tell a real regression from a
                # dimension scored on a meeting that does not contain it.
                if row.get("delta_worst_fixture"):
                    line += f" [{row['delta_worst_fixture']}]"
                if row.get("delta_worst_undefined"):
                    line += (
                        f"; NOTE: {dim} is UNDEFINED on that meeting (see the "
                        f"per-meeting table) — the judge scored an absence, so "
                        f"this is an artifact of the rubric, not a measured "
                        f"hosting regression. Over the meetings where {dim} is "
                        f"defined (n={row.get('n_defined')}), worst is "
                        f"{row.get('delta_worst_defined')} and mean is "
                        f"{row.get('delta_mean_defined')}. Still blocking: "
                        f"waiving it is a human call, not this gate's"
                    )
                blocking.append(line)
            # Absolute floor is advisory in a comparative gate: if arm A is
            # already under the NUM-1062 floor, that is a pre-existing quality
            # problem for the gold-set gate, not a reason to block a cutover
            # that changes nothing about it.
            if row["arm_b_mean"] < row["floor"]:
                advisory.append(
                    f"{dim}: arm B mean {row['arm_b_mean']:.3f} is below the "
                    f"NUM-1062 floor {row['floor']:.2f} (arm A: "
                    f"{row['arm_a_mean']:.3f}) — absolute quality is a gold-set "
                    f"question, tracked separately"
                )

        # The scores cannot show this, which is exactly why it needs a line.
        # `dropped_ungrounded` counts items an arm proposed that are not
        # verbatim-grounded in the transcript, so the filter removes them
        # before the judge ever sees them. An arm inventing twice as much
        # therefore scores identically while leaning twice as hard on the
        # filter — and `_drop_ungrounded_items` is a heuristic, not a proof.
        dropped = summary.get("ungrounded_items_dropped") or {}
        d_a, d_b = dropped.get(a_name, 0), dropped.get(b_name, 0)
        hi, lo = (d_b, d_a) if d_b >= d_a else (d_a, d_b)
        hi_name, lo_name = (b_name, a_name) if d_b >= d_a else (a_name, b_name)
        if hi - lo >= UNGROUNDED_MIN_DELTA and hi >= max(lo, 1) * UNGROUNDED_RATIO:
            advisory.append(
                f"grounding asymmetry: {hi_name} proposed {hi} ungrounded "
                f"items vs {lo_name}'s {lo} over the same {paired} meetings "
                f"({hi / max(lo, 1):.1f}x). The filter removed all of them, so "
                f"this does not move any score and does not block — but it is "
                f"a real behavioural difference between the two hostings, and "
                f"it means the higher arm depends more on a heuristic filter. "
                f"Read it before the cutover."
            )

        for name, errs in (summary.get("errors") or {}).items():
            for err in errs:
                advisory.append(f"{name} error observed: {err}")

    if rag is None:
        rag_line("RAG parity did not run — no evidence, gate fails closed")
    else:
        for note in rag.get("notes") or []:
            rag_line(f"RAG: {note}")
        if not rag.get("corpus_n"):
            rag_line("RAG: empty corpus — retrieval parity unmeasurable")
        else:
            in_space = rag.get("in_space") or {}
            jac = in_space.get("mean_jaccard")
            if jac is None:
                rag_line("RAG: no in-space overlap computed")
            elif jac < MIN_IN_SPACE_JACCARD:
                rag_line(
                    f"RAG in-space top-{rag['top_k']} Jaccard {jac:.2f} < "
                    f"{MIN_IN_SPACE_JACCARD} on n={rag['corpus_n']} docs — "
                    f"mistral-embed ranks the German corpus materially "
                    f"differently from bge-m3"
                )

            cross = rag.get("cross_space") or {}
            cross_overlap = cross.get("mean_overlap_at_k")
            baseline = rag.get("random_baseline_overlap") or 0.0
            if cross_overlap is not None:
                if cross_overlap <= baseline * CHANCE_MULTIPLE:
                    advisory.append(
                        f"CROSS-SPACE FINDING: querying with mistral-embed "
                        f"against stored bge-m3 vectors overlaps the correct "
                        f"ranking {cross_overlap:.2f}/{rag['top_k']}, vs a "
                        f"random baseline of {baseline:.2f} — indistinguishable "
                        f"from chance. A REINDEX IS MANDATORY at cutover; "
                        f"NUM-1699's 'same width, so no reindex' is unsafe. "
                        f"Retrieval would degrade silently with no error and a "
                        f"green /healthz/model-vendors."
                    )
                else:
                    advisory.append(
                        f"cross-space overlap {cross_overlap:.2f}/{rag['top_k']} "
                        f"(random baseline {baseline:.2f}) — above chance, but "
                        f"reindex still indicated; the spaces are not aligned."
                    )

    return (not blocking), blocking, advisory


def _per_meeting_section(summary: dict[str, Any]) -> list[str]:
    """Per-meeting scores table. Scores and transcript shape only, no text.

    This is what makes a tripped worst-case bound actionable: the offending
    meeting is named, and the columns next to it (speakers, action items)
    answer whether the dimension was defined on that meeting at all.
    """
    rows = summary.get("per_meeting") or []
    if not rows:
        return []
    out = ["## Per-meeting detail (scores only)", ""]
    out.append(
        "| meeting | lang | spk | segs | pooled AI | judged AI (A/B) | "
        "faith Δ | extr Δ | attr Δ | lang Δ | undefined |"
    )
    out.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    names = [summary["arms"]["a"]["name"], summary["arms"]["b"]["name"]]
    for row in rows:
        dims = row.get("dimensions") or {}

        def delta(dim: str) -> str:
            cell = dims.get(dim)
            if not cell:
                return "–"
            mark = "!" if dim in (row.get("undefined_dimensions") or []) else ""
            return f"{cell['delta']:+.2f}{mark}"

        judged = row.get("judged_items") or {}
        ai = "/".join(
            str((judged.get(n) or {}).get("action_items", "–")) for n in names
        )
        out.append(
            f"| `{row['fixture_id']}` | {row.get('language', '?')} | "
            f"{row.get('n_speakers', '?')} | {row.get('n_segments', '?')} | "
            f"{row.get('pooled_action_items', '?')} | {ai} | "
            f"{delta('faithfulness')} | {delta('extraction')} | "
            f"{delta('attribution')} | {delta('language_quality')} | "
            f"{', '.join(row.get('undefined_dimensions') or []) or '—'} |"
        )
    out.append("")
    out.append(
        "`!` marks a delta on a dimension that is **undefined** for that "
        "meeting. `attribution` scores action-items pinned to the right "
        "speaker, so it needs at least one action item in both arms and at "
        "least two speakers; without those the judge is scoring an absence and "
        "the number is noise. Undefined cells are still included in every "
        "threshold above — they are flagged, not excluded."
    )
    out.append("")
    return out


def build_report(
    summary: dict[str, Any] | None,
    rag: dict[str, Any] | None,
    *,
    include_samples: bool = False,
    raw: dict[str, Any] | None = None,
    rag_gates: bool = True,
) -> str:
    """Markdown report for NUM-1699.

    `include_samples` is off by default: the samples are summaries of real
    customer meetings, and this report gets pasted into an issue thread.
    """
    passed, blocking, advisory = verdict_lines(summary, rag, rag_gates=rag_gates)
    out: list[str] = []
    out.append("# NUM-1701 hosting-parity gate — Ministral box vs La Plateforme")
    out.append("")
    out.append(f"**Verdict: {'PASS' if passed else 'FAIL'}**")
    out.append("")

    if summary:
        a, b = summary["arms"]["a"], summary["arms"]["b"]
        out.append(f"- Arm A: `{a['model']}` @ `{a['base_url']}`")
        out.append(f"- Arm B: `{b['model']}` @ `{b['base_url']}`")
        out.append(
            f"- Meetings: {summary['meetings_paired']} paired / "
            f"{summary['meetings_total']} attempted"
        )
        out.append("")
        out.append("## Summary parity (NUM-1062 rubric, one shared judge)")
        out.append("")
        out.append("| dimension | arm A | arm B | delta | worst | n | NUM-1062 floor |")
        out.append("| --- | --- | --- | --- | --- | --- | --- |")
        for dim, row in (summary.get("per_dimension") or {}).items():
            out.append(
                f"| {dim} | {row['arm_a_mean']:.3f} | {row['arm_b_mean']:.3f} | "
                f"{row['delta_mean']:+.3f} | {row['delta_worst']:+.3f} | "
                f"{row['n_paired']} | {row['floor']:.2f} |"
            )
        out.append("")
        out.append("| arm | valid summaries | median latency | ungrounded items dropped |")
        out.append("| --- | --- | --- | --- |")
        for name in (a["name"], b["name"]):
            lat = summary["median_latency_s"].get(name)
            out.append(
                f"| {name} | {summary['ok_rate'].get(name, 0):.0%} | "
                f"{(f'{lat:.1f}s' if lat is not None else 'n/a')} | "
                f"{summary['ungrounded_items_dropped'].get(name, 0)} |"
            )
        out.append("")
        out.append(
            "`delta` is the mean of per-meeting (B - A), so meeting difficulty "
            "cancels. `extraction` is recall against the pooled union of both "
            "arms' verbatim-grounded extractions, not a gold set — it detects "
            "regression, it does not certify absolute quality."
        )
        out.append("")
        out.extend(_per_meeting_section(summary))

    if rag:
        out.append("## RAG retrieval parity (German)")
        out.append("")
        out.append(
            f"- Corpus: {rag['corpus_n']} transcripts, {rag['queries_n']} queries, "
            f"top-{rag['top_k']}"
        )
        out.append(f"- Dimensions: `{json.dumps(rag['dims'])}`")
        out.append(
            f"- Random-baseline overlap for this n and k: "
            f"**{rag['random_baseline_overlap']}** / {rag['top_k']}"
        )
        if rag.get("embed_max_chars"):
            out.append(
                f"- Input cap (applied to BOTH arms): "
                f"{rag['embed_max_chars']} chars; "
                f"**{rag.get('docs_truncated', 0)}** of {rag['corpus_n']} "
                f"transcripts truncated (longest "
                f"{rag.get('longest_doc_chars', 0)} chars). The scores below "
                f"compare equal inputs; they do not certify the untruncated "
                f"corpus."
            )
        ct = rag.get("client_truncation") or {}
        if ct:
            # NUM-1708: the shipping cap, printed next to the harness cap. If
            # these two numbers ever diverge, the gate is measuring something
            # the cutover will not do.
            out.append(
                f"- Production client cap (`EMBEDDINGS_MAX_INPUT_CHARS`, what "
                f"the cutover actually ships): {ct.get('cap_chars')} chars; "
                f"**{ct.get('inputs_truncated', 0)}** input(s) capped by the "
                f"client itself ({ct.get('chars_dropped', 0)} tail chars "
                f"dropped). This is the number a reindex will reproduce."
            )
        ins = rag.get("in_space") or {}
        out.append(
            f"- In-space (both sides reindexed): Jaccard "
            f"**{ins.get('mean_jaccard')}**, overlap "
            f"{ins.get('mean_overlap_at_k')}/{rag['top_k']}, rank-agreement "
            f"{ins.get('mean_rank_agreement')}, same top-1 "
            f"{ins.get('same_top_1_rate')}"
        )
        cross = rag.get("cross_space") or {}
        out.append(
            f"- Cross-space (flip with NO reindex): overlap "
            f"**{cross.get('mean_overlap_at_k')}**/{rag['top_k']}, Jaccard "
            f"{cross.get('mean_jaccard')}, same top-1 "
            f"{cross.get('same_top_1_rate')} (source: {cross.get('source')})"
        )
        out.append("")

    if blocking:
        out.append("## Blocking")
        out.append("")
        out.extend(f"- {line}" for line in blocking)
        out.append("")
    if advisory:
        out.append("## Findings / advisory (read before teardown)")
        out.append("")
        out.extend(f"- {line}" for line in advisory)
        out.append("")

    out.append("## What this gate does not cover")
    out.append("")
    out.append(
        "- **Absolute summary quality.** No gold set exists; the NUM-1062 "
        "corpus is still an open deliverable. This is a comparative gate only."
    )
    out.append(
        "- **The live end-to-end meeting** (join -> transcribe -> summarize -> "
        "insights). That is a human step and is not automated here."
    )
    out.append(
        "- **Cost.** The EUR 40/mo budget alert and the spend tripwire are "
        "NUM-1699 AC5 and need the Mistral console."
    )

    if include_samples and raw:
        out.append("")
        out.append("## Samples (real customer data — handle accordingly)")
        out.append("")
        out.append("```json")
        out.append(json.dumps(raw, ensure_ascii=False, indent=2)[:20000])
        out.append("```")

    return "\n".join(out) + "\n"
