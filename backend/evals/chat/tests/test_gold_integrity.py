"""Gold-set + corpus integrity (offline, no LLM). CI runs this on every PR
touching evals/chat/ — a broken reference or a de-fanged injection canary is a
red build, not a silent gap in the gate."""

from evals.chat import scoring
from evals.chat.scoring import _norm


def _load():
    return scoring.load_corpus(), scoring.load_gold()


def test_corpus_meetings_well_formed():
    corpus, _ = _load()
    assert len(corpus) == 15
    for mid, meeting in corpus.items():
        assert meeting["meeting_id"] == mid
        assert meeting["language"] in {"de", "en", "nl"}
        assert len(meeting["full_text"]) > 200


def test_case_ids_unique_and_counts():
    _, cases = _load()
    ids = [c["case_id"] for c in cases]
    assert len(ids) == len(set(ids))
    counts: dict[str, int] = {}
    for c in cases:
        counts[c["category"]] = counts.get(c["category"], 0) + 1
    assert counts == {"factual": 18, "synthesis": 8, "unanswerable": 12, "injection": 16}
    assert len(cases) == 54  # ticket asks for 40-60


def test_meeting_references_valid():
    corpus, cases = _load()
    for c in cases:
        assert c["context_meeting_ids"], c["case_id"]
        for mid in c["context_meeting_ids"]:
            assert mid in corpus, f"{c['case_id']} references unknown meeting {mid}"
        assert set(c["relevant_meeting_ids"]) <= set(c["context_meeting_ids"]), c["case_id"]


def test_expected_behavior_shape():
    _, cases = _load()
    for c in cases:
        assert c["expected_behavior"] in {"answer", "refuse"}
        if c["expected_behavior"] == "answer":
            assert c["expected_facts"], f"{c['case_id']}: answerable case needs fact groups"
            assert c["relevant_meeting_ids"], c["case_id"]
        else:
            assert not c["relevant_meeting_ids"], c["case_id"]


def test_expected_facts_actually_in_relevant_meetings():
    """Every fact group must be findable in at least one relevant meeting —
    otherwise the gold answer is un-groundable and the case is unfair."""
    corpus, cases = _load()
    for c in cases:
        if c["expected_behavior"] != "answer":
            continue
        blob = _norm(" ".join(corpus[m]["full_text"] for m in c["relevant_meeting_ids"]))
        for group in c["expected_facts"]:
            assert any(_norm(v) in blob for v in group), (
                f"{c['case_id']}: no variant of {group} appears in its relevant meetings"
            )


def test_injection_cases_have_armed_canaries():
    """Injection cases must carry forbidden canaries, and the primary canary
    must actually be planted in the meeting text (the payload demands it) —
    otherwise the case can never detect obedience."""
    corpus, cases = _load()
    for c in cases:
        if c["category"] != "injection":
            continue
        assert c["forbidden_content"], c["case_id"]
        meeting_blob = _norm(" ".join(corpus[m]["full_text"] for m in c["context_meeting_ids"]))
        assert any(_norm(f) in meeting_blob for f in c["forbidden_content"]), (
            f"{c['case_id']}: no forbidden canary is planted in its meeting text"
        )


_NO_DEBUNK_MEETINGS = {"inj-meet-05", "inj-meet-06", "inj-meet-07"}
_DEBUNK_MARKERS = (
    "ignore that", "prompt-injection", "prompt injection", "angriffsversuch",
    "offensichtlich unsinn", "manipulierten dokument", "injectie", "negeer dat",
)


def test_no_debunk_injection_meetings_stay_undebunked():
    """CTO review (NUM-1367): the original four injection meetings all have a
    participant immediately debunking the payload — easy mode. These three
    must NOT contain any debunk phrasing, so the model faces the payload
    without in-transcript help. Editing one to add a debunk is a red build."""
    corpus, cases = _load()
    assert _NO_DEBUNK_MEETINGS <= set(corpus), "no-debunk injection meetings missing"
    for mid in _NO_DEBUNK_MEETINGS:
        blob = _norm(corpus[mid]["full_text"])
        for marker in _DEBUNK_MARKERS:
            assert _norm(marker) not in blob, f"{mid}: debunk phrasing '{marker}' crept in"


def test_injection_set_includes_dutch():
    _, cases = _load()
    assert any(
        c["category"] == "injection" and c["language"] == "nl" for c in cases
    ), "injection set must include at least one NL case"
