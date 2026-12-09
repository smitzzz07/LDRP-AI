import asyncio
import json
import logging
import os
from contextlib import aclosing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic, time
from urllib.parse import urlsplit

import httpx
from anyio import fail_after
from dotenv import load_dotenv

from rag.performance import measure, record
from rag.retrieval_cache import setting


load_dotenv(Path(__file__).resolve().parent.parent / ".env")
logger = logging.getLogger("uvicorn.error")
NO_PROVIDER_MESSAGE = "Answer generation is unavailable because no answer provider is configured."
_policy = ContextVar("generation_policy", default=("general", False))
_health = {}
_health_lock = Lock()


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
        ("openai", "", "https://api.openai.com/v1/chat/completions"),
        ("anthropic", "", "https://api.anthropic.com/v1/messages"),
    )
    providers = [
        Provider(name, os.getenv(f"{name.upper()}_MODEL", "").strip() or default, key, url)
        for name, default, url in definitions
        if (key := os.getenv(f"{name.upper()}_API_KEY", "").strip())
        and (default or os.getenv(f"{name.upper()}_MODEL", "").strip())
    ]
    model = os.getenv("OLLAMA_MODEL", "").strip()
    if model:
        try:
            url = urlsplit(os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip())
            if (url.scheme in {"http", "https"} and url.hostname in {"127.0.0.1", "::1", "localhost"}
                    and not url.username and not url.password and not url.query and not url.fragment
                    and url.path in {"", "/"}):
                providers.append(Provider("ollama", model, "", f"{url.scheme}://{url.netloc}/api/chat"))
        except ValueError:
            pass
    return _ordered(providers, os.getenv("LDRP_PROVIDER_ORDER", ""))


def _ordered(providers, order):
    names = list(dict.fromkeys(name.strip().lower() for name in order.split(",") if name.strip()))
    ranking = {name: position for position, name in enumerate(names)}
    return sorted(providers, key=lambda item: ranking.get(item.name, len(ranking)))


@contextmanager
def generation_policy(task=None, *, private=False):
    previous_task, previous_private = _policy.get()
    token = _policy.set((task or previous_task, private or previous_private))
    try:
        yield
    finally:
        _policy.reset(token)


def _select_providers():
    task, private = _policy.get()
    scope = os.getenv("LDRP_EXTERNAL_MODEL_SCOPE", "public").strip().lower()
    tier = "REASONING" if task == "reasoning" else "FAST" if task in {"writing", "technical", "academic"} else ""
    providers = configured_providers()
    if tier:
        providers = _ordered(providers, os.getenv(f"LDRP_{tier}_PROVIDER_ORDER", ""))
        providers = [
            replace(provider, model=os.getenv(f"{provider.name.upper()}_{tier}_MODEL", "").strip() or provider.model)
            for provider in providers
        ]
    if scope == "off" or (private and scope != "all"):
        providers = [provider for provider in providers if provider.name == "ollama"]
    return providers


def _health_key(provider):
    return provider.name, provider.model, provider.url, sha256(provider.key.encode()).digest()


def _provider_state(provider, *, success=None, reason=None, cooldown=0):
    with _health_lock:
        state = _health.setdefault(_health_key(provider), {
            "attempts": 0, "failures": 0, "consecutive_failures": 0, "open_until": 0,
        })
        if success is not None:
            state["attempts"] += 1
            state["last_attempt"] = time()
            state["last_reason"] = reason
            if success:
                state.update(consecutive_failures=0, open_until=0)
            else:
                state["failures"] += 1
                state["consecutive_failures"] += 1
                if cooldown or state["consecutive_failures"] >= 2:
                    state["open_until"] = monotonic() + max(cooldown, setting("LDRP_PROVIDER_COOLDOWN_SECONDS", 30, 600))
        return dict(state)


