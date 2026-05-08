"""
Google Calendar integration via OAuth2.
Scopes cover both Calendar and Gmail so one credentials.json handles both.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from assistant.config import settings

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
]

_client: "GoogleCalendarClient | None" = None


class GoogleCalendarClient:
    def __init__(self, creds) -> None:
        from googleapiclient.discovery import build
        self._service = build("calendar", "v3", credentials=creds, cache_discovery=False)
        self._creds = creds

    async def list_events(self, start: str, end: str, calendar_id: str = "primary") -> list[dict]:
        def _sync():
            time_min = f"{start}T00:00:00Z" if "T" not in start else start
            time_max = f"{end}T23:59:59Z" if "T" not in end else end
            resp = (
                self._service.events()
                .list(
                    calendarId=calendar_id,
                    timeMin=time_min,
                    timeMax=time_max,
                    singleEvents=True,
                    orderBy="startTime",
                    maxResults=50,
                )
                .execute()
            )
            return resp.get("items", [])
        return await asyncio.to_thread(_sync)

    async def get_event(self, event_id: str, calendar_id: str = "primary") -> dict:
        def _sync():
            return self._service.events().get(calendarId=calendar_id, eventId=event_id).execute()
        return await asyncio.to_thread(_sync)

    async def create_event(
        self,
        title: str,
        start: str,
        end: str,
        description: str = "",
        attendees: list[str] | None = None,
        calendar_id: str = "primary",
    ) -> dict:
        body: dict = {
            "summary": title,
            "start": {"dateTime": start, "timeZone": settings.TIMEZONE},
            "end": {"dateTime": end, "timeZone": settings.TIMEZONE},
        }
        if description:
            body["description"] = description
        if attendees:
            body["attendees"] = [{"email": e} for e in attendees]

        def _sync():
            return self._service.events().insert(calendarId=calendar_id, body=body).execute()
        return await asyncio.to_thread(_sync)

    async def delete_event(self, event_id: str, calendar_id: str = "primary") -> None:
        def _sync():
            self._service.events().delete(calendarId=calendar_id, eventId=event_id).execute()
        await asyncio.to_thread(_sync)


def _load_creds():
    """Load or refresh OAuth2 credentials, triggering browser flow if needed."""
    import os
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from google_auth_oauthlib.flow import InstalledAppFlow

    creds = None
    token_path = settings.GOOGLE_TOKEN_PATH or "token.json"

    if os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(token_path, "w") as f:
            f.write(creds.to_json())
        return creds

    creds_path = settings.GOOGLE_CREDENTIALS_PATH
    if not creds_path or not os.path.exists(creds_path):
        raise FileNotFoundError(
            f"Google credentials file not found at {creds_path!r}. "
            "Download it from Google Cloud Console and set GOOGLE_CREDENTIALS_PATH."
        )

    flow = InstalledAppFlow.from_client_secrets_file(creds_path, SCOPES)
    creds = flow.run_local_server(port=0)
    with open(token_path, "w") as f:
        f.write(creds.to_json())
    return creds


def get_calendar_client() -> Optional["GoogleCalendarClient"]:
    """Return the singleton client, or None if credentials are missing/disabled."""
    global _client
    if _client is not None:
        return _client
    if not settings.ENABLE_CALENDAR:
        return None
    try:
        creds = _load_creds()
        _client = GoogleCalendarClient(creds)
        logger.info("Google Calendar client initialised")
        return _client
    except Exception as exc:
        logger.warning("Google Calendar unavailable: %s", exc)
        return None
