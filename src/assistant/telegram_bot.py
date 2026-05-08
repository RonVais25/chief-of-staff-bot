"""
Telegram bot — message handlers, commands, whitelist auth.
"""
from __future__ import annotations

import logging
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from assistant.config import settings

logger = logging.getLogger(__name__)

MAX_MESSAGE_LEN = 4000


# ── Auth helpers ──────────────────────────────────────────────────────────────

def _is_allowed(user_id: int) -> bool:
    return user_id in settings.allowed_user_ids


async def _reject(update: Update) -> None:
    if update.message:
        await update.message.reply_text("Access denied.")


# ── User row helper ───────────────────────────────────────────────────────────

async def _ensure_user(telegram_id: int) -> int:
    """Get or create a User row; return internal user_id."""
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import User

    async with get_session() as session:
        result = await session.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalar_one_or_none()
        if user is None:
            user = User(telegram_id=telegram_id, timezone=settings.TIMEZONE)
            session.add(user)
            await session.flush()
        return user.id


# ── Message sending helpers ───────────────────────────────────────────────────

async def _send_long(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    """Split text into ≤MAX_MESSAGE_LEN chunks and send sequentially."""
    if not text:
        text = "(no response)"
    for i in range(0, len(text), MAX_MESSAGE_LEN):
        chunk = text[i : i + MAX_MESSAGE_LEN]
        await update.message.reply_text(chunk)


async def _send_pending_keyboards(bot, chat_id: int, user_id: int) -> None:
    """Find new PendingActions (telegram_message_id is None) and send confirmation keyboards."""
    from sqlalchemy import select
    from assistant.storage.db import get_session
    from assistant.storage.models import PendingAction
    from assistant.confirmations import send_confirmation_message

    async with get_session() as session:
        result = await session.execute(
            select(PendingAction)
            .where(PendingAction.user_id == user_id)
            .where(PendingAction.resolved == False)  # noqa: E712
            .where(PendingAction.telegram_message_id == None)  # noqa: E711
            .order_by(PendingAction.created_at.asc())
        )
        pending = result.scalars().all()

    for pa in pending:
        try:
            msg_id = await send_confirmation_message(
                bot=bot,
                chat_id=chat_id,
                pending_action_id=pa.id,
                description=pa.description,
            )
            async with get_session() as session:
                r = await session.execute(select(PendingAction).where(PendingAction.id == pa.id))
                row = r.scalar_one_or_none()
                if row:
                    row.telegram_message_id = msg_id
        except Exception as exc:
            logger.warning("Failed to send confirmation keyboard for PA #%s: %s", pa.id, exc)


# ── Core message handler ──────────────────────────────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return

    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    user_id = await _ensure_user(telegram_id)

    # Show typing indicator
    await context.bot.send_chat_action(
        chat_id=update.effective_chat.id, action=ChatAction.TYPING
    )

    text = update.message.text or ""
    ws_override = context.user_data.get("web_search_override")

    from assistant.agent_loop import handle_user_turn
    reply = await handle_user_turn(user_id, text, telegram_id=telegram_id, enable_web_search=ws_override)
    await _send_long(update, context, reply)
    await _send_pending_keyboards(context.bot, update.effective_chat.id, user_id)


# ── Voice message handler ─────────────────────────────────────────────────────

async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return

    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    if not settings.ENABLE_VOICE:
        await update.message.reply_text("Voice messages are not enabled. Set ENABLE_VOICE=true.")
        return

    try:
        from assistant.voice.transcribe import transcribe
        voice = update.message.voice
        file = await context.bot.get_file(voice.file_id)
        ogg_bytes = bytes(await file.download_as_bytearray())
        text = await transcribe(ogg_bytes)
    except Exception as exc:
        logger.error("Transcription failed: %s", exc)
        await update.message.reply_text("Sorry, I couldn't transcribe that voice message.")
        return

    if not text.strip():
        await update.message.reply_text("I didn't catch that — the voice message was empty or inaudible.")
        return

    user_id = await _ensure_user(telegram_id)
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    from assistant.agent_loop import handle_user_turn
    reply = await handle_user_turn(user_id, text, telegram_id=telegram_id)

    # Check user preference for voice replies
    voice_reply = context.user_data.get("voice_reply", False)
    if voice_reply:
        try:
            from assistant.voice.synthesize import synthesize
            wav_bytes = await synthesize(reply)
            await update.message.reply_voice(voice=wav_bytes)
            return
        except Exception as exc:
            logger.warning("TTS failed, falling back to text: %s", exc)

    await _send_long(update, context, reply)
    await _send_pending_keyboards(context.bot, update.effective_chat.id, user_id)


# ── Photo handler ─────────────────────────────────────────────────────────────

async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return

    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    user_id = await _ensure_user(telegram_id)
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    try:
        from assistant.utils.attachments import download_telegram_file, build_content_blocks
        caption = update.message.caption or "Tell me about this attachment."

        # Largest photo size
        photo = update.message.photo[-1]
        photo_bytes = await download_telegram_file(context.bot, photo.file_id)
        if photo_bytes is None:
            await update.message.reply_text("That file is too large for me — keep it under 15 MB please.")
            return

        content_blocks = build_content_blocks(text=caption, photos=[photo_bytes], pdfs=[])
    except Exception as exc:
        logger.error("Photo handling failed: %s", exc)
        await update.message.reply_text("Sorry, I couldn't process that photo.")
        return

    from assistant.agent_loop import handle_user_turn
    reply = await handle_user_turn(user_id, content_blocks, telegram_id=telegram_id)
    await _send_long(update, context, reply)
    await _send_pending_keyboards(context.bot, update.effective_chat.id, user_id)


# ── PDF document handler ──────────────────────────────────────────────────────

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return

    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    doc = update.message.document
    if not doc:
        return

    mime = doc.mime_type or ""
    if mime != "application/pdf":
        await update.message.reply_text(
            "I only support PDF documents and photos. "
            "Please send a PDF file or a photo."
        )
        return

    user_id = await _ensure_user(telegram_id)
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    try:
        from assistant.utils.attachments import download_telegram_file, build_content_blocks
        caption = update.message.caption or "Tell me about this document."

        pdf_bytes = await download_telegram_file(context.bot, doc.file_id)
        if pdf_bytes is None:
            await update.message.reply_text("That file is too large for me — keep it under 15 MB please.")
            return

        content_blocks = build_content_blocks(text=caption, photos=[], pdfs=[pdf_bytes])
    except Exception as exc:
        logger.error("Document handling failed: %s", exc)
        await update.message.reply_text("Sorry, I couldn't process that document.")
        return

    from assistant.agent_loop import handle_user_turn
    reply = await handle_user_turn(user_id, content_blocks, telegram_id=telegram_id)
    await _send_long(update, context, reply)
    await _send_pending_keyboards(context.bot, update.effective_chat.id, user_id)


# ── Inline confirmation callback ──────────────────────────────────────────────

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return

    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await query.answer("Access denied.")
        return

    await query.answer()

    data = query.data or ""
    parts = data.split(":", 1)
    action = parts[0]
    pa_id_str = parts[1] if len(parts) > 1 else ""

    if not pa_id_str.isdigit():
        await query.edit_message_text("Invalid confirmation data.")
        return

    pa_id = int(pa_id_str)

    from assistant.confirmations import handle_confirmation_callback
    result_text = await handle_confirmation_callback(
        action=action,
        pending_action_id=pa_id,
        update=update,
        context=context,
    )

    if result_text:
        await query.edit_message_text(result_text)


# ── Commands ──────────────────────────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return
    await _ensure_user(telegram_id)
    await update.message.reply_text(
        "Hi! I'm your personal AI chief of staff. Send me a message to get started.\n\n"
        "Type /help to see what I can do."
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update.effective_user.id):
        await _reject(update)
        return
    text = (
        "Commands:\n"
        "/today — tasks, reminders, and today's events\n"
        "/inbox — Gmail triage summary\n"
        "/followups — Reply Zero lists\n"
        "/contacts — saved contacts\n"
        "/usage — today's API spend\n"
        "/websearch on|off — toggle web search\n"
        "/quiet HH:MM HH:MM — set quiet hours\n\n"
        "Just chat naturally to manage tasks, set reminders, or ask anything."
    )
    await update.message.reply_text(text)


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    user_id = await _ensure_user(telegram_id)

    from assistant.tools.tasks import _list_tasks
    from assistant.tools.reminders import _list_reminders

    tasks = await _list_tasks(user_id=user_id, filter="open")
    reminders = await _list_reminders(user_id=user_id)

    # Calendar events if enabled
    events_text = ""
    if settings.ENABLE_CALENDAR:
        try:
            from assistant.tools.calendar_tools import _get_calendar_events
            import datetime
            today = datetime.date.today().isoformat()
            events_text = await _get_calendar_events(user_id=user_id, date=today)
        except Exception:
            events_text = "(calendar unavailable)"

    reply = f"**Tasks**\n{tasks}\n\n**Reminders**\n{reminders}"
    if events_text:
        reply += f"\n\n**Today's Events**\n{events_text}"

    await _send_long(update, context, reply)


async def cmd_inbox(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    if not settings.ENABLE_GMAIL:
        await update.message.reply_text("Gmail is not enabled. Set ENABLE_GMAIL=true.")
        return

    loading_msg = await update.message.reply_text("Loading inbox…")

    user_id = await _ensure_user(telegram_id)

    try:
        # ── Try local DB first (populated by hourly triage) ──────────────
        from assistant.tools.email_tools import _list_recent_emails
        db_result = await _list_recent_emails(user_id, filter="unread")

        if db_result != "No emails found.":
            # DB has triaged emails — show them
            reply = f"📬 *Unread emails* (triaged):\n\n{db_result}\n\n_Reply with the email # to read it. e.g. \"Read email 5\"_"
        else:
            # DB empty — fetch live from Gmail
            from assistant.integrations.gmail import get_gmail_client
            gmail = get_gmail_client()
            if gmail is None:
                await loading_msg.edit_text(
                    "❌ Gmail not connected. Try sending me any message to trigger re-authentication."
                )
                return

            refs = await gmail.list_new_messages(max_results=15)
            if not refs:
                await loading_msg.edit_text("✅ Inbox zero — no unread messages!")
                return

            # Fetch metadata for each message (fast: headers only)
            label_map = {
                "urgent": "🔴", "reply_needed": "💬", "newsletter": "📰",
                "notification": "🔔", "fyi": "ℹ️",
            }
            lines = [f"📬 *{len(refs)} unread email(s)* (live from Gmail):\n"]
            for i, ref in enumerate(refs[:10], 1):
                try:
                    msg = await gmail.get_message(ref["id"])
                    headers = gmail.parse_headers(msg)
                    from_raw = headers.get("from", "?")
                    # Strip angle-bracket email, keep display name
                    from_name = from_raw.split("<")[0].strip().strip('"') or from_raw
                    subject = headers.get("subject", "(no subject)")
                    lines.append(f"{i}\\. {from_name[:28]} — {subject[:45]}")
                except Exception:
                    lines.append(f"{i}\\. (could not load)")

            if len(refs) > 10:
                lines.append(f"\n_…and {len(refs) - 10} more_")
            lines.append("\n_Triage runs hourly. Ask me to check your inbox to read specifics._")
            reply = "\n".join(lines)

        await loading_msg.edit_text(reply, parse_mode="Markdown")

    except Exception as exc:
        logger.error("cmd_inbox error: %s", exc, exc_info=True)
        await loading_msg.edit_text(f"❌ Inbox error: {exc}")


async def cmd_followups(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    user_id = await _ensure_user(telegram_id)

    try:
        from assistant.tools.followup_tools import _list_followups
        i_owe = await _list_followups(user_id=user_id, direction="i_owe")
        owed = await _list_followups(user_id=user_id, direction="owed_to_me")
        reply = f"**I owe replies:**\n{i_owe}\n\n**Owed to me:**\n{owed}"
    except Exception as exc:
        reply = f"Follow-ups unavailable: {exc}"

    await _send_long(update, context, reply)


async def cmd_usage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    user_id = await _ensure_user(telegram_id)

    try:
        from assistant.usage import today_usage
        data = await today_usage(user_id)
        cap = settings.DAILY_SPEND_CAP_USD
        cost = data.get("cost_usd", 0.0)
        pct = (cost / cap * 100) if cap else 0
        reply = (
            f"Today: ${cost:.4f} used "
            f"(${cap:.2f} cap, {pct:.0f}% used)\n"
            f"Input {data.get('input_tokens', 0):,} tokens, "
            f"Output {data.get('output_tokens', 0):,} tokens"
        )
    except Exception as exc:
        reply = f"Usage data unavailable: {exc}"

    await update.message.reply_text(reply)


async def cmd_websearch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    args = context.args or []
    if not args or args[0].lower() not in ("on", "off"):
        await update.message.reply_text("Usage: /websearch on|off")
        return

    state = args[0].lower() == "on"
    context.user_data["web_search_override"] = state
    await update.message.reply_text(f"Web search {'enabled' if state else 'disabled'}.")


async def cmd_quiet(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_id = update.effective_user.id
    if not _is_allowed(telegram_id):
        await _reject(update)
        return

    args = context.args or []
    if args and args[0].lower() == "off":
        user_id = await _ensure_user(telegram_id)
        from assistant.agent_loop import handle_user_turn
        reply = await handle_user_turn(user_id, "Set quiet hours to off", telegram_id=telegram_id)
        await update.message.reply_text(reply)
        return

    if len(args) != 2:
        await update.message.reply_text("Usage: /quiet HH:MM HH:MM  (start end) or /quiet off")
        return

    user_id = await _ensure_user(telegram_id)
    from assistant.agent_loop import handle_user_turn
    reply = await handle_user_turn(
        user_id,
        f"Set quiet hours from {args[0]} to {args[1]}",
        telegram_id=telegram_id,
    )
    await update.message.reply_text(reply)


# ── Application factory ───────────────────────────────────────────────────────

def build_application() -> Application:
    app = Application.builder().token(settings.TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler("inbox", cmd_inbox))
    app.add_handler(CommandHandler("followups", cmd_followups))
    app.add_handler(CommandHandler("usage", cmd_usage))
    app.add_handler(CommandHandler("websearch", cmd_websearch))
    app.add_handler(CommandHandler("quiet", cmd_quiet))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.PDF, handle_document))
    app.add_handler(CallbackQueryHandler(handle_callback))

    return app
