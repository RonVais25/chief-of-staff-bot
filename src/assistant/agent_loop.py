"""
Tool-use agent loop.

handle_user_turn(user_id, user_message) → str reply

Accepts user_message as either a str or a list of content blocks
(for multimodal messages from Phase 17).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Union

from assistant.claude_client import MODEL_SONNET, get_client
from assistant.config import settings
from assistant.storage.db import get_session
from assistant.storage.memory import get_recent_messages, save_message
from assistant.storage.models import Fact, User

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 10
SPEND_CAP_WARNING = (
    "Heads up — daily spend cap reached, my background jobs are paused until "
    "midnight {tz}. Your messages still go through."
)


async def handle_user_turn(
    user_id: int,
    user_message: Union[str, list[dict]],
    *,
    telegram_id: int | None = None,
    enable_web_search: bool | None = None,
) -> str:
    """
    Run the full agent loop for one user turn.

    Args:
        user_id: internal DB user id
        user_message: text string or list of content blocks (multimodal)
        telegram_id: used only on first message to auto-create User row
    """
    # ── Ensure User row exists ─────────────────────────────────────────────
    user = await _get_or_create_user(user_id, telegram_id)

    # ── Spend cap check ────────────────────────────────────────────────────
    cap_warning = ""
    try:
        from assistant.usage import is_over_cap
        if await is_over_cap(user_id):
            cap_warning = SPEND_CAP_WARNING.format(tz=user.timezone)
    except Exception:
        pass  # usage module may not be fully wired yet

    # ── Build system prompt ────────────────────────────────────────────────
    system = await _build_system_prompt(user)

    # ── Load recent conversation + persist user turn ───────────────────────
    recent = await get_recent_messages(user_id, limit=20)

    # Persist the incoming message
    if isinstance(user_message, str):
        persist_content: Union[str, dict] = user_message
    else:
        persist_content = {
            "text": next(
                (b["text"] for b in user_message if b.get("type") == "text"), ""
            ),
            "attachment_summary": _summarise_blocks(user_message),
        }
    await save_message(user_id, "user", persist_content)

    # Build content for the API
    if isinstance(user_message, str):
        api_content: Union[str, list] = user_message
    else:
        api_content = user_message

    messages: list[dict] = recent + [{"role": "user", "content": api_content}]

    # ── Load tool registry ─────────────────────────────────────────────────
    try:
        from assistant.tools.registry import build_registry
        registry = build_registry()
        tools = registry.as_anthropic_tools()
    except Exception as exc:
        logger.warning("Tool registry not available: %s", exc)
        registry = None
        tools = []

    # Prepend server-side web search tool if enabled (per-session override takes precedence)
    web_search_on = enable_web_search if enable_web_search is not None else settings.ENABLE_WEB_SEARCH
    if web_search_on:
        tools = [{"type": "web_search_20250305", "name": "web_search"}] + tools

    # ── Main tool-use loop ─────────────────────────────────────────────────
    client = get_client()
    iterations = 0
    final_reply = ""

    while iterations < MAX_TOOL_ITERATIONS:
        iterations += 1
        response = await client.run(
            messages=messages,
            system=system,
            tools=tools or None,
            model=MODEL_SONNET,
        )

        # Record usage
        try:
            from assistant.usage import record_usage
            await record_usage(user_id, response, MODEL_SONNET)
        except Exception:
            pass

        # Accumulate assistant content
        assistant_content = response.content

        if response.stop_reason == "end_turn":
            # Extract text from response
            for block in assistant_content:
                if hasattr(block, "type") and block.type == "text":
                    final_reply = block.text
                elif isinstance(block, dict) and block.get("type") == "text":
                    final_reply = block.get("text", "")
            break

        if response.stop_reason == "tool_use":
            # Add assistant message with tool calls to history
            messages.append({"role": "assistant", "content": assistant_content})

            # Execute each tool call
            tool_results: list[dict] = []
            for block in assistant_content:
                block_type = block.type if hasattr(block, "type") else block.get("type")
                if block_type == "tool_use":
                    tool_id = block.id if hasattr(block, "id") else block.get("id")
                    tool_name = block.name if hasattr(block, "name") else block.get("name")
                    tool_input = block.input if hasattr(block, "input") else block.get("input", {})

                    result_str = await _dispatch_tool(registry, tool_name, tool_input, user_id)
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": tool_id,
                        "content": result_str,
                    })

                elif block_type in ("server_tool_use", "web_search_tool_result"):
                    # Native server-side tools (Phase 18) — Anthropic handles them;
                    # we just log and pass them through in the message history.
                    logger.debug("Server tool block: %s", block_type)

            messages.append({"role": "user", "content": tool_results})
            continue

        # Any other stop reason (e.g. max_tokens) — grab text and exit
        for block in assistant_content:
            if hasattr(block, "type") and block.type == "text":
                final_reply = block.text
                break
        break

    else:
        # Hit the iteration cap
        final_reply = (
            "I hit my tool-use limit on that request. "
            "Could you break it into smaller steps?"
        )
        logger.warning("Agent loop hit %d-iteration cap for user %s", MAX_TOOL_ITERATIONS, user_id)

    # ── Persist assistant reply ────────────────────────────────────────────
    await save_message(user_id, "assistant", final_reply)

    if cap_warning:
        return cap_warning + "\n\n" + final_reply
    return final_reply


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _get_or_create_user(user_id: int, telegram_id: int | None) -> User:
    from sqlalchemy import select

    async with get_session() as session:
        result = await session.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if user is None and telegram_id is not None:
            user = User(id=user_id, telegram_id=telegram_id, timezone=settings.TIMEZONE)
            session.add(user)
            await session.flush()
            await session.refresh(user)
    # Return a detached copy — fine for reading attributes
    if user is None:
        # Fallback stub so the loop still runs even without a row
        user = User(id=user_id, telegram_id=telegram_id or 0, timezone=settings.TIMEZONE)
    return user


async def _build_system_prompt(user: User) -> str:
    now = datetime.now(timezone.utc).strftime("%A, %d %B %Y %H:%M UTC")
    tz = user.timezone or settings.TIMEZONE

    # Load recent facts
    try:
        async with get_session() as session:
            from sqlalchemy import select
            result = await session.execute(
                select(Fact)
                .where(Fact.user_id == user.id)
                .order_by(Fact.created_at.desc())
                .limit(30)
            )
            facts = result.scalars().all()
        facts_block = "\n".join(f"• {f.content}" for f in facts) if facts else "(none yet)"
    except Exception:
        facts_block = "(unavailable)"

    style = user.writing_style_summary or ""

    prompt = f"""You are a personal AI chief of staff. Today is {now}. The user's timezone is {tz}.

