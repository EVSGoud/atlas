"""Run the API: `python -m atlas.api`.

ATLAS_LLM=scripted (default) uses the offline flight-delay demo world.
ATLAS_LLM=anthropic uses Claude (needs ANTHROPIC_API_KEY and `pip install .[anthropic]`).
A demo account is created: demo@atlas.local / demo-password-123
"""
import os

import uvicorn

from atlas.api.app import create_app
from atlas.auth.service_auth import AuthService
from atlas.demo.flight import USER, build


def main() -> None:
    llm = None
    if os.getenv("ATLAS_LLM", "scripted") == "anthropic":
        from atlas.llm.base import AnthropicLLM
        llm = AnthropicLLM()
    assistant, _, vault = build(llm)
    auth = AuthService()
    demo = auth.register("demo@atlas.local", "demo-password-123")
    # the demo world's connected apps belong to this account
    for ref in ("google-mail", "google-calendar"):
        vault.connect(demo.id, ref, f"tok-{ref}")
    assistant.memory[demo.id] = assistant.memory[USER]
    uvicorn.run(create_app(assistant, auth), host="127.0.0.1", port=int(os.getenv("PORT", "8000")))


if __name__ == "__main__":
    main()
