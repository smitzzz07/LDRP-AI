import asyncio
import json
import logging
import os
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter

import httpx
from anyio import fail_after
from dotenv import load_dotenv

from rag.performance import measure, record


load_dotenv(Path(__file__).resolve().parent.parent / ".env")
logger = logging.getLogger("uvicorn.error")
NO_PROVIDER_MESSAGE = "Answer generation is unavailable because no answer provider is configured."


@dataclass(frozen=True)
class Provider:
    name: str
    model: str
    key: str = field(repr=False)
    url: str


class GenerationUnavailable(RuntimeError):
    """A user-safe error for unavailable or interrupted generation."""

    def __init__(self, message, reason="upstream_failure"):
        super().__init__(message)
        self.reason = reason


def configured_providers():
    definitions = (
        ("gemini", "gemini-3.8-flash", "https://generativelanguage.googleapis.com/v1beta"),
        ("groq", "llama-3.3-70b-versatile", "https://api.groq.com/openai/v1/chat/completions"),
        ("openrouter", "openai/gpt-oss-20b", "https://openrouter.ai/api/v1/chat/completions"),
    )
    return [
        Provider(name, os.getenv(f"{name.upper()}_MODEL", "").strip() or default, key, url)
        for name, default, url in definitions
        if (key := os.getenv(f"{name.upper()}_API_KEY", "").strip())
    ]


def create_client():
    return httpx.AsyncClient(
        timeout=httpx.Timeout(9, connect=3, pool=2),
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=12),
    )


def request_parameters(provider, prompt, max_tokens):
    if provider.name == "gemini":
        model = provider.model.removeprefix("models/")
        return (
            f"{provider.url}/models/{model}:streamGenerateContent",
            {"x-goog-api-key": provider.key},
            {"alt": "sse"},
            {"contents": [{"parts": [{"text": prompt}]}],
             "generationConfig": {"maxOutputTokens": max_tokens}},
        )

    headers = {"Authorization": f"Bearer {provider.key}"}
    token_limit = "max_tokens" if provider.name == "openrouter" else "max_completion_tokens"
    payload = {
        "model": provider.model, "stream": True, "temperature": 0.2,
        token_limit: max_tokens, "messages": [{"role": "user", "content": prompt}],
    }
    if provider.name == "openrouter":
        headers.update({"HTTP-Referer": "http://localhost:5173", "X-Title": "LDRP-ITR AI Assistant"})
        payload["stream_options"] = {"include_usage": True}
    return provider.url, headers, None, payload


def parse_chunk(provider, data):
    if not isinstance(data, dict):
        raise ValueError("Expected an SSE JSON object.")
    if data.get("error"):
        details = data["error"]
        status = details.get("code") if isinstance(details, dict) else None
        raise GenerationUnavailable("A provider rejected generation.", status_reason(status))
    if provider.name == "gemini":
        candidate = next(iter(data.get("candidates", [])), {})
        parts = candidate.get("content", {}).get("parts", [])
        text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
        usage = data.get("usageMetadata") or {}
        return text, candidate.get("finishReason"), {
            "prompt_tokens": usage.get("promptTokenCount"),
            "completion_tokens": usage.get("candidatesTokenCount"),
            "total_tokens": usage.get("totalTokenCount"),
        }

    choice = next(iter(data.get("choices", [])), {})
    usage = data.get("usage") or (data.get("x_groq") or {}).get("usage") or {}
    return choice.get("delta", {}).get("content") or "", choice.get("finish_reason"), {
        key: usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens")
    }


