"""Token usage recording and daily spend cap (Phase 20)."""
from __future__ import annotations

import datetime
import logging

logger = logging.getLogger(__name__)

# Approximate cost per million tokens (USD) — update as Anthropic pricing changes
_COST_PER_M = {
    "claude-sonnet-4-6":    {"input": 3.00,  "output": 15.00, "cache_read": 0.30,  "cache_write": 3.75},
    "claude-opus-4-7":      {"input": 15.00, "output": 75.00, "cache_read": 1.50,  "cache_write": 18.75},
    "claude-haiku-4-5-20251001": {"input": 0.80,  "output": 4.00,  "cache_read": 0.08,  "cache_write": 1.00},
}
_DEFAULT_COST = {"input": 3.00, "output": 15.00, "cache_read": 0.30, "cache_write": 3.75}

# Web search: $10 per 1000 uses
_SEARCH_COST_PER_USE = 0.010


def _usd(response, model: str) -> float:
    """Compute the approximate cost of one API response in USD."""
    rates = _COST_PER_M.get(model, _DEFAULT_COST)
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0.0

    inp = getattr(usage, "input_tokens", 0) or 0
    out = getattr(usage, "output_tokens", 0) or 0
    cr = getattr(usage, "cache_read_input_tokens", 0) or 0
    cw = getattr(usage, "cache_creation_input_tokens", 0) or 0

    # Search uses (web_search tool result blocks)
    searches = sum(
        1 for b in (getattr(response, "content", []) or [])
        if getattr(b, "type", None) == "web_search_tool_result"
        or (isinstance(b, dict) and b.get("type") == "web_search_tool_result")
    )

    cost = (
        inp * rates["input"] / 1_000_000
        + out * rates["output"] / 1_000_000
        + cr * rates["cache_read"] / 1_000_000
        + cw * rates["cache_write"] / 1_000_000
        + searches * _SEARCH_COST_PER_USE
    )
    return cost


async def record_usage(user_id: int, response, model: str) -> None:
    """Persist token counts to TokenUsage table."""
    from assistant.config import settings
    from assistant.storage.db import get_session
    from assistant.storage.models import TokenUsage
    import zoneinfo

    usage = getattr(response, "usage", None)
    if usage is None:
        return

    tz = zoneinfo.ZoneInfo(settings.TIMEZONE)
    date_local = datetime.datetime.now(tz).strftime("%Y-%m-%d")

    inp = getattr(usage, "input_tokens", 0) or 0
    out = getattr(usage, "output_tokens", 0) or 0
    cr = getattr(usage, "cache_read_input_tokens", 0) or 0
    cw = getattr(usage, "cache_creation_input_tokens", 0) or 0

    searches = sum(
        1 for b in (getattr(response, "content", []) or [])
        if getattr(b, "type", None) == "web_search_tool_result"
        or (isinstance(b, dict) and b.get("type") == "web_search_tool_result")
    )

    try:
        async with get_session() as session:
            row = TokenUsage(
                user_id=user_id,
                date_local=date_local,
                model=model,
                input_tokens=inp,
                output_tokens=out,
                cache_read_tokens=cr,
                cache_write_tokens=cw,
                search_count=searches,
            )
            session.add(row)
    except Exception as exc:
        logger.warning("record_usage failed: %s", exc)


async def daily_spend_usd(user_id: int) -> float:
    """Return the total estimated spend today in USD for this user."""
    from assistant.config import settings
    from assistant.storage.db import get_session
    from assistant.storage.models import TokenUsage
    from sqlalchemy import select
    import zoneinfo

    tz = zoneinfo.ZoneInfo(settings.TIMEZONE)
    date_local = datetime.datetime.now(tz).strftime("%Y-%m-%d")

    total = 0.0
    try:
        async with get_session() as session:
            result = await session.execute(
                select(TokenUsage)
                .where(TokenUsage.user_id == user_id)
                .where(TokenUsage.date_local == date_local)
            )
            rows = result.scalars().all()

        for row in rows:
            rates = _COST_PER_M.get(row.model, _DEFAULT_COST)
            total += (
                row.input_tokens * rates["input"] / 1_000_000
                + row.output_tokens * rates["output"] / 1_000_000
                + row.cache_read_tokens * rates["cache_read"] / 1_000_000
                + row.cache_write_tokens * rates["cache_write"] / 1_000_000
                + row.search_count * _SEARCH_COST_PER_USE
            )
    except Exception as exc:
        logger.warning("daily_spend_usd failed: %s", exc)

    return total


async def is_over_cap(user_id: int) -> bool:
    """Return True if today's estimated spend exceeds DAILY_SPEND_CAP_USD."""
    from assistant.config import settings
    spend = await daily_spend_usd(user_id)
    return spend >= settings.DAILY_SPEND_CAP_USD
