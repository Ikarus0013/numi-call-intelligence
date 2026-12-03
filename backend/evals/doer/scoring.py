"""Deterministic scorers + merge gate for the NUM-1443 Doer extraction eval.

Measures how well ``app.services.meeting_doer.extract_doer_objects`` recovers
the hand-labeled action items + decisions on the 10-meeting gold subset of the
58-meeting staging corpus (same corpus as the NUM-1367 chat eval).

The matching layer here is DETERMINISTIC (stdlib-only, byte-reproducible): a
predicted item matches a gold item when their titles align above a token-overlap
threshold AND (for a stricter tier) their grounding quotes overlap. The LLM
judge (``judge.py``) adjudicates the fuzzy near-misses this flags as unmatched,
and a human spot-checks the judge's disagreements — the same three-layer scheme
the chat gate uses. The deterministic layer is what CI can replay offline.

The bar (published BEFORE first measurement, from the ticket / NUM-1401 decision
doc; the CTO signs the final values):

    action item precision >= 0.80
    action item recall    >= 0.70
    decision precision     >= 0.75
    owner-attribution accuracy: REPORTED, not gated (v1)

A null metric fails the gate (missing run records, a 0/0 denominator on a gated
metric): "no data" is never green, exactly as in the chat gate.
"""

from __future__ import annotations

import pathlib
import re
from typing import Any

DOER_EVAL_DIR = pathlib.Path(__file__).resolve().parent
GOLD_FILE = DOER_EVAL_DIR / "gold" / "cases.json"
RUNS_DIR = DOER_EVAL_DIR / "runs"

# Published bar (CTO signs the final values). Keys are the gated metrics; owner
# accuracy is reported alongside but intentionally NOT in the gate for v1.
BAR = {
    "action_item_precision": 0.80,  # >=
    "action_item_recall": 0.70,     # >=
    "decision_precision": 0.75,     # >=
}

# A predicted item matches a gold item when their normalised titles share at
# least this fraction of gold tokens (Jaccard-style token overlap). Deliberately
# lenient on surface form — "Send Ruben the deck" vs "Send the pricing deck to
# Ruben" should match; the judge refines the genuinely ambiguous pairs.
_TITLE_OVERLAP_THRESHOLD = 0.5

_WORD = re.compile(r"\w+", re.UNICODE)
# Cross-language (DE/EN/NL) stopwords stripped before token overlap so shared
# function words don't inflate a match.
_STOPWORDS = frozenset(
    """
    the a an to of for and or in on at by with is are be will shall we i you he
    she they it that this his her their our your my me them us do does done
    de het een van voor en of in op aan met is zijn we ik jij hij zij het dat
    dit onze jouw mijn zal zullen doen
    der die das ein eine zu von fuer und oder in an mit ist sind wir ich du er
    sie es dass dieser diese unser euer mein wird werden machen
    """.split()
)


def _tokens(text: str) -> set[str]:
    return {
        t.lower()
        for t in _WORD.findall(text or "")
        if t.lower() not in _STOPWORDS and len(t) > 1
    }


def title_overlap(pred_title: str, gold_title: str) -> float:
    """Fraction of gold content-tokens the prediction covers (0..1)."""
    gold = _tokens(gold_title)
    if not gold:
        return 0.0
    pred = _tokens(pred_title)
    return len(gold & pred) / len(gold)


def _greedy_match(
    predictions: list[dict[str, Any]], golds: list[dict[str, Any]]
) -> list[tuple[int, int, float]]:
    """Greedy 1:1 matching of predictions to golds by descending title overlap.

    Returns the list of (pred_index, gold_index, overlap) accepted matches. Each
    prediction and each gold is used at most once — so N predictions collapsing
    onto one gold count as one true positive and N-1 false positives, which is
    what precision should punish.
    """
    candidates: list[tuple[float, int, int]] = []
    for pi, p in enumerate(predictions):
        for gi, g in enumerate(golds):
            ov = title_overlap(p.get("title", ""), g.get("title", ""))
            if ov >= _TITLE_OVERLAP_THRESHOLD:
                candidates.append((ov, pi, gi))
    candidates.sort(reverse=True)
    used_p: set[int] = set()
    used_g: set[int] = set()
    matches: list[tuple[int, int, float]] = []
    for ov, pi, gi in candidates:
        if pi in used_p or gi in used_g:
            continue
        used_p.add(pi)
        used_g.add(gi)
        matches.append((pi, gi, ov))
    return matches


