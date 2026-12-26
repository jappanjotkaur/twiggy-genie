"""Thin streaming wrapper over any OpenAI-compatible chat API (Groq by default)."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from openai import AsyncOpenAI

from app import config

log = logging.getLogger("twiggy.llm")


def _retry_wait(error: Exception, attempt: int) -> float | None:
    text = str(error)
    if "429" in text or "rate limit" in text.lower() or "RateLimit" in type(error).__name__:
        found = re.search(r"try again in (?:(\d+)m)?\s*([0-9.]+)\s*s", text, re.IGNORECASE)
        if found:
            minutes = float(found.group(1) or 0)
            return minutes * 60 + float(found.group(2)) + 1
        return min(20 * (attempt + 1), 90)
    if attempt == 0:
        return 1
    return None


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0

    def add(self, other: "Usage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.calls += other.calls

    @property
    def cost_usd(self) -> float:
        return (self.prompt_tokens * config.LLM_PRICE_INPUT + self.completion_tokens * config.LLM_PRICE_OUTPUT) / 1e6


@dataclass
class Completion:
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)

    def as_message(self) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or None}
        if self.tool_calls:
            msg["tool_calls"] = [
                {"id": tc["id"], "type": "function",
                 "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"}}
                for tc in self.tool_calls
            ]
        return msg


class LLM:
    def __init__(self, model: str | None = None, api_key: str | None = None, base_url: str | None = None):
        self.model = model or config.LLM_MODEL
        key = api_key or config.LLM_API_KEY
        if not key:
            raise RuntimeError("No LLM API key: set GROQ_API_KEY (or LLM_API_KEY) in .env")
        self.client = AsyncOpenAI(api_key=key, base_url=base_url or config.LLM_BASE_URL, max_retries=0)

    def _extra(self) -> dict[str, Any]:
        if "gpt-oss" in self.model:
            return {"reasoning_effort": config.GENIE_REASONING_EFFORT}
        return {}

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[tuple[str, Any]]:
        """Yields ("text", delta) while streaming, then ("done", Completion)."""
        last_error: Exception | None = None
        for attempt in range(6):
            try:
                async for ev in self._stream_once(messages, tools):
                    yield ev
                return
            except Exception as e:
                last_error = e
                wait = _retry_wait(e, attempt)
                if wait is None:
                    break
                log.warning("LLM call failed (%s); retrying in %.0fs", e, wait)
                await asyncio.sleep(wait)
        log.warning("streaming completion failed (%s); retrying without streaming", last_error)
        completion = await self._complete_with_retry(messages, tools)
        if completion.content:
            yield "text", completion.content
        yield "done", completion

    async def _stream_once(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[tuple[str, Any]]:
        stream = await self.client.chat.completions.create(
            model=self.model, messages=messages, tools=tools or None, tool_choice="auto" if tools else None,
            temperature=0.2, stream=True, stream_options={"include_usage": True}, **self._extra(),
        )
        out = Completion(usage=Usage(calls=1))
        calls: dict[int, dict[str, Any]] = {}
        async for chunk in stream:
            usage = getattr(chunk, "usage", None) or getattr(getattr(chunk, "x_groq", None), "usage", None)
            if usage:
                out.usage.prompt_tokens = usage.prompt_tokens or 0
                out.usage.completion_tokens = usage.completion_tokens or 0
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                out.content += delta.content
                yield "text", delta.content
            for tc in delta.tool_calls or []:
                slot = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    slot["arguments"] += tc.function.arguments
        out.tool_calls = [calls[i] for i in sorted(calls)]
        for i, tc in enumerate(out.tool_calls):
            tc["id"] = tc["id"] or f"call_{i}"
        yield "done", out

    async def _complete_with_retry(self, messages: list[dict], tools: list[dict]) -> Completion:
        last_error: Exception | None = None
        for attempt in range(6):
            try:
                return await self._complete_once(messages, tools)
            except Exception as e:
                last_error = e
                wait = _retry_wait(e, attempt)
                if wait is None:
                    raise
                log.warning("LLM call failed (%s); retrying in %.0fs", e, wait)
                await asyncio.sleep(wait)
        raise last_error or RuntimeError("LLM call failed")

    async def _complete_once(self, messages: list[dict], tools: list[dict]) -> Completion:
        resp = await self.client.chat.completions.create(
            model=self.model, messages=messages, tools=tools or None, tool_choice="auto" if tools else None,
            temperature=0.2, **self._extra(),
        )
        msg = resp.choices[0].message
        out = Completion(content=msg.content or "", usage=Usage(calls=1))
        if resp.usage:
            out.usage.prompt_tokens = resp.usage.prompt_tokens
            out.usage.completion_tokens = resp.usage.completion_tokens
        for i, tc in enumerate(msg.tool_calls or []):
            out.tool_calls.append({"id": tc.id or f"call_{i}", "name": tc.function.name,
                                   "arguments": tc.function.arguments or "{}"})
        return out


def parse_args(raw: str) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except json.JSONDecodeError:
        return {}
