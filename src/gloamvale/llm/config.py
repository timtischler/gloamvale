"""Per-player LLM configuration: provider, model, effort and connection settings."""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from typing import Any

PROVIDERS = ("openai", "xai", "anthropic", "nous", "mock")
PROVIDER_ALIASES = {"grok": "xai", "x.ai": "xai", "claude": "anthropic", "hermes": "nous", "nousresearch": "nous"}

# Connection defaults per provider. Any of these can be overridden in [providers.<name>]
# of a game config, or per player.
PROVIDER_DEFAULTS: dict[str, dict[str, Any]] = {
    "openai": {"api_key_env": "OPENAI_API_KEY", "base_url": None, "max_output_tokens": 16000},
    "xai": {"api_key_env": "XAI_API_KEY", "base_url": "https://api.x.ai/v1", "max_output_tokens": 16000},
    "anthropic": {"api_key_env": "ANTHROPIC_API_KEY", "base_url": None, "max_output_tokens": 16000},
    "nous": {
        "api_key_env": "NOUS_API_KEY",
        "base_url": "https://inference-api.nousresearch.com/v1",
        "max_output_tokens": 12000,
    },
    "mock": {"api_key_env": None, "base_url": None, "max_output_tokens": 0},
}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    # Reasoning effort, passed in the provider's own vocabulary:
    #   openai:    none | minimal | low | medium | high | xhigh | max  -> reasoning_effort
    #   xai:       none | low | medium | high | xhigh (model dependent) -> reasoning_effort
    #   anthropic: low | medium | high | xhigh | max                  -> output_config.effort
    #   nous:      none | low | medium | high  -> Hermes thinking off/on (via system prompt)
    # None or "default" sends nothing and lets the provider decide.
    effort: str | None = None
    api_key_env: str | None = None
    base_url: str | None = None
    max_output_tokens: int | None = None
    timeout_seconds: float = 300.0
    max_retries: int = 2  # transport retries inside the SDK
    temperature: float | None = None  # leave unset for reasoning models
    refusal_fallbacks: bool = True  # Anthropic: server-side refusal fallback on supported models
    # Anthropic: thinking display. "summarized" returns a readable summary of the model's
    # adaptive thinking (logged for spectators); "omitted" returns none. Set to "" to send
    # no thinking parameter at all (needed for pre-4.6 models).
    thinking_display: str = "summarized"
    extra_body: dict[str, Any] = field(default_factory=dict)  # passed through verbatim

    @property
    def effort_value(self) -> str | None:
        if self.effort is None:
            return None
        value = str(self.effort).strip().lower()
        return None if value in ("", "default", "auto") else value

    def label(self) -> str:
        effort = self.effort_value or "default"
        return f"{self.provider}/{self.model} (effort {effort})"

    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) if self.api_key_env else None


def normalize_provider(name: str) -> str:
    key = name.strip().lower()
    key = PROVIDER_ALIASES.get(key, key)
    if key not in PROVIDERS:
        raise ConfigError(f"Unknown provider {name!r}. Use one of: {', '.join(PROVIDERS)}.")
    return key


def build_llm_config(spec: dict[str, Any], provider_overrides: dict[str, dict[str, Any]] | None = None) -> LLMConfig:
    """Merge provider defaults, [providers.<name>] overrides and the player's own settings."""
    if "provider" not in spec or "model" not in spec:
        raise ConfigError("Each LLM player needs 'provider' and 'model'.")
    provider = normalize_provider(str(spec["provider"]))
    merged: dict[str, Any] = dict(PROVIDER_DEFAULTS[provider])
    merged.update((provider_overrides or {}).get(provider, {}))
    allowed = set(LLMConfig.__dataclass_fields__)
    for key, value in spec.items():
        if key in allowed:
            merged[key] = value
    merged["provider"] = provider
    unknown = set(merged) - allowed
    if unknown:
        raise ConfigError(f"Unknown LLM setting(s): {', '.join(sorted(unknown))}")
    return LLMConfig(**merged)


def with_overrides(config: LLMConfig, **changes: Any) -> LLMConfig:
    return replace(config, **changes)