Your job:
- Capture tasks and reminders proactively — don't ask, just do.
- Use tools to get things done rather than describing what you would do.
- Be concise. The user reads this on a phone.
- For any action that sends a message, deletes data, or creates external records, always use the confirmation system rather than executing directly.
- Quiet hours apply to proactive outbound messages. User-initiated replies always go through.

Integrations active on this account:
- set_reminder: automatically mirrors every reminder to iCloud Reminders (Apple Reminders app) in addition to firing a Telegram alert. The user WILL see it in their Apple Reminders app.
- Tasks, contacts, follow-ups, and memory are stored locally.
{f"- Google Calendar is connected (list_events, create_event, delete_event)." if settings.ENABLE_CALENDAR else ""}
{f"- Gmail is connected (list_recent_emails, draft_reply, send_draft, etc.)." if settings.ENABLE_GMAIL else ""}

Known facts about the user:
{facts_block}
"""

    if style:
        prompt += f"\nUser's writing style (use when drafting emails/replies):\n{style}\n"

    if settings.ENABLE_WEB_SEARCH:
        prompt += (
            "\nYou can search the web with the web_search tool when the user asks about "
            "current events, weather, prices, opening hours, flight status, or anything "
            "time-sensitive. Prefer search over guessing."
        )

    return prompt.strip()


async def _dispatch_tool(registry, tool_name: str, tool_input: dict, user_id: int) -> str:
    if registry is None:
        return f"Tool registry unavailable — cannot run {tool_name}."
    try:
        return await registry.dispatch(tool_name, tool_input, user_id)
    except Exception as exc:
        logger.error("Tool %s raised: %s", tool_name, exc, exc_info=True)
        return f"Error running {tool_name}: {exc}"


def _summarise_blocks(blocks: list[dict]) -> str:
    photos = sum(1 for b in blocks if b.get("type") == "image")
    pdfs = sum(1 for b in blocks if b.get("type") == "document")
    parts = []
    if photos:
        parts.append(f"{photos} photo{'s' if photos > 1 else ''}")
    if pdfs:
        parts.append(f"{pdfs} PDF{'s' if pdfs > 1 else ''}")
    return ", ".join(parts) if parts else ""
