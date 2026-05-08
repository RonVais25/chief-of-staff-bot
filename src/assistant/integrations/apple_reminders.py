"""Apple Reminders iCloud CalDAV integration (Phase 16)."""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from assistant.config import settings

logger = logging.getLogger(__name__)

_client: "AppleRemindersClient | None" = None

ICLOUD_CALDAV_URL = "https://caldav.icloud.com"


class AppleRemindersClient:
    def __init__(self, apple_id: str, app_password: str) -> None:
        self._apple_id = apple_id
        self._app_password = app_password
        self._principal = None  # lazily set on first use

    def _get_principal(self):
        if self._principal is not None:
            return self._principal
        import caldav
        client = caldav.DAVClient(
            url=ICLOUD_CALDAV_URL,
            username=self._apple_id,
            password=self._app_password,
        )
        self._principal = client.principal()
        return self._principal

    def _get_reminder_lists(self) -> list:
        principal = self._get_principal()
        calendars = principal.calendars()
        # iCloud exposes Reminders lists as VTODO-supporting calendars
        return [c for c in calendars if self._supports_vtodo(c)]

    @staticmethod
    def _supports_vtodo(cal) -> bool:
        try:
            comp_set = cal.get_supported_components()
            return "VTODO" in comp_set
        except Exception:
            return True  # assume yes if we can't tell

    def _find_list(self, list_name: str | None):
        """Find a reminder list by name, or return the default one."""
        lists = self._get_reminder_lists()
        if not lists:
            return None
        if list_name:
            for lst in lists:
                if lst.name and lst.name.lower() == list_name.lower():
                    return lst
        return lists[0]

    async def add_reminder(
        self,
        title: str,
        due: str | None = None,
        list_name: str | None = None,
    ) -> str:
        """
        Create a VTODO in iCloud Reminders.
        Returns the UID of the created todo.
        """
        def _sync() -> str:
            lst = self._find_list(list_name)
            if lst is None:
                raise RuntimeError("No Reminders list found on iCloud account")

            from icalendar import Calendar, Todo
            import uuid
            import datetime

            uid = str(uuid.uuid4())
            cal = Calendar()
            cal.add("prodid", "-//claude-assistant//EN")
            cal.add("version", "2.0")

            todo = Todo()
            todo.add("uid", uid)
            todo.add("summary", title)
            todo.add("status", "NEEDS-ACTION")
            if due:
                try:
                    dt = datetime.datetime.fromisoformat(due)
                    todo.add("due", dt)
                except Exception:
                    pass

            cal.add_component(todo)
            lst.add_todo(cal.to_ical().decode())
            return uid

        return await asyncio.to_thread(_sync)

    async def complete_reminder(self, list_name: str | None, uid: str) -> None:
        """Mark a VTODO as COMPLETED."""
        def _sync():
            lst = self._find_list(list_name)
            if lst is None:
                return
            try:
                todos = lst.todos()
                for todo in todos:
                    ical_uid = str(todo.instance.vtodo.uid)
                    if ical_uid == uid:
                        todo.complete()
                        return
            except Exception as exc:
                logger.warning("Could not complete Apple Reminder UID %s: %s", uid, exc)

        await asyncio.to_thread(_sync)

    async def list_reminders(self, list_name: str | None = None) -> list[dict]:
        """Return open VTODOs from the specified list (or default)."""
        def _sync() -> list[dict]:
            lst = self._find_list(list_name)
            if lst is None:
                return []
            items = []
            try:
                for todo in lst.todos():
                    vtodo = todo.instance.vtodo
                    items.append({
                        "uid": str(vtodo.uid),
                        "summary": str(vtodo.summary) if hasattr(vtodo, "summary") else "",
                        "status": str(vtodo.status) if hasattr(vtodo, "status") else "NEEDS-ACTION",
                    })
            except Exception as exc:
                logger.warning("Could not list Apple Reminders: %s", exc)
            return items

        return await asyncio.to_thread(_sync)


def get_apple_client() -> Optional[AppleRemindersClient]:
    global _client
    if _client is not None:
        return _client

    if not settings.ENABLE_APPLE_REMINDERS:
        return None
    if not settings.APPLE_ID or not settings.APPLE_APP_PASSWORD:
        return None

    try:
        _client = AppleRemindersClient(settings.APPLE_ID, settings.APPLE_APP_PASSWORD)
        logger.info("Apple Reminders client initialised for %s", settings.APPLE_ID)
        return _client
    except Exception as exc:
        logger.warning("Apple Reminders client init failed: %s", exc)
        return None
