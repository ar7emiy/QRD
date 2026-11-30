"""Role -> model. One place decides which provider serves which agent.

- Gemini: ADK's native Gemini class (reads GOOGLE_API_KEY).
- Claude: ADK's native AnthropicLlm (Anthropic API, reads ANTHROPIC_API_KEY).
- OpenAI: ADK's LiteLlm connector (reads OPENAI_API_KEY).
"""
from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path

import yaml
from google.adk.models.anthropic_llm import AnthropicLlm
from google.adk.models.base_llm import BaseLlm
from google.adk.models.google_llm import Gemini
from google.adk.models.lite_llm import LiteLlm
from google.genai import types

from qrd.settings import load as load_settings

KEY_ENV = {"gemini": "GOOGLE_API_KEY", "anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}


@lru_cache(maxsize=4)
def model_config(config_dir: Path | None = None) -> dict:
    d = config_dir or load_settings().config_dir
    return yaml.safe_load((d / "models.yaml").read_text(encoding="utf-8"))


def model_for_role(role: str) -> str:
    override = os.environ.get(f"QRD_MODEL_{role.upper()}")
    return override or model_config()["roles"][role]


def price(model: str) -> dict:
    try:
        return model_config()["models"][model]
    except KeyError:
        raise KeyError(f"Model {model!r} has no price in config/models.yaml; add it before use") from None


def build(model: str) -> BaseLlm:
    cfg = price(model)
    max_out = model_config()["max_output_tokens"]
    provider = cfg["provider"]
    if provider == "gemini":
        # 503 "high demand" is common on new Gemini models; back off and retry. 429 quota errors
        # are not retried: they do not clear within a run.
        return Gemini(model=model, retry_options=types.HttpRetryOptions(
            attempts=5, initial_delay=2.0, max_delay=60.0, http_status_codes=[408, 500, 502, 503, 504]))
    if provider == "anthropic":
        return AnthropicLlm(model=model, max_tokens=max_out)
    if provider == "openai":
        return LiteLlm(model=f"openai/{model}", max_completion_tokens=max_out)
    raise ValueError(f"Unknown provider {provider}")


def generate_config(role: str) -> types.GenerateContentConfig | None:
    """Output cap and reasoning level for Gemini roles (other providers get theirs in build())."""
    model = model_for_role(role)
    if price(model)["provider"] != "gemini":
        return None
    cfg = model_config()
    level = (cfg.get("gemini_thinking") or {}).get(role)
    return types.GenerateContentConfig(
        max_output_tokens=int(cfg["max_output_tokens"]),
        thinking_config=types.ThinkingConfig(thinking_level=level.upper()) if level else None)


def missing_keys(models: list[str]) -> list[str]:
    need = {KEY_ENV[price(m)["provider"]] for m in models}
    return sorted(k for k in need if not os.environ.get(k))
