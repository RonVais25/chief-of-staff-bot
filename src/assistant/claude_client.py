"""Thin async wrapper around the Anthropic SDK."""
from __future__ import annotations

import logging
from typing import Any

import anthropic

from assistant.config import settings

logger = logging.getLogger(__name__)

# Model aliases used across the codebase
MODEL_SONNET = "claude-sonnet-4-6"
MODEL_OPUS = "claude-opus-4-7"
MODEL_HAIKU = "claude-haiku-4-5-20251001"


class ClaudeClient:
    def __init__(self) -> None:
        self._client = anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)

    async def run(
        self,
        messages: list[dict],
        system: str,
        tools: list[dict] | None = None,
        model: str = MODEL_SONNET,
        max_tokens: int = 4096,
    ) -> anthropic.types.Message:
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
        }
        if tools:
            kwargs["tools"] = tools
        response = await self._client.messages.create(**kwargs)
        logger.debug(
            "Claude %s → stop=%s in=%d out=%d",
            model,
            response.stop_reason,
            response.usage.input_tokens,
            response.usage.output_tokens,
        )
        return response

    async def classify(
        self,
        text: str,
        categories: list[str],
        model: str = MODEL_HAIKU,
    ) -> str:
        """
        One-shot classification. Returns one of `categories` or 'unknown'.
        """
        cats = ", ".join(categories)
        response = await self.run(
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"Classify the following text into exactly one of these categories: {cats}.\n"
                        "Reply with only the category name, nothing else.\n\n"
                        f"Text: {text}"
                    ),
                }
            ],
            system="You are a text classifier. Respond with exactly one category name.",
            model=model,
            max_tokens=32,
        )
        result = response.content[0].text.strip().lower()
        cats_lower = [c.lower() for c in categories]
        if result in cats_lower:
            return categories[cats_lower.index(result)]
        # Fuzzy fallback: match if category appears anywhere in the reply
        for c in categories:
            if c.lower() in result:
                return c
        return "unknown"


# Module-level singleton
_client: ClaudeClient | None = None


def get_client() -> ClaudeClient:
    global _client
    if _client is None:
        _client = ClaudeClient()
    return _client
