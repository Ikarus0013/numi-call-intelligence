"""Central LLM client wrapper (NUM-1046 + NUM-1047 transport).

Single seam for every coaching / scoring / live-hint model call. Presents a
small OpenAI-compatible ``chat()`` surface; the model id, the endpoint and the
transport style come from config (``settings``), never hardcoded at a call site.
This is the prerequisite for the NUM-1045 self-host migration: swapping Anthropic
1P for a self-hosted vLLM OpenAI-compatible endpoint becomes a config + wrapper
change, not a sweep across ten files.

Two transports, selected by ``settings.llm_api_style``:

* ``"anthropic"`` (default) — forwards straight to the Anthropic Messages API and
  returns the native response object (typed ``.content`` blocks). Behavior is
  byte-for-byte identical to before: call-site parsing, forced tool calls and
  prompt caching are unchanged. This is what production runs today.
* ``"openai"`` (NUM-1047) — for a vLLM self-host or the Option-C EU-managed
  fallback, both of which serve an OpenAI ``/v1/chat/completions`` API, **not**
  Anthropic ``/v1/messages``. We translate the Anthropic-shaped request into
  OpenAI form, force guided/structured decoding on the forced-tool paths (a
  named-function ``tool_choice`` makes vLLM constrain output to the tool's JSON
  schema — the single biggest correctness risk when swapping off Claude, per
  NUM-746), and normalize the OpenAI response **back** into the Anthropic
  ``.content`` / ``tool_use`` block contract every call site already reads. So no
  call site changes: they keep doing ``next(b for b in resp.content if
  b.type == "tool_use")`` and reading ``block.input`` / ``block.text``.

Call sites import ``chat`` / ``chat_sync`` as a module-local name
(``from app.core.llm_client import chat``); unit tests patch that per-module
name (``<module>.chat``), which keeps each call site independently mockable.
The Anthropic transports are constructed once, here; the OpenAI transports are
built lazily on first use so the openai dependency is only touched when the
config flag actually selects that style.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import anthropic

from app.core.config import settings


def _client_kwargs() -> dict[str, Any]:
    kwargs: dict[str, Any] = {"api_key": settings.llm_api_key}
    # Empty base_url → Anthropic SDK default. A self-hosted OpenAI-compatible
    # endpoint sets LLM_BASE_URL; the transport swap happens here, once.
    if settings.llm_base_url:
        kwargs["base_url"] = settings.llm_base_url
    return kwargs


_async_client = anthropic.AsyncAnthropic(**_client_kwargs())
_sync_client = anthropic.Anthropic(**_client_kwargs())


def _build_kwargs(
    *,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    system: Any,
    tools: Any,
    tool_choice: Any,
    temperature: float | None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    # Only forward optional params when set so the provider defaults are
    # preserved exactly (e.g. omitting temperature keeps Anthropic's default;
    # omitting tools keeps a plain text completion).
    if system is not None:
        kwargs["system"] = system
    if tools is not None:
        kwargs["tools"] = tools
    if tool_choice is not None:
        kwargs["tool_choice"] = tool_choice
    if temperature is not None:
        kwargs["temperature"] = temperature
    return kwargs


# --------------------------------------------------------------------------- #
# OpenAI-compatible transport (NUM-1047)                                       #
# --------------------------------------------------------------------------- #
# Only reached when settings.llm_api_style == "openai". The Anthropic default
# path above never imports or touches any of this.

_openai_async_client = None
_openai_sync_client = None


def _openai_clients():
    """Lazily build (and cache) the OpenAI async + sync clients.

    Imported lazily so the openai dependency is only required when the config
    actually selects the OpenAI transport.
    """
    global _openai_async_client, _openai_sync_client
    if _openai_async_client is None:
        import openai  # lazy: only when style=openai

        kwargs: dict[str, Any] = {"api_key": settings.llm_api_key or "EMPTY"}
        if settings.llm_base_url:
            kwargs["base_url"] = settings.llm_base_url
        _openai_async_client = openai.AsyncOpenAI(**kwargs)
        _openai_sync_client = openai.OpenAI(**kwargs)
    return _openai_async_client, _openai_sync_client


def _system_to_text(system: Any) -> str | None:
    """Flatten an Anthropic ``system`` (str, or list of text blocks with
    optional cache_control) into a single OpenAI system string."""
    if system is None:
        return None
    if isinstance(system, str):
        return system
    parts: list[str] = []
    for block in system:
        if isinstance(block, dict):
            parts.append(block.get("text", ""))
        else:
            parts.append(getattr(block, "text", "") or "")
    return "\n\n".join(p for p in parts if p)


def _content_to_openai(content: Any) -> tuple[str, list[dict], list[dict]]:
    """Split an Anthropic message ``content`` into (text, tool_use, tool_result).

    Accepts a plain string or a list of blocks (text / tool_use / tool_result),
    dicts or objects. Returns the concatenated text plus any tool_use /
    tool_result blocks so the caller can shape the OpenAI message(s).
    """
    if isinstance(content, str):
        return content, [], []

    texts: list[str] = []
    tool_uses: list[dict] = []
    tool_results: list[dict] = []
    for block in content or []:
        btype = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
        get = (lambda k, d=None: block.get(k, d)) if isinstance(block, dict) else (
            lambda k, d=None: getattr(block, k, d)
        )
        if btype == "text":
            texts.append(get("text", "") or "")
        elif btype == "tool_use":
            tool_uses.append(
                {"id": get("id"), "name": get("name"), "input": get("input") or {}}
            )
        elif btype == "tool_result":
            tool_results.append(
                {
                    "tool_use_id": get("tool_use_id"),
                    "content": get("content"),
                }
            )
    return "\n\n".join(t for t in texts if t), tool_uses, tool_results


def _tool_result_text(content: Any) -> str:
    """Anthropic tool_result content can be a string or a list of text blocks."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                parts.append(b.get("text", ""))
            else:
                parts.append(getattr(b, "text", "") or "")
        return "\n\n".join(p for p in parts if p)
    return str(content)


