"""Gemini calls for the agent: function calling, a rate limiter, retries with backoff, and a log line per call with
its tokens and latency.

The existing RAG keeps its own Gemini code (ask.generate); this module does not change it. The model list is the same
as ask.MODELS, written again here because importing ask loads the embedding model, which the agent does not need.
"""
import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from google import genai
from google.genai import types

logger = logging.getLogger("agent.llm")

MODELS = ["gemini-3.1-flash-lite", "gemini-3.5-flash"]     # tried in this order (same as ask.MODELS)
TIMEOUT_MS = 30_000
# Free tier: about 15 requests per minute per model. One request every 4 s stays below it.
MIN_INTERVAL = float(os.environ.get("GEMINI_MIN_INTERVAL", "4"))
RETRIES = 4              # rounds over all the models
BACKOFF = 5.0            # seconds before round 2, then doubled: 5, 10, 20


class LLMUnavailable(Exception):
    """No model answered after all the retries (free limit reached, or Google's servers busy)."""


@dataclass
class LLMReply:
    """What the agent needs from one Gemini answer."""
    text: str                                   # the written answer ("" when the model only calls tools)
    calls: list = field(default_factory=list)   # [{"name": tool name, "args": {...}}]
    content: Optional[Any] = None               # the model's message, appended to the conversation as it is
    input_tokens: int = 0
    output_tokens: int = 0                      # answer + thinking tokens
    seconds: float = 0.0
    model: str = ""


class RateLimiter:
    """At most one request every `interval` seconds, shared by every call of the process."""

    def __init__(self, interval):
        self.interval = interval
        self.last = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            delay = self.last + self.interval - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self.last = time.monotonic()


def retryable(error):
    """Limit reached (429), server error or timeout (5xx), or model name unknown (404): try another model / later."""
    text = f"{type(error).__name__} {error}"
    code = getattr(error, "code", None)
    return (code in (404, 429, 500, 502, 503, 504) or "RESOURCE_EXHAUSTED" in text or "UNAVAILABLE" in text
            or "timeout" in type(error).__name__.lower() or "timed out" in text.lower()
            or "disconnected" in text.lower())


def to_reply(response, model, seconds):
    """LLMReply from a google-genai response."""
    usage = response.usage_metadata
    content = response.candidates[0].content if response.candidates else None
    parts = (content.parts or []) if content else []
    text = "".join(p.text for p in parts if p.text and not p.thought)
    calls = [{"name": p.function_call.name, "args": dict(p.function_call.args or {})}
             for p in parts if p.function_call]
    return LLMReply(text=text.strip(), calls=calls, content=content,
                    input_tokens=(usage.prompt_token_count or 0) if usage else 0,
                    output_tokens=((usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0))
                    if usage else 0,
                    seconds=round(seconds, 3), model=model)


class GeminiLLM:
    """generate(conversation, system prompt, tool declarations) -> LLMReply."""

    def __init__(self, models=MODELS, min_interval=MIN_INTERVAL):
        self.models = list(models)
        self.client = genai.Client(http_options=types.HttpOptions(timeout=TIMEOUT_MS))
        self.limiter = RateLimiter(min_interval)

    async def generate(self, contents, system, tools=None):
        config = types.GenerateContentConfig(
            system_instruction=system, temperature=0,
            tools=[types.Tool(function_declarations=tools)] if tools else None)
        last_error = None
        for attempt in range(RETRIES):
            for model in self.models:
                await self.limiter.wait()
                start = time.perf_counter()
                try:
                    response = await self.client.aio.models.generate_content(model=model, contents=contents,
                                                                             config=config)
                except Exception as e:
                    if not retryable(e):
                        raise
                    last_error = e
                    logger.warning("gemini model=%s failed (%s), trying the next one", model, str(e)[:120])
                    continue
                reply = to_reply(response, model, time.perf_counter() - start)
                logger.info("gemini model=%s input_tokens=%d output_tokens=%d seconds=%.2f tool_calls=%d",
                            model, reply.input_tokens, reply.output_tokens, reply.seconds, len(reply.calls))
                return reply
            if attempt < RETRIES - 1:
                wait = BACKOFF * 2 ** attempt
                logger.warning("gemini: every model failed, retry in %.0f s", wait)
                await asyncio.sleep(wait)
        raise LLMUnavailable(f"Gemini indisponible après {RETRIES} essais : {last_error}") from last_error
