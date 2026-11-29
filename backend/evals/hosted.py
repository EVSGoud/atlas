"""Which model server an eval talks to: the local Ollama (the default) or a hosted one.

    --provider openai_compatible --base-url https://api.groq.com/openai/v1 --api-key-env GROQ_API_KEY

The key is read from that environment variable and goes nowhere else: not into the result files, not into the log.
"""
import argparse
import os
from pathlib import Path

from atlas.infra.llm.providers import ModelConfig

LOCAL = "ollama"


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--provider", default=LOCAL, choices=[LOCAL, "openai_compatible", "openai", "gemini", "anthropic"])
    p.add_argument("--api-key-env", default="", help="the environment variable holding the key (hosted models)")


def key_from(env_name: str, provider: str) -> str:
    if provider == LOCAL:
        return ""
    if not env_name:
        raise SystemExit(f"--api-key-env is needed for --provider {provider}")
    key = os.environ.get(env_name, "")
    if not key:
        raise SystemExit(f"${env_name} is not set in this shell")
    return key


def config(provider: str, model: str, base_url: str, api_key: str, **local: object) -> ModelConfig:
    """`local` are the Ollama-only settings (context window, keep-alive, temperature, thinking); a hosted model ignores them."""
    if provider == LOCAL:
        return ModelConfig(provider=provider, model=model, base_url=base_url, timeout_s=300, **local)  # type: ignore[arg-type]
    return ModelConfig(provider=provider, model=model, base_url=base_url, api_key=api_key, timeout_s=120)


def scrub(text: str) -> str:
    """Results are kept in the repository: nothing in them may name the person who ran them or their computer."""
    home = str(Path.home())
    for form in (home.replace("\\", "\\\\"), home, home.replace("\\", "/")):     # as JSON escapes it, as is, with slashes
        text = text.replace(form, "~")
    return text
