"""Unit tests for the OpenAI-compatible transport in the LLM client wrapper
(NUM-1047).

These validate the request translation, forced-tool guided-decoding wiring, and
the response normalization back to the Anthropic ``.content`` / ``tool_use``
block contract **without a live GPU / vLLM endpoint** — the whole point being
that step 1 of the bake-off is provable before any hourly GPU is spun up. The
live endpoint only adds model-quality validation on top; the plumbing is pinned
here.

The openai package is imported lazily inside ``_openai_clients`` and never
reached: the end-to-end test patches that factory, and the translation/
normalization helpers are pure.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core import llm_client


# --- request translation ---------------------------------------------------- #


def test_system_list_flattened_to_string():
    system = [
        {"type": "text", "text": "You are a coach.", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "Be terse."},
    ]
    assert llm_client._system_to_text(system) == "You are a coach.\n\nBe terse."


def test_plain_user_message_translates():
    msgs = llm_client._messages_to_openai(
        "SYS", [{"role": "user", "content": "hello"}]
    )
    assert msgs == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "hello"},
    ]


def test_tools_and_forced_tool_choice_translate():
    tools = [
        {
            "name": "submit_coaching_analysis",
            "description": "Score the call.",
            "input_schema": {"type": "object", "properties": {"overall_score": {"type": "integer"}}},
        }
    ]
    oai_tools = llm_client._tools_to_openai(tools)
    assert oai_tools[0]["type"] == "function"
    fn = oai_tools[0]["function"]
    assert fn["name"] == "submit_coaching_analysis"
    # Anthropic input_schema → OpenAI parameters
    assert fn["parameters"]["properties"]["overall_score"]["type"] == "integer"

    # A named tool becomes a forced function call → this is what makes vLLM
    # apply guided/structured decoding on the tool's JSON schema.
    choice = llm_client._tool_choice_to_openai(
        {"type": "tool", "name": "submit_coaching_analysis"}
    )
    assert choice == {"type": "function", "function": {"name": "submit_coaching_analysis"}}
    assert llm_client._tool_choice_to_openai({"type": "any"}) == "required"
    assert llm_client._tool_choice_to_openai({"type": "auto"}) == "auto"
    assert llm_client._tool_choice_to_openai(None) is None


def test_v3_tool_use_and_tool_result_messages_translate():
    # Assistant tool_use turn → OpenAI tool_calls; user tool_result → role=tool.
    messages = [
        {"role": "user", "content": "rate this"},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "anchor_0", "name": "rate_rubric", "input": {"x": 1}}
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "anchor_0", "content": "ok"}
            ],
        },
    ]
    out = llm_client._messages_to_openai(None, messages)
    assert out[0] == {"role": "user", "content": "rate this"}
    assert out[1]["role"] == "assistant"
    assert out[1]["tool_calls"][0]["function"]["name"] == "rate_rubric"
    assert json.loads(out[1]["tool_calls"][0]["function"]["arguments"]) == {"x": 1}
    assert out[2] == {"role": "tool", "tool_call_id": "anchor_0", "content": "ok"}


# --- response normalization ------------------------------------------------- #


def _fake_openai_response(*, content=None, tool_calls=None, finish_reason="stop"):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(message=msg, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice], usage=SimpleNamespace(total_tokens=42))


def test_normalize_forced_tool_call_to_tool_use_block():
    tc = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(
            name="submit_coaching_analysis",
            arguments=json.dumps({"overall_score": 3, "summary": "gut"}),
        ),
    )
    resp = _fake_openai_response(tool_calls=[tc], finish_reason="tool_calls")
    norm = llm_client._normalize_openai_response(resp)

    # Exactly the contract every call site reads.
    block = next(b for b in norm.content if b.type == "tool_use")
    assert block.name == "submit_coaching_analysis"
    assert block.input == {"overall_score": 3, "summary": "gut"}
    assert block.id == "call_1"
    assert norm.stop_reason == "tool_use"
    assert norm.usage.total_tokens == 42


def test_normalize_plain_text_block():
    resp = _fake_openai_response(content="Hier ist die Antwort.")
    norm = llm_client._normalize_openai_response(resp)
    # insights.py reads message.content[0].text
    assert norm.content[0].type == "text"
    assert norm.content[0].text == "Hier ist die Antwort."
    assert norm.stop_reason == "end_turn"


def test_normalize_invalid_tool_json_raises():
    tc = SimpleNamespace(
        id="call_x", function=SimpleNamespace(name="f", arguments="{not json")
    )
    resp = _fake_openai_response(tool_calls=[tc], finish_reason="tool_calls")
    with pytest.raises(ValueError, match="not valid JSON"):
        llm_client._normalize_openai_response(resp)


# --- end-to-end through chat() (mocked client, no openai import) ------------- #


@pytest.mark.asyncio
async def test_chat_openai_style_end_to_end(monkeypatch):
    monkeypatch.setattr(llm_client.settings, "llm_api_style", "openai")

    tc = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(
            name="submit_coaching_analysis", arguments=json.dumps({"overall_score": 2})
        ),
    )
    fake_resp = _fake_openai_response(tool_calls=[tc], finish_reason="tool_calls")

    create = AsyncMock(return_value=fake_resp)
    fake_async = MagicMock()
    fake_async.chat.completions.create = create
    monkeypatch.setattr(llm_client, "_openai_clients", lambda: (fake_async, MagicMock()))

    result = await llm_client.chat(
        model="mistral-small-24b",
        max_tokens=1024,
        system=[{"type": "text", "text": "coach", "cache_control": {"type": "ephemeral"}}],
        tools=[{"name": "submit_coaching_analysis", "description": "d", "input_schema": {"type": "object"}}],
        tool_choice={"type": "tool", "name": "submit_coaching_analysis"},
        messages=[{"role": "user", "content": "transcript"}],
    )

    # Returned object honors the Anthropic contract.
    block = next(b for b in result.content if b.type == "tool_use")
    assert block.input == {"overall_score": 2}

    # The request that actually went to the endpoint was OpenAI-shaped with the
    # forced function tool_choice (guided decoding) and no Anthropic cache_control.
    sent = create.call_args.kwargs
    assert sent["model"] == "mistral-small-24b"
    assert sent["messages"][0] == {"role": "system", "content": "coach"}
    assert sent["tool_choice"] == {
        "type": "function",
        "function": {"name": "submit_coaching_analysis"},
    }
    assert sent["tools"][0]["type"] == "function"


@pytest.mark.asyncio
async def test_chat_anthropic_style_untouched(monkeypatch):
    """Default style still calls the Anthropic transport — the production path is
    provably unchanged by the NUM-1047 branch."""
    monkeypatch.setattr(llm_client.settings, "llm_api_style", "anthropic")
    create = AsyncMock(return_value=SimpleNamespace(content=[]))
    monkeypatch.setattr(llm_client._async_client.messages, "create", create)

    await llm_client.chat(
        model="claude-sonnet-4-6",
        max_tokens=10,
        messages=[{"role": "user", "content": "hi"}],
    )
    create.assert_awaited_once()
    # Anthropic gets the raw Anthropic-shaped kwargs (no OpenAI translation).
    assert create.call_args.kwargs["model"] == "claude-sonnet-4-6"