def _messages_to_openai(system: Any, messages: list[dict[str, Any]]) -> list[dict]:
    out: list[dict] = []
    system_text = _system_to_text(system)
    if system_text:
        out.append({"role": "system", "content": system_text})

    for msg in messages:
        role = msg["role"]
        text, tool_uses, tool_results = _content_to_openai(msg.get("content"))

        # A user turn carrying tool_result blocks maps to OpenAI role="tool"
        # messages (one per result), preserving the multi-turn tool protocol
        # the V3 rater/critic use.
        if tool_results:
            for tr in tool_results:
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": tr["tool_use_id"],
                        "content": _tool_result_text(tr["content"]),
                    }
                )
            if text:
                out.append({"role": role, "content": text})
            continue

        # An assistant turn invoking tools maps to an OpenAI assistant message
        # with tool_calls.
        if tool_uses:
            out.append(
                {
                    "role": role,
                    "content": text or None,
                    "tool_calls": [
                        {
                            "id": tu["id"],
                            "type": "function",
                            "function": {
                                "name": tu["name"],
                                "arguments": json.dumps(tu["input"], ensure_ascii=False),
                            },
                        }
                        for tu in tool_uses
                    ],
                }
            )
            continue

        out.append({"role": role, "content": text})
    return out


def _tools_to_openai(tools: Any) -> list[dict] | None:
    if not tools:
        return None
    out = []
    for tool in tools:
        get = (lambda k, d=None: tool.get(k, d)) if isinstance(tool, dict) else (
            lambda k, d=None: getattr(tool, k, d)
        )
        out.append(
            {
                "type": "function",
                "function": {
                    "name": get("name"),
                    "description": get("description", "") or "",
                    # Anthropic calls it input_schema; OpenAI calls it parameters.
                    "parameters": get("input_schema") or {"type": "object", "properties": {}},
                },
            }
        )
    return out


def _tool_choice_to_openai(tool_choice: Any) -> Any:
    """Translate Anthropic tool_choice → OpenAI. A named tool becomes a forced
    function call, which is what triggers vLLM guided/structured decoding on
    that tool's JSON schema (the forced-tool paths NUM-1047 calls out)."""
    if tool_choice is None:
        return None
    ttype = tool_choice.get("type") if isinstance(tool_choice, dict) else None
    if ttype == "tool":
        return {"type": "function", "function": {"name": tool_choice.get("name")}}
    if ttype == "any":
        return "required"
    if ttype == "auto":
        return "auto"
    return tool_choice