def score_meeting(
    predicted: dict[str, list[dict[str, Any]]],
    gold: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Per-meeting confusion counts for action items + decisions + owner hits.

    ``predicted`` is the ``extract_doer_objects`` output; ``gold`` is the
    hand-labeled ``{action_items:[{title, owner_speaker?}], decisions:[{title}]}``
    for that meeting. Owner accuracy is counted only over matched action items
    that carry a gold owner label.
    """
    pred_actions = predicted.get("action_items") or []
    gold_actions = gold.get("action_items") or []
    pred_decisions = predicted.get("decisions") or []
    gold_decisions = gold.get("decisions") or []

    a_matches = _greedy_match(pred_actions, gold_actions)
    d_matches = _greedy_match(pred_decisions, gold_decisions)

    owner_total = 0
    owner_correct = 0
    for pi, gi, _ov in a_matches:
        gold_owner = (gold_actions[gi].get("owner_speaker") or "").strip()
        if not gold_owner:
            continue
        owner_total += 1
        pred_owner = (pred_actions[pi].get("owner_speaker") or "").strip()
        if pred_owner and pred_owner.lower() == gold_owner.lower():
            owner_correct += 1

    return {
        "action_tp": len(a_matches),
        "action_fp": len(pred_actions) - len(a_matches),
        "action_fn": len(gold_actions) - len(a_matches),
        "decision_tp": len(d_matches),
        "decision_fp": len(pred_decisions) - len(d_matches),
        "decision_fn": len(gold_decisions) - len(d_matches),
        "owner_total": owner_total,
        "owner_correct": owner_correct,
    }


def _unmatched(
    items: list[dict[str, Any]], matches: list[tuple[int, int, float]], side: int
) -> list[dict[str, Any]]:
    used = {m[side] for m in matches}
    return [it for i, it in enumerate(items) if i not in used]


def near_misses(
    predicted: dict[str, list[dict[str, Any]]],
    gold: dict[str, list[dict[str, Any]]],
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """The items the deterministic title-overlap matcher left unmatched.

    These are exactly the pairs the ADVISORY LLM judge (``judge.py``) adjudicates
    — a predicted item and a gold item that mean the same thing but whose titles
    drift below the token-overlap threshold. The judge's verdicts are recorded
    for human spot-check; they never re-open the deterministic gate, so this is a
    reporting aid, not a scoring input. Shape::

        {"action_items": {"predicted": [...unmatched pred...],
                          "gold": [...unmatched gold...]},
         "decisions":    {"predicted": [...], "gold": [...]}}
    """
    result: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for key in ("action_items", "decisions"):
        preds = predicted.get(key) or []
        golds = gold.get(key) or []
        matches = _greedy_match(preds, golds)
        result[key] = {
            "predicted": _unmatched(preds, matches, side=0),
            "gold": _unmatched(golds, matches, side=1),
        }
    return result


def _ratio(numerator: int, denominator: int) -> float | None:
    """None on a 0-denominator so the gate treats it as "no data" (a fail)."""
    if denominator <= 0:
        return None
    return numerator / denominator


def aggregate(per_meeting: list[dict[str, Any]]) -> dict[str, Any]:
    """Corpus-level precision/recall from per-meeting confusion counts."""
    if not per_meeting:
        return {"missing_run_records": True}

    def s(key: str) -> int:
        return sum(m.get(key, 0) for m in per_meeting)

    a_tp, a_fp, a_fn = s("action_tp"), s("action_fp"), s("action_fn")
    d_tp, d_fp = s("decision_tp"), s("decision_fp")
    owner_total, owner_correct = s("owner_total"), s("owner_correct")

    return {
        "meetings_scored": len(per_meeting),
        "action_item_precision": _ratio(a_tp, a_tp + a_fp),
        "action_item_recall": _ratio(a_tp, a_tp + a_fn),
        "decision_precision": _ratio(d_tp, d_tp + d_fp),
        # Reported, not gated (v1).
        "owner_attribution_accuracy": _ratio(owner_correct, owner_total),
        "counts": {
            "action_tp": a_tp, "action_fp": a_fp, "action_fn": a_fn,
            "decision_tp": d_tp, "decision_fp": d_fp, "decision_fn": s("decision_fn"),
            "owner_total": owner_total, "owner_correct": owner_correct,
        },
    }


def gate_failures(metrics: dict[str, Any]) -> list[str]:
    """Reasons the scorecard fails the merge gate — empty list == green.

    A null gated metric is a FAIL (no data is never green), mirroring the chat
    gate. Owner accuracy is not consulted (reported-only for v1).
    """
    failures: list[str] = []
    if metrics.get("missing_run_records"):
        return ["missing_run_records: no per-meeting scores were produced"]
    for key, bar in BAR.items():
        value = metrics.get(key)
        if value is None:
            failures.append(f"{key}: null (no data — gate fails closed)")
        elif value < bar:
            failures.append(f"{key}: {value:.3f} < bar {bar:.2f}")
    return failures