async def provider_tokens(client, provider, prompt, max_tokens):
    url, headers, parameters, payload = request_parameters(provider, prompt, max_tokens)
    finished = False
    async with client.stream("POST", url, headers=headers, params=parameters, json=payload) as response:
        response.raise_for_status()
        async for event in sse_events(response):
            if not event:
                continue
            if event == "[DONE]":
                finished = True
                break
            try:
                text, reason, usage = parse_chunk(provider, json.loads(event))
                if not isinstance(text, str):
                    raise ValueError("Expected a text delta.")
            except (ValueError, AttributeError, TypeError, KeyError) as exc:
                raise GenerationUnavailable("The provider sent an invalid response.", "invalid_response") from exc
            if reason in {"error", "SAFETY", "RECITATION", "content_filter"}:
                raise GenerationUnavailable("A provider interrupted generation.", "provider_stopped")
            if reason in {"length", "MAX_TOKENS"}:
                raise GenerationUnavailable("The provider stopped before completing the answer.", "output_limit")
            finished = finished or bool(reason)
            for key, value in usage.items():
                if isinstance(value, int):
                    record(key, value)
            if text:
                yield text
    if not finished:
        raise GenerationUnavailable("A provider connection closed before completion.", "incomplete_stream")


async def sse_events(response):
    lines = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            lines.append(line[5:].lstrip(" "))
        elif not line and lines:
            yield "\n".join(lines).strip()
            lines.clear()
    if lines:
        yield "\n".join(lines).strip()


def status_reason(status):
    if status in (401, 403):
        return "authentication_or_permission"
    if status == 402:
        return "billing_required"
    if status == 404:
        return "model_or_endpoint_unavailable"
    if status == 429:
        return "rate_limit"
    if status == 400:
        return "invalid_request"
    if isinstance(status, int) and status >= 500:
        return "upstream_unavailable"
    return "upstream_failure"


def log_attempt_failure(provider, error):
    status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
    if status is not None:
        reason = status_reason(status)
    elif isinstance(error, (TimeoutError, httpx.TimeoutException)):
        reason = "timeout"
    elif isinstance(error, GenerationUnavailable):
        reason = error.reason
    else:
        reason = type(error).__name__
    record("generation_failure", reason)
    logger.warning("generation_attempt_failed provider=%s reason=%s status=%s", provider.name, reason, status)


async def stream_answer(client, prompt, max_tokens=2048):
    providers = configured_providers()
    if not providers:
        record("generation_failure", "no_provider_configured")
        raise GenerationUnavailable(NO_PROVIDER_MESSAGE, "no_provider_configured")

    started = perf_counter()
    with measure("llm_ms"):
        try:
            with fail_after(30):
                for index, provider in enumerate(providers):
                    for attempt in range(2 if index == len(providers) - 1 else 1):
                        emitted = False
                        try:
                            async with aclosing(provider_tokens(client, provider, prompt, max_tokens)) as tokens:
                                first = ""
                                with fail_after(8):
                                    async for token in tokens:
                                        if token.strip():
                                            first = token
                                            break
                                if not first:
                                    raise GenerationUnavailable("The provider returned an empty answer.", "empty_output")
                                record("provider", provider.name)
                                record("provider_first_token_ms", round((perf_counter() - started) * 1000, 2))
                                emitted = True
                                yield first
                                async for token in tokens:
                                    yield token
                            return
                        except (httpx.HTTPError, GenerationUnavailable, TimeoutError, ValueError) as exc:
                            log_attempt_failure(provider, exc)
                            if emitted:
                                raise GenerationUnavailable("Generation was interrupted. Please try again.") from None
                            if attempt == 0 and index == len(providers) - 1 and isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                                continue
                        break
        except TimeoutError:
            record("generation_failure", "total_deadline")
            logger.warning("generation_failed reason=total_deadline")
            raise GenerationUnavailable("Generation timed out. Please try again.") from None
    raise GenerationUnavailable("The answer providers are temporarily unavailable. Please try again.")



def generate_answer(prompt):
    """Synchronous entry point for the standalone retriever."""
    async def run():
        async with create_client() as client:
            async with aclosing(stream_answer(client, prompt)) as tokens:
                return "".join([token async for token in tokens]).strip()

    return asyncio.run(run())
