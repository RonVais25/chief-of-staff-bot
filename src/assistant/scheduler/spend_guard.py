"""Daily spend cap guard — wraps background jobs. Full implementation Phase 20."""
from __future__ import annotations

import logging
from typing import Awaitable, Callable

logger = logging.getLogger(__name__)


async def guard(job_name: str, user_id: int, fn: Callable[[], Awaitable]) -> None:
    """Run fn() unless the daily spend cap is exceeded for user_id."""
    try:
        from assistant.usage import is_over_cap
        if await is_over_cap(user_id):
            logger.warning("Spend cap reached — skipping %s for user %s", job_name, user_id)
            return
    except Exception:
        pass  # usage module may not be ready yet
    await fn()
