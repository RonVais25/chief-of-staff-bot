"""
Gmail integration via OAuth2 (shares credentials.json with Google Calendar).
"""
from __future__ import annotations

import asyncio
import base64
import logging
from typing import Optional

from assistant.config import settings

logger = logging.getLogger(__name__)

_client: "GmailClient | None" = None


class GmailClient:
    def __init__(self, creds) -> None:
        from googleapiclient.discovery import build
        self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)

    async def list_new_messages(self, max_results: int = 20) -> list[dict]:
        def _sync():
            resp = (
                self._service.users()
                .messages()
                .list(userId="me", q="in:inbox is:unread", maxResults=max_results)
                .execute()
            )
            return resp.get("messages", [])
        return await asyncio.to_thread(_sync)

    async def get_message(self, msg_id: str) -> dict:
        def _sync():
            return (
                self._service.users()
                .messages()
                .get(userId="me", id=msg_id, format="full")
                .execute()
            )
        return await asyncio.to_thread(_sync)

    async def get_thread(self, thread_id: str) -> dict:
        def _sync():
            return (
                self._service.users()
                .threads()
                .get(userId="me", id=thread_id, format="full")
                .execute()
            )
        return await asyncio.to_thread(_sync)

    async def search_messages(self, query: str, max_results: int = 20) -> list[dict]:
        def _sync():
            resp = (
                self._service.users()
                .messages()
                .list(userId="me", q=query, maxResults=max_results)
                .execute()
            )
            return resp.get("messages", [])
        return await asyncio.to_thread(_sync)

    async def create_draft(self, thread_id: str, to: str, subject: str, body: str) -> dict:
        import email.mime.text

        def _make_raw():
            msg = email.mime.text.MIMEText(body)
            msg["To"] = to
            msg["Subject"] = subject
            return base64.urlsafe_b64encode(msg.as_bytes()).decode()

        def _sync():
            return (
                self._service.users()
                .drafts()
                .create(
                    userId="me",
                    body={"message": {"threadId": thread_id, "raw": _make_raw()}},
                )
                .execute()
            )
        return await asyncio.to_thread(_sync)

    async def send_message(self, draft_id: str) -> dict:
        def _sync():
            return (
                self._service.users()
                .drafts()
                .send(userId="me", body={"id": draft_id})
                .execute()
            )
        return await asyncio.to_thread(_sync)

    async def archive_message(self, msg_id: str) -> None:
        def _sync():
            self._service.users().messages().modify(
                userId="me", id=msg_id,
                body={"removeLabelIds": ["INBOX"]},
            ).execute()
        await asyncio.to_thread(_sync)

    async def add_label(self, msg_id: str, label_name: str) -> None:
        def _sync():
            labels = self._service.users().labels().list(userId="me").execute()
            lid = next(
                (l["id"] for l in labels.get("labels", []) if l["name"] == label_name),
                None,
            )
            if lid:
                self._service.users().messages().modify(
                    userId="me", id=msg_id, body={"addLabelIds": [lid]},
                ).execute()
        await asyncio.to_thread(_sync)

    @staticmethod
    def parse_headers(msg: dict) -> dict:
        headers = {
            h["name"].lower(): h["value"]
            for h in msg.get("payload", {}).get("headers", [])
        }
        return {
            "from": headers.get("from", ""),
            "to": headers.get("to", ""),
            "subject": headers.get("subject", ""),
            "date": headers.get("date", ""),
        }

    @staticmethod
    def get_body_text(msg: dict) -> str:
        payload = msg.get("payload", {})

        def _extract(part):
            if part.get("mimeType") == "text/plain":
                data = part.get("body", {}).get("data", "")
                if data:
                    return base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
            for sub in part.get("parts", []):
                result = _extract(sub)
                if result:
                    return result
            return ""

        return _extract(payload)


def _load_gmail_creds():
    from assistant.integrations.google_calendar import _load_creds
    return _load_creds()


def get_gmail_client() -> Optional["GmailClient"]:
    global _client
    if _client is not None:
        return _client
    if not settings.ENABLE_GMAIL:
        return None
    try:
        creds = _load_gmail_creds()
        _client = GmailClient(creds)
        logger.info("Gmail client initialised")
        return _client
    except Exception as exc:
        logger.warning("Gmail unavailable: %s", exc)
        return None