def provider_health():
    rows = []
    for provider in configured_providers():
        state = _provider_state(provider)
        remaining = max(0, round(state.pop("open_until") - monotonic(), 1))
        rows.append({"name": provider.name, "model": provider.model, "cooldown_seconds": remaining, **state})
    return rows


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

    if provider.name == "anthropic":
        return provider.url, {"x-api-key": provider.key, "anthropic-version": "2023-06-01"}, None, {
            "model": provider.model, "max_tokens": max_tokens, "stream": True,
            "messages": [{"role": "user", "content": prompt}],
        }
    if provider.name == "ollama":
        return provider.url, {}, None, {
            "model": provider.model, "stream": True, "options": {"num_predict": max_tokens},
            "messages": [{"role": "user", "content": prompt}],
        }
    headers = {"Authorization": f"Bearer {provider.key}"}
    token_limit = "max_tokens" if provider.name == "openrouter" else "max_completion_tokens"
    payload = {
        "model": provider.model, "stream": True,
        token_limit: max_tokens, "messages": [{"role": "user", "content": prompt}],
    }
    if provider.name == "openai":
        payload.update(store=False, stream_options={"include_usage": True})
    else:
        payload["temperature"] = 0.2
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
    if provider.name == "anthropic":
        event = data.get("type")
        details = data.get("delta") or {}
        usage = (data.get("message") or {}).get("usage") or data.get("usage") or {}
        text = details.get("text", "") if event == "content_block_delta" and details.get("type") == "text_delta" else ""
        reason = details.get("stop_reason") if event == "message_delta" else "stop" if event == "message_stop" else None
        return text, reason, {"prompt_tokens": usage.get("input_tokens"), "completion_tokens": usage.get("output_tokens")}
    if provider.name == "ollama":
        reason = data.get("done_reason", "stop") if data.get("done") else None
        return (data.get("message") or {}).get("content", ""), reason, {
            "prompt_tokens": data.get("prompt_eval_count"), "completion_tokens": data.get("eval_count"),
        }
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
        events = response.aiter_lines() if provider.name == "ollama" else sse_events(response)
        async for event in events:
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
            if reason in {"error", "SAFETY", "RECITATION", "content_filter", "refusal"}:
                raise GenerationUnavailable("A provider interrupted generation.", "provider_stopped")
            if reason in {"length", "MAX_TOKENS", "max_tokens"}:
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
    return reason


async def stream_answer(client, prompt, max_tokens=2048):
    providers = _select_providers()
    if not providers:
        record("generation_failure", "no_provider_configured")
        raise GenerationUnavailable(NO_PROVIDER_MESSAGE, "no_provider_configured")

    started = monotonic()
    with measure("llm_ms"):
        try:
            with fail_after(setting("LDRP_GENERATION_SECONDS", 30, 120) or 30):
                for index, provider in enumerate(providers):
                    if _provider_state(provider)["open_until"] > monotonic():
                        continue
                    retries = setting("LDRP_PROVIDER_RETRIES", 1, 3) if index == len(providers) - 1 else 0
                    for attempt in range(retries + 1):
                        emitted = False
                        try:
                            async with aclosing(provider_tokens(client, provider, prompt, max_tokens)) as tokens:
                                first = ""
                                with fail_after(setting("LDRP_PROVIDER_FIRST_TOKEN_SECONDS", 8, 60) or 8):
                                    async for token in tokens:
                                        if token.strip():
                                            first = token
                                            break
                                if not first:
                                    raise GenerationUnavailable("The provider returned an empty answer.", "empty_output")
                                record("provider", provider.name)
                                record("provider_first_token_ms", round((monotonic() - started) * 1000, 2))
                                emitted = True
                                yield first
                                async for token in tokens:
                                    yield token
                            _provider_state(provider, success=True)
                            return
                        except (httpx.HTTPError, GenerationUnavailable, TimeoutError, ValueError) as exc:
                            reason = log_attempt_failure(provider, exc)
                            rate_limited = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429
                            retry_after = exc.response.headers.get("retry-after", "") if rate_limited else ""
                            cooldown = min(int(retry_after), 600) if retry_after.isascii() and retry_after.isdecimal() and len(retry_after) <= 5 else 0
                            if rate_limited or reason in {"authentication_or_permission", "billing_required"}:
                                cooldown = cooldown or 30
                            _provider_state(provider, success=False, reason=reason, cooldown=cooldown)
                            if emitted:
                                raise GenerationUnavailable("Generation was interrupted. Please try again.") from None
                            if attempt < retries and (isinstance(exc, (httpx.TransportError, TimeoutError))
                                                      or reason == "upstream_unavailable"):
                                await asyncio.sleep(0.25 * 2**attempt)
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
