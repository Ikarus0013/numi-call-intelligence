"""Unit tests for the self-hosted embeddings client (NUM-1049).

These pin the sovereignty guarantee for the insights RAG path: the embeddings
module speaks the OpenAI ``/v1/embeddings`` wire format over httpx against a
configured in-EU server, and never imports / reaches the openai SDK or a hosted
US endpoint. No live embeddings server is required — httpx.post is patched.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.services import embeddings


def _fake_response(vectors_by_index: list[list[float]]):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "data": [
            {"index": i, "embedding": v} for i, v in enumerate(vectors_by_index)
        ]
    }
    return resp


def test_embed_texts_posts_openai_wire_format(monkeypatch):
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    monkeypatch.setattr(embeddings.settings, "embeddings_api_key", "secret")
    monkeypatch.setattr(embeddings.settings, "embeddings_model", "BAAI/bge-m3")

    with patch.object(
        embeddings.httpx, "post", return_value=_fake_response([[0.1, 0.2], [0.3, 0.4]])
    ) as mock_post:
        out = embeddings.embed_texts(["hallo", "welt"])

    assert out == [[0.1, 0.2], [0.3, 0.4]]
    url, kwargs = mock_post.call_args[0][0], mock_post.call_args[1]
    # trailing slash on base_url is normalized, /embeddings appended once
    assert url == "http://embeddings:8080/v1/embeddings"
    assert kwargs["json"] == {"model": "BAAI/bge-m3", "input": ["hallo", "welt"]}
    assert kwargs["headers"]["Authorization"] == "Bearer secret"


def test_embed_texts_reorders_by_index(monkeypatch):
    """OpenAI-compatible servers may return data out of order; we must re-sort."""
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "data": [
            {"index": 1, "embedding": [9.0]},
            {"index": 0, "embedding": [1.0]},
        ]
    }
    with patch.object(embeddings.httpx, "post", return_value=resp):
        out = embeddings.embed_texts(["a", "b"])
    assert out == [[1.0], [9.0]]


def test_embed_text_returns_single_vector(monkeypatch):
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    with patch.object(
        embeddings.httpx, "post", return_value=_fake_response([[0.5, 0.6]])
    ):
        assert embeddings.embed_text("frage") == [0.5, 0.6]


def test_empty_input_short_circuits_without_network(monkeypatch):
    monkeypatch.setattr(embeddings.settings, "embeddings_base_url", "")
    with patch.object(embeddings.httpx, "post") as mock_post:
        assert embeddings.embed_texts([]) == []
    mock_post.assert_not_called()


def test_unconfigured_base_url_raises_not_hosted_fallback(monkeypatch):
    monkeypatch.setattr(embeddings.settings, "embeddings_base_url", "")
    with pytest.raises(embeddings.EmbeddingsNotConfigured):
        embeddings.embed_text("frage")


def test_http_error_surfaces_the_server_body_and_batch_shape(monkeypatch):
    """NUM-1702: an over-length window made the vendor endpoint return 400, and
    httpx's bare "400 Bad Request" cost a 26-minute CI run to even identify.
    The server's body names the real cause, so it has to reach the log.

    NUM-1708 note: the cap is disabled here on purpose. Under the default cap a
    27,604-char input can no longer reach the server at all, so this exact 400
    is unreachable in production — but the error-detail path still has to work
    for every *other* 400 (bad model id, revoked key, rate limit), and that is
    what this pins. Keeping the original length also keeps the regression this
    test was written for legible.
    """
    import httpx

    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    monkeypatch.setattr(embeddings.settings, "embeddings_max_input_chars", 0)
    resp = httpx.Response(
        400,
        text='{"message":"Too many tokens in input, max 8192"}',
        request=httpx.Request("POST", "https://vendor.test/v1/embeddings"),
    )
    with patch.object(embeddings.httpx, "post", return_value=resp):
        with pytest.raises(httpx.HTTPStatusError) as err:
            embeddings.embed_texts(["x" * 27604, "short"])

    msg = str(err.value)
    assert "max 8192" in msg          # the server's own reason
    assert "max_chars=27604" in msg   # which input tripped it
    assert "batch=2" in msg


def test_successful_response_is_not_treated_as_an_error(monkeypatch):
    """Guards the obvious regression in the above: keying off `resp.is_error`
    instead of raise_for_status() makes every mocked success raise, because
    every attribute of a MagicMock is truthy."""
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    with patch.object(embeddings.httpx, "post", return_value=_fake_response([[0.1, 0.2]])):
        assert embeddings.embed_texts(["frage"]) == [[0.1, 0.2]]


# --------------------------------------------------------------------------
# NUM-1708: the length cap. mistral-embed 400s on over-length input and has no
# `--auto-truncate` equivalent, so the cap lives in our client. These pin that
# nothing reaches the wire above the cap, and that every cut is counted.
# --------------------------------------------------------------------------


@pytest.fixture
def capped(monkeypatch):
    """Configured endpoint + a small, known cap, with counters zeroed."""
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    monkeypatch.setattr(embeddings.settings, "embeddings_max_input_chars", 100)
    embeddings.reset_truncation_stats()
    yield
    embeddings.reset_truncation_stats()


def test_over_cap_input_is_truncated_before_the_post(capped):
    long_text = "x" * 250
    with patch.object(
        embeddings.httpx,
        "post",
        return_value=_fake_response([[0.0] * embeddings.settings.embeddings_dim]),
    ) as mock_post:
        out = embeddings.embed_texts([long_text])

    sent = mock_post.call_args[1]["json"]["input"]
    assert len(sent[0]) == 100, "over-length input must be cut to the cap"
    assert sent[0] == long_text[:100]
    # Still a usable vector of the configured width — truncation must not
    # change the contract callers (reindex, chunker) assert on.
    assert len(out[0]) == embeddings.settings.embeddings_dim


def test_under_cap_input_is_sent_unchanged(capped):
    short = "hallo welt"
    with patch.object(
        embeddings.httpx, "post", return_value=_fake_response([[0.1]])
    ) as mock_post:
        embeddings.embed_texts([short])

    assert mock_post.call_args[1]["json"]["input"] == [short]
    assert embeddings.truncation_stats()["truncations"] == 0


def test_exactly_at_cap_is_not_truncated(capped):
    """Off-by-one guard: the cap is inclusive, len == cap must pass untouched."""
    exact = "y" * 100
    with patch.object(
        embeddings.httpx, "post", return_value=_fake_response([[0.1]])
    ) as mock_post:
        embeddings.embed_texts([exact])

    assert mock_post.call_args[1]["json"]["input"] == [exact]
    assert embeddings.truncation_stats()["truncations"] == 0


def test_truncation_is_counted_and_logged(capped, caplog):
    with caplog.at_level("WARNING"):
        with patch.object(
            embeddings.httpx,
            "post",
            return_value=_fake_response([[0.1], [0.2], [0.3]]),
        ):
            # two over, one under — only the over-length ones count
            embeddings.embed_texts(["a" * 130, "short", "b" * 100 + "c" * 20])

    stats = embeddings.truncation_stats()
    assert stats["truncations"] == 2
    assert stats["chars_dropped"] == 30 + 20
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 2, "every truncation emits its own line, not a summary"
    assert "truncated" in warnings[0].getMessage()
    # No more silent tail-loss: the original length has to be in the line so a
    # reindex log says how much was dropped, not just that something was.
    assert "130" in warnings[0].getMessage()


def test_reset_truncation_stats_zeroes_counters(capped):
    with patch.object(
        embeddings.httpx, "post", return_value=_fake_response([[0.1]])
    ):
        embeddings.embed_texts(["z" * 400])
    assert embeddings.truncation_stats()["truncations"] == 1
    embeddings.reset_truncation_stats()
    assert embeddings.truncation_stats() == {"truncations": 0, "chars_dropped": 0}


def test_default_cap_is_conservatively_under_the_8192_token_limit():
    """The cap must hold even on a pessimistic chars-per-token assumption.

    Both bge-m3 and mistral-embed take 8,192 tokens. With no tokenizer in the
    backend deps the cap is in characters, so the guard is arithmetic: at 2.0
    chars/token (well below what German transcripts actually measure) the
    default must still fit. This fails loudly if someone raises the default.
    """
    from app.core.config import Settings

    cap = Settings().embeddings_max_input_chars
    assert cap > 0
    assert cap / 2.0 <= 8192, f"cap {cap} chars can exceed 8192 tokens at 2 chars/token"
    # And the design target from the NUM-1707 decision: ~6k tokens worth.
    assert cap / 2.5 <= 6000


def test_unconfigured_endpoint_does_not_count_truncations(monkeypatch):
    """A call that never reaches the network must not pollute the counter."""
    monkeypatch.setattr(embeddings.settings, "embeddings_base_url", "")
    monkeypatch.setattr(embeddings.settings, "embeddings_max_input_chars", 10)
    embeddings.reset_truncation_stats()
    with pytest.raises(embeddings.EmbeddingsNotConfigured):
        embeddings.embed_texts(["x" * 500])
    assert embeddings.truncation_stats()["truncations"] == 0


def test_chunker_chunk_size_stays_under_the_embeddings_cap():
    """The chunked Chat corpus must never be the thing that trips the cap.

    If MAX_CHUNK_CHARS is ever raised above the embeddings cap, chunk text
    would start being silently truncated too — and the Chat path has no
    equivalent of the reindex summary line to notice it.
    """
    from app.core.config import Settings
    from app.services.meeting_chunker import MAX_CHUNK_CHARS

    assert MAX_CHUNK_CHARS < Settings().embeddings_max_input_chars


def test_no_caller_posts_to_embeddings_outside_this_client():
    """Acceptance: no raw path bypasses the cap.

    `embed_texts` is the only choke point, so the cap only holds if nothing
    else POSTs to an /embeddings endpoint directly. Checked by source scan
    because an import-time check cannot see a hand-rolled httpx call.
    """
    import pathlib

    root = pathlib.Path(embeddings.__file__).parents[2]  # backend/
    offenders = []
    for path in list(root.glob("app/**/*.py")) + list(root.glob("scripts/**/*.py")) + list(
        root.glob("evals/**/*.py")
    ):
        if path.resolve() == pathlib.Path(embeddings.__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8")
        if "/embeddings" in text and ("httpx." in text or "requests." in text):
            offenders.append(str(path.relative_to(root)))
    assert not offenders, f"these bypass the capped embed_texts: {offenders}"

def _tei_like_post(max_client_batch_size: int, calls: list[list[str]]):
    """A fake /v1/embeddings that behaves like TEI: rejects oversized batches.

    Also answers with the per-request ``index`` values SHUFFLED, so a test that
    passes has proven ordering survives both the in-batch sort and the
    across-batch concatenation.
    """

    def _post(url, *, json, headers, timeout):
        inputs = json["input"]
        calls.append(list(inputs))
        resp = MagicMock()
        if len(inputs) > max_client_batch_size:
            # The status and body here are copied off the live bge-m3 on
            # model-box (num1703-embed-batching-proof run 41920698161).
            # It is 422/Validation, NOT the 413 this ticket assumed: TEI checks
            # the client batch size as request validation, not as payload size.
            # Nothing in embed_texts keys on the code, but the fake should not
            # teach a future reader a status the server never sends.
            resp.raise_for_status.side_effect = RuntimeError(
                f'422 {{"message":"batch size {len(inputs)} > maximum allowed '
                f'batch size {max_client_batch_size}","code":422,"type":"Validation"}}'
            )
            return resp
        resp.raise_for_status.return_value = None
        # One distinguishable vector per input: the text's position marker.
        data = [{"index": i, "embedding": [float(len(t)), float(i)]} for i, t in enumerate(inputs)]
        resp.json.return_value = {"data": list(reversed(data))}
        return resp

    return _post


def test_long_meeting_batches_under_tei_client_limit(monkeypatch):
    """NUM-1703: >32 inputs must be split, not rejected as one oversized body."""
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    monkeypatch.setattr(embeddings.settings, "embeddings_max_batch_size", 32)

    # 81 chunks = a ~45-minute meeting at MAX_CHUNK_CHARS=1000.
    texts = [f"passage-{i:03d}" + "x" * i for i in range(81)]
    calls: list[list[str]] = []
    with patch.object(embeddings.httpx, "post", _tei_like_post(32, calls)):
        out = embeddings.embed_texts(texts)

    # One vector per input, none dropped.
    assert len(out) == len(texts)
    # Split into ceil(81/32) = 3 requests, every one within the server cap.
    assert [len(c) for c in calls] == [32, 32, 17]
    # Input order preserved end to end: each vector carries its own input's
    # length, so a misordered concatenation or a lost in-batch sort shows up.
    assert [v[0] for v in out] == [float(len(t)) for t in texts]
    # And the batches covered the inputs contiguously, in order.
    assert [t for c in calls for t in c] == texts


def test_batch_size_one_still_returns_every_vector_in_order(monkeypatch):
    """The ops knob can be turned down to 1 without breaking the contract."""
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    monkeypatch.setattr(embeddings.settings, "embeddings_max_batch_size", 1)

    texts = ["a", "bb", "ccc", "dddd"]
    calls: list[list[str]] = []
    with patch.object(embeddings.httpx, "post", _tei_like_post(32, calls)):
        out = embeddings.embed_texts(texts)

    assert [len(c) for c in calls] == [1, 1, 1, 1]
    assert [v[0] for v in out] == [1.0, 2.0, 3.0, 4.0]


def test_exactly_at_the_cap_is_a_single_request(monkeypatch):
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    monkeypatch.setattr(embeddings.settings, "embeddings_max_batch_size", 32)

    calls: list[list[str]] = []
    with patch.object(embeddings.httpx, "post", _tei_like_post(32, calls)):
        out = embeddings.embed_texts([f"t{i}" for i in range(32)])

    assert len(calls) == 1
    assert len(out) == 32


def test_short_response_raises_instead_of_silently_truncating(monkeypatch):
    """A server that drops inputs must not let callers zip vectors to the
    wrong passages."""
    monkeypatch.setattr(
        embeddings.settings, "embeddings_base_url", "http://embeddings:8080/v1"
    )
    monkeypatch.setattr(embeddings.settings, "embeddings_max_batch_size", 32)

    with patch.object(
        embeddings.httpx, "post", return_value=_fake_response([[0.1], [0.2]])
    ):
        with pytest.raises(RuntimeError, match="returned 2 vector"):
            embeddings.embed_texts(["a", "b", "c"])


def test_no_openai_dependency_on_embeddings_path():
    """Acceptance: the embeddings module must not import the openai SDK."""
    with open(embeddings.__file__, encoding="utf-8") as fh:
        text = fh.read()
    assert "import openai" not in text
    assert "from openai" not in text
    # And the module object must carry no bound openai reference.
    assert not hasattr(embeddings, "OpenAI")
