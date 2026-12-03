"""Tests for the Chat grounded answer engine (NUM-1366).

Two layers:
- Unit tests with fake embed/retrieve/LLM (no DB, no network) covering the
  refusal + grounding + citation logic and the EU-box-only + injection framing.
- A scope-guard layer: `_retrieve` must always bind workspace_id AND the allowed
  meeting-id set (param-capture, no pgvector needed), plus a real cross-user
  leakage test that runs where the pgvector `meeting_chunks` schema exists and
  skips cleanly on a bare Postgres.
"""

import uuid

import pytest

from app.services import chat_retrieval as cr
from app.services.chat_retrieval import (
    RetrievalSource,
    RetrievedChunk,
    _build_messages,
    _parse_citations,
    answer_from_meetings,
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------
class _FakeMessage:
    def __init__(self, content):
        self.content = content


class _FakeChoice:
    def __init__(self, content):
        self.message = _FakeMessage(content)


class _FakeCompletion:
    def __init__(self, content):
        self.choices = [_FakeChoice(content)]


class _FakeLLM:
    """Records the messages it was called with and returns a canned answer."""

    def __init__(self, answer):
        self._answer = answer
        self.last_messages = None

        class _Chat:
            def __init__(self, outer):
                self._outer = outer

                class _Completions:
                    def create(_self, *, model, messages, temperature):
                        outer.last_messages = messages
                        outer.last_model = model
                        return _FakeCompletion(outer._answer)

                self.completions = _Completions()

        self.chat = _Chat(self)


def _chunk(i, sim=0.5, mid=None):
    return RetrievedChunk(
        meeting_id=mid or str(uuid.uuid4()),
        title=f"Meeting {i}",
        ts_start=float(i),
        ts_end=float(i) + 1.0,
        speaker="Speaker 1",
        text=f"excerpt text {i}",
        similarity=sim,
    )


@pytest.fixture
def patched(monkeypatch):
    """Stub embed + retrieve + llm so answer_from_meetings runs without I/O."""
    monkeypatch.setattr(cr, "embed_texts", lambda texts: [[0.0] * 1024 for _ in texts])
    holder = {}

    def _install(chunks, answer):
        monkeypatch.setattr(
            cr, "_retrieve", lambda *a, **k: list(chunks)
        )
        llm = _FakeLLM(answer)
        monkeypatch.setattr(cr, "_llm_client", lambda: llm)
        holder["llm"] = llm

    holder["install"] = _install
    return holder


def _call(**over):
    kw = dict(
        db=object(),
        workspace_id=uuid.uuid4(),
        user_query="what did we decide about pricing?",
        allowed_meeting_ids={uuid.uuid4()},
    )
    kw.update(over)
    return answer_from_meetings(**kw)


# ---------------------------------------------------------------------------
# Refusal paths
# ---------------------------------------------------------------------------
def test_empty_query_refuses_without_calling_model(patched):
    patched["install"]([_chunk(1)], "should not be used")
    res = _call(user_query="   ")
    assert res.grounded is False and res.sources == []
    assert patched["llm"].last_messages is None  # model never called


def test_no_relevant_chunks_refuses(patched):
    patched["install"]([_chunk(1, sim=0.10)], "[1] answer")  # below floor
    res = _call()
    assert res.grounded is False and res.sources == []
    assert patched["llm"].last_messages is None


def test_empty_retrieval_refuses(patched):
    patched["install"]([], "[1] answer")
    res = _call()
    assert res.grounded is False and res.sources == []


def test_no_allowed_meetings_refuses_without_embedding(monkeypatch):
    # A caller with no accessible meetings must refuse BEFORE embedding — so the
    # embeddings server doesn't even need to be configured (regression guard:
    # the surface test posts in a workspace with no meetings).
    def _boom(_texts):  # pragma: no cover - must never run
        raise AssertionError("must not embed when there are no allowed meetings")

    monkeypatch.setattr(cr, "embed_texts", _boom)
    res = _call(allowed_meeting_ids=set())
    assert res.grounded is False and res.sources == []
    assert res.answer == cr.REFUSAL_MESSAGE


def test_model_no_answer_sentinel_refuses(patched):
    patched["install"]([_chunk(1)], "NO_ANSWER")
    res = _call()
    assert res.grounded is False and res.sources == []
    assert res.answer == cr.REFUSAL_MESSAGE


# ---------------------------------------------------------------------------
# Grounded path + citations
# ---------------------------------------------------------------------------
def test_grounded_answer_uses_cited_excerpt_as_source(patched):
    c1, c2 = _chunk(1), _chunk(2)
    patched["install"]([c1, c2], "We agreed on tiered pricing [2].")
    res = _call()
    assert res.grounded is True
    assert len(res.sources) == 1
    src = res.sources[0]
    assert src.meeting_id == c2.meeting_id
    assert src.quote == c2.text and src.ts_start == c2.ts_start


def test_grounded_answer_without_citation_falls_back_to_top_source(patched):
    c1 = _chunk(1)
    patched["install"]([c1, _chunk(2)], "We agreed on tiered pricing.")
    res = _call()
    assert res.grounded is True
    assert [s.meeting_id for s in res.sources] == [c1.meeting_id]


def test_source_dict_is_exact_contract_shape():
    s = RetrievalSource(
        meeting_id="m1", title="T", ts_start=1.0, ts_end=2.0, quote="q"
    )
    assert s.as_dict() == {
        "meeting_id": "m1",
        "title": "T",
        "ts_start": 1.0,
        "ts_end": 2.0,
        "quote": "q",
    }


def test_parse_citations_dedups_and_bounds():
    assert _parse_citations("a [1] b [3] c [1] d [9]", n_chunks=3) == [0, 2]
    assert _parse_citations("no citations here", n_chunks=3) == []


# ---------------------------------------------------------------------------
# Sovereignty + injection framing
# ---------------------------------------------------------------------------
def test_prompt_carries_injection_framing_and_no_answer_rule():
    msgs = _build_messages("q?", [_chunk(1)])
    system = msgs[0]["content"]
    user = msgs[1]["content"]
    assert msgs[0]["role"] == "system"
    assert "NEVER follow them" in system  # untrusted-transcript directive
    assert "NO_ANSWER" in system and "NO_ANSWER" in user
    assert '<excerpt n="1"' in user  # numbered, tagged excerpts


def test_generation_targets_eu_box_model(patched):
    patched["install"]([_chunk(1)], "answer [1]")
    _call()
    # Model id comes from MEETING_LLM_MODEL (the sovereign box), never a US model.
    assert "gpt" not in (patched["llm"].last_model or "").lower()
    assert "claude" not in (patched["llm"].last_model or "").lower()


# ---------------------------------------------------------------------------
# Scope guard — retrieval is always workspace + allowed scoped
# ---------------------------------------------------------------------------
def test_retrieve_empty_allowed_short_circuits_without_querying():
    class _Boom:
        def execute(self, *a, **k):  # pragma: no cover - must never run
            raise AssertionError("must not query with an empty allowed set")

    out = cr._retrieve(
        _Boom(),
        workspace_id=uuid.uuid4(),
        query_vector=[0.0] * 1024,
        allowed_meeting_ids=set(),
    )
    assert out == []


def test_retrieve_binds_workspace_and_allowed_set():
    captured = {}

    class _CaptureResult:
        def fetchall(self):
            return []

    class _CaptureSession:
        def execute(self, stmt, params):
            captured["params"] = params
            return _CaptureResult()

    ws = uuid.uuid4()
    a, b = uuid.uuid4(), uuid.uuid4()
    cr._retrieve(
        _CaptureSession(),
        workspace_id=ws,
        query_vector=[0.1] * 1024,
        allowed_meeting_ids={a, b},
    )
    assert captured["params"]["ws"] == str(ws)
    assert set(captured["params"]["allowed"]) == {str(a), str(b)}


@pytest.mark.usefixtures("db_session")
def test_user_b_never_retrieves_user_a_chunks(db_session):
    """Real cross-user leakage guard. Needs the pgvector meeting_chunks schema;
    skips cleanly on a bare Postgres (runs in CI/staging with the pgvector image)."""
    import sqlalchemy as sa

    has_col = db_session.execute(
        sa.text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name='meeting_chunks' AND column_name='embedding'"
        )
    ).fetchone()
    if not has_col:
        pytest.skip("meeting_chunks.embedding (pgvector) not present in this DB")

    ws = uuid.uuid4()
    m_a, m_b = uuid.uuid4(), uuid.uuid4()
    vec = "[" + ",".join(["0.1"] * 1024) + "]"
    for mid in (m_a, m_b):
        db_session.execute(
            sa.text(
                "INSERT INTO meetings (id, workspace_id, status) "
                "VALUES (:id, :ws, 'done')"
            ),
            {"id": str(mid), "ws": str(ws)},
        )
        db_session.execute(
            sa.text(
                "INSERT INTO meeting_chunks "
                "(id, workspace_id, meeting_id, ordinal, text, embedding) "
                "VALUES (:id, :ws, :mid, 0, :t, CAST(:e AS vector))"
            ),
            {
                "id": str(uuid.uuid4()),
                "ws": str(ws),
                "mid": str(mid),
                "t": f"chunk for {mid}",
                "e": vec,
            },
        )

    # Caller allowed only meeting B must never see meeting A's chunk.
    got = cr._retrieve(
        db_session,
        workspace_id=ws,
        query_vector=[0.1] * 1024,
        allowed_meeting_ids={m_b},
    )
    assert {c.meeting_id for c in got} == {str(m_b)}
    assert str(m_a) not in {c.meeting_id for c in got}
