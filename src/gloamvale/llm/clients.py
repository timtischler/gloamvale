"""One small async client per provider. Each turns (system, user) text into reply text.

- OpenAI, xAI (Grok) and Nous Research use the OpenAI-compatible Chat Completions API
  through the ``openai`` SDK, each with its own base URL and quirks.
- Anthropic uses the official ``anthropic`` SDK and the Messages API.
- ``mock`` answers locally with no network, for tests and dry runs.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ..protocol import FatalPlayerError
from .config import ConfigError, LLMConfig


class LLMError(RuntimeError):
    pass


class LLMRefusal(LLMError):
    pass


class LLMFatalError(LLMError, FatalPlayerError):
    """Credentials, unknown model or invalid settings: retrying cannot help."""


# HTTP status codes that mean the request setup itself is wrong.
FATAL_STATUS = {400, 401, 403, 404}


def _fatal_if_setup_error(exc: Exception, config: LLMConfig) -> None:
    status = getattr(exc, "status_code", None)
    message = getattr(exc, "message", None) or str(exc)
    if status in FATAL_STATUS:
        raise LLMFatalError(f"{config.label()} -> HTTP {status}: {message}") from exc
    if isinstance(exc, TypeError) and "authentication" in message.lower():
        raise LLMFatalError(f"{config.label()} -> no credentials: {message}") from exc


@dataclass
class LLMResponse:
    text: str
    reasoning: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    stop_reason: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    errors: int = 0

    def add(self, response: LLMResponse) -> None:
        self.calls += 1
        self.input_tokens += response.input_tokens
        self.output_tokens += response.output_tokens


class LLMClient(ABC):
    def __init__(self, config: LLMConfig):
        self.config = config
        self.usage = Usage()

    async def complete(self, system: str, user: str) -> LLMResponse:
        try:
            response = await self._complete(system, user)
        except Exception as exc:
            self.usage.errors += 1
            _fatal_if_setup_error(exc, self.config)
            raise
        self.usage.add(response)
        return response

    @abstractmethod
    async def _complete(self, system: str, user: str) -> LLMResponse: ...


THINK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)

# Hermes models enable long-form reasoning through a system prompt rather than an API flag.
HERMES_THINKING_PROMPT = (
    "You are a deep thinking AI. You may use long chains of thought to consider the "
    "problem and deliberate with yourself before answering. Enclose your thoughts and "
    "internal monologue inside <think> </think> tags, and then give your answer."
)
HERMES_EFFORT_HINT = {
    "low": " Keep your thinking short: a few sentences.",
    "medium": " Think as much as the decision needs, but stay focused.",
    "high": " Think thoroughly before answering.",
}


def split_think_tags(text: str) -> tuple[str, str | None]:
    """Remove <think>...</think> blocks (and an unclosed leading one) from model text."""
    thoughts = [m.strip() for m in THINK_RE.findall(text)]
    cleaned = THINK_RE.sub("", text)
    lower = cleaned.lower()
    if "<think>" in lower:  # unclosed: everything after it is reasoning
        idx = lower.index("<think>")
        thoughts.append(cleaned[idx + 7 :].strip())
        cleaned = cleaned[:idx]
    if "</think>" in cleaned.lower():  # reasoning started before the visible text
        idx = cleaned.lower().rindex("</think>")
        thoughts.append(cleaned[:idx].strip())
        cleaned = cleaned[idx + 8 :]
    return cleaned.strip(), ("\n".join(t for t in thoughts if t) or None)


class OpenAICompatibleClient(LLMClient):
    """OpenAI, xAI and Nous Research via Chat Completions."""

    def __init__(self, config: LLMConfig):
        super().__init__(config)
        from openai import AsyncOpenAI

        key = config.api_key()
        if not key:
            raise ConfigError(
                f"{config.provider}: set the {config.api_key_env} environment variable "
                f"(or put it in a .env file) to use {config.model}."
            )
        self.client = AsyncOpenAI(
            api_key=key,
            base_url=config.base_url,
            timeout=config.timeout_seconds,
            max_retries=config.max_retries,
        )

    def _request(self, system: str, user: str) -> dict[str, Any]:
        c = self.config
        effort = c.effort_value
        kwargs: dict[str, Any] = {"model": c.model}
        if c.provider == "nous":
            thinking = effort not in (None, "none", "off", "minimal")
            if thinking:
                system = HERMES_THINKING_PROMPT + HERMES_EFFORT_HINT.get(effort or "", "") + "\n\n" + system
            if c.max_output_tokens:
                kwargs["max_tokens"] = c.max_output_tokens
        else:
            if effort is not None:
                kwargs["reasoning_effort"] = effort
            if c.max_output_tokens:
                kwargs["max_completion_tokens"] = c.max_output_tokens
        if c.temperature is not None:
            kwargs["temperature"] = c.temperature
        kwargs["messages"] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        if c.extra_body:
            kwargs["extra_body"] = dict(c.extra_body)
        return kwargs

    async def _complete(self, system: str, user: str) -> LLMResponse:
        resp = await self.client.chat.completions.create(**self._request(system, user))
        if not resp.choices:
            raise LLMError(f"{self.config.provider} returned no choices")
        choice = resp.choices[0]
        message = choice.message
        if getattr(message, "refusal", None):
            raise LLMRefusal(str(message.refusal))
        text, think = split_think_tags(message.content or "")
        if not text and choice.finish_reason == "length":
            raise LLMError(
                "used all its output tokens before writing a reply; lower this player's "
                "effort or raise max_output_tokens"
            )
        reasoning = getattr(message, "reasoning_content", None) or think
        usage = resp.usage
        return LLMResponse(
            text=text,
            reasoning=reasoning,
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            model=resp.model or self.config.model,
            stop_reason=choice.finish_reason,
        )


# Models that accept Anthropic's server-side refusal fallback ("default" routing).
ANTHROPIC_FALLBACK_MODELS = {
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
}
ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"
ANTHROPIC_EFFORTS = {"low", "medium", "high", "xhigh", "max"}


class AnthropicClient(LLMClient):
    def __init__(self, config: LLMConfig):
        super().__init__(config)
        import anthropic

        effort = config.effort_value
        if effort is not None and effort not in ANTHROPIC_EFFORTS:
            raise ConfigError(
                f"anthropic effort must be one of {sorted(ANTHROPIC_EFFORTS)} (or default), got {config.effort!r}"
            )
        kwargs: dict[str, Any] = {"timeout": config.timeout_seconds, "max_retries": config.max_retries}
        key = config.api_key()
        if key:
            kwargs["api_key"] = key
        if config.base_url:
            kwargs["base_url"] = config.base_url
        # Without a key the SDK also accepts an `ant auth login` profile.
        try:
            self.client = anthropic.AsyncAnthropic(**kwargs)
        except anthropic.AnthropicError as exc:
            raise ConfigError(
                f"anthropic: no credentials found. Run `ant auth login` or set "
                f"{config.api_key_env}. ({exc})"
            ) from exc

    async def _complete(self, system: str, user: str) -> LLMResponse:
        c = self.config
        kwargs: dict[str, Any] = {
            "model": c.model,
            "max_tokens": c.max_output_tokens or 16000,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if c.effort_value is not None:
            kwargs["output_config"] = {"effort": c.effort_value}
        if c.thinking_display:
            kwargs["thinking"] = {"type": "adaptive", "display": c.thinking_display}
        if c.temperature is not None:
            kwargs["temperature"] = c.temperature
        if c.extra_body:
            kwargs["extra_body"] = dict(c.extra_body)
        if c.refusal_fallbacks and c.model in ANTHROPIC_FALLBACK_MODELS:
            resp = await self.client.beta.messages.create(
                betas=[ANTHROPIC_FALLBACK_BETA], fallbacks="default", **kwargs
            )
        else:
            resp = await self.client.messages.create(**kwargs)
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise LLMRefusal(f"refused (category: {category})")
        text = "".join(b.text for b in resp.content if b.type == "text")
        if not text.strip() and resp.stop_reason == "max_tokens":
            raise LLMError(
                f"used all {kwargs['max_tokens']} output tokens thinking, before writing a reply; "
                "lower this player's effort or raise max_output_tokens"
            )
        thinking = "\n".join(
            b.thinking for b in resp.content if b.type == "thinking" and getattr(b, "thinking", "")
        )
        return LLMResponse(
            text=text.strip(),
            reasoning=thinking or None,
            input_tokens=resp.usage.input_tokens or 0,
            output_tokens=resp.usage.output_tokens or 0,
            model=resp.model,
            stop_reason=resp.stop_reason,
        )


def make_client(config: LLMConfig) -> LLMClient:
    if config.provider in ("openai", "xai", "nous"):
        return OpenAICompatibleClient(config)
    if config.provider == "anthropic":
        return AnthropicClient(config)
    if config.provider == "mock":
        from .mock import MockClient

        return MockClient(config)
    raise ConfigError(f"Unknown provider {config.provider!r}")