_FINISH_TO_STOP = {
    "tool_calls": "tool_use",
    "stop": "end_turn",
    "length": "max_tokens",
    "content_filter": "stop_sequence",
}


def _normalize_openai_response(resp: Any) -> SimpleNamespace:
    """Normalize an OpenAI ChatCompletion into the Anthropic response contract:
    ``.content`` = list of blocks exposing ``.type`` and, per type, ``.text`` or
    ``.input`` (dict) / ``.name`` / ``.id``. Also carries ``.stop_reason`` and
    ``.usage`` for parity with call sites that read them."""
    choice = resp.choices[0]
    msg = choice.message
    blocks: list[SimpleNamespace] = []

    if getattr(msg, "content", None):
        blocks.append(SimpleNamespace(type="text", text=msg.content))

    for tc in getattr(msg, "tool_calls", None) or []:
        try:
            parsed = json.loads(tc.function.arguments or "{}")
        except (json.JSONDecodeError, TypeError):
            # Guided decoding should make this unreachable on the forced-tool
            # paths; surface a parse failure rather than a silent empty tool call.
            raise ValueError(
                f"OpenAI transport: tool_call arguments were not valid JSON "
                f"for function {getattr(tc.function, 'name', '?')!r}"
            )
        blocks.append(
            SimpleNamespace(
                type="tool_use",
                id=getattr(tc, "id", None),
                name=tc.function.name,
                input=parsed,
            )
        )

    return SimpleNamespace(
        content=blocks,
        stop_reason=_FINISH_TO_STOP.get(choice.finish_reason, choice.finish_reason),
        usage=getattr(resp, "usage", None),
        raw=resp,
    )


def _to_openai_kwargs(
    *,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    system: Any,
    tools: Any,
    tool_choice: Any,
    temperature: float | None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": _messages_to_openai(system, messages),
    }
    oai_tools = _tools_to_openai(tools)
    if oai_tools is not None:
        kwargs["tools"] = oai_tools
        choice = _tool_choice_to_openai(tool_choice)
        if choice is not None:
            kwargs["tool_choice"] = choice
    if temperature is not None:
        kwargs["temperature"] = temperature
    return kwargs


async def chat(
    *,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    system: Any = None,
    tools: Any = None,
    tool_choice: Any = None,
    temperature: float | None = None,
):
    """OpenAI-compatible async chat completion.

    ``model``, the endpoint and the transport style come from config. By default
    this forwards to the Anthropic Messages API unchanged and returns the native
    response object; with ``LLM_API_STYLE=openai`` it routes through the OpenAI
    ``/v1/chat/completions`` transport and normalizes the reply back to the same
    ``.content`` block contract.
    """
    if settings.llm_api_style == "openai":
        async_client, _ = _openai_clients()
        oai_kwargs = _to_openai_kwargs(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            system=system,
            tools=tools,
            tool_choice=tool_choice,
            temperature=temperature,
        )
        resp = await async_client.chat.completions.create(**oai_kwargs)
        return _normalize_openai_response(resp)

    kwargs = _build_kwargs(
        model=model,
        messages=messages,
        max_tokens=max_tokens,
        system=system,
        tools=tools,
        tool_choice=tool_choice,
        temperature=temperature,
    )
    return await _async_client.messages.create(**kwargs)


def chat_sync(
    *,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    system: Any = None,
    tools: Any = None,
    tool_choice: Any = None,
    temperature: float | None = None,
):
    """Synchronous counterpart of :func:`chat` for sync call sites (insights RAG)."""
    if settings.llm_api_style == "openai":
        _, sync_client = _openai_clients()
        oai_kwargs = _to_openai_kwargs(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            system=system,
            tools=tools,
            tool_choice=tool_choice,
            temperature=temperature,
        )
        resp = sync_client.chat.completions.create(**oai_kwargs)
        return _normalize_openai_response(resp)

    kwargs = _build_kwargs(
        model=model,
        messages=messages,
        max_tokens=max_tokens,
        system=system,
        tools=tools,
        tool_choice=tool_choice,
        temperature=temperature,
    )
    return _sync_client.messages.create(**kwargs)
