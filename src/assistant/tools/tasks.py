"""Task management tools: add, list, complete, delete."""
from __future__ import annotations

import datetime
from typing import Optional

from pydantic import BaseModel, field_validator

from assistant.storage.db import get_session
from assistant.storage.models import Task
from assistant.tools.registry import ToolSpec


# ── Pydantic input schemas ─────────────────────────────────────────────────────

class AddTaskInput(BaseModel):
    title: str
    due_at: Optional[str] = None
    priority: Optional[str] = "normal"


class ListTasksInput(BaseModel):
    filter: Optional[str] = "open"  # open | done | all


class CompleteTaskInput(BaseModel):
    id: int


class DeleteTaskInput(BaseModel):
    id: int


# ── Handlers ──────────────────────────────────────────────────────────────────

async def _add_task(user_id: int, title: str, due_at: str | None = None, priority: str = "normal") -> str:
    AddTaskInput(title=title, due_at=due_at, priority=priority)  # validate
    due = None
    if due_at:
        try:
            import dateparser
            parsed = dateparser.parse(due_at, settings={"RETURN_AS_TIMEZONE_AWARE": True})
            if parsed:
                due = parsed
        except Exception:
            pass

    async with get_session() as session:
        task = Task(user_id=user_id, title=title, due_at=due, priority=priority or "normal")
        session.add(task)
        await session.flush()
        tid = task.id

    due_str = f" (due {due.strftime('%Y-%m-%d %H:%M')})" if due else ""
    return f"Task #{tid} added: {title}{due_str}"


async def _list_tasks(user_id: int, filter: str = "open") -> str:
    ListTasksInput(filter=filter)
    from sqlalchemy import select

    async with get_session() as session:
        q = select(Task).where(Task.user_id == user_id)
        if filter == "open":
            q = q.where(Task.status == "open")
        elif filter == "done":
            q = q.where(Task.status == "done")
        q = q.order_by(Task.created_at.asc())
        result = await session.execute(q)
        tasks = result.scalars().all()

    if not tasks:
        return "No tasks found."

    lines = []
    for t in tasks:
        due_str = f" — due {t.due_at.strftime('%Y-%m-%d %H:%M')}" if t.due_at else ""
        status_icon = "✅" if t.status == "done" else "⬜"
        lines.append(f"{status_icon} #{t.id}: {t.title} [{t.priority}]{due_str}")
    return "\n".join(lines)


async def _complete_task(user_id: int, id: int) -> str:
    CompleteTaskInput(id=id)
    from sqlalchemy import select

    async with get_session() as session:
        result = await session.execute(
            select(Task).where(Task.id == id).where(Task.user_id == user_id)
        )
        task = result.scalar_one_or_none()
        if task is None:
            return f"Task #{id} not found."
        task.status = "done"
        task.completed_at = datetime.datetime.now(datetime.timezone.utc)

    return f"Task #{id} marked done: {task.title}"


async def _delete_task(user_id: int, id: int) -> str:
    """Requires confirmation — routed through PendingAction by the registry."""
    DeleteTaskInput(id=id)
    from sqlalchemy import select

    async with get_session() as session:
        result = await session.execute(
            select(Task).where(Task.id == id).where(Task.user_id == user_id)
        )
        task = result.scalar_one_or_none()
        if task is None:
            return f"Task #{id} not found."
        await session.delete(task)

    return f"Task #{id} deleted."


# ── Specs ─────────────────────────────────────────────────────────────────────

def get_task_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="add_task",
            description="Add a new task to the user's task list.",
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Task title"},
                    "due_at": {"type": "string", "description": "Optional due date/time (natural language or ISO)"},
                    "priority": {"type": "string", "enum": ["low", "normal", "high"], "description": "Priority"},
                },
                "required": ["title"],
            },
            handler=_add_task,
        ),
        ToolSpec(
            name="list_tasks",
            description="List the user's tasks.",
            input_schema={
                "type": "object",
                "properties": {
                    "filter": {"type": "string", "enum": ["open", "done", "all"], "description": "Filter tasks"},
                },
            },
            handler=_list_tasks,
        ),
        ToolSpec(
            name="complete_task",
            description="Mark a task as done.",
            input_schema={
                "type": "object",
                "properties": {"id": {"type": "integer", "description": "Task ID"}},
                "required": ["id"],
            },
            handler=_complete_task,
        ),
        ToolSpec(
            name="delete_task",
            description="Permanently delete a task.",
            input_schema={
                "type": "object",
                "properties": {"id": {"type": "integer", "description": "Task ID"}},
                "required": ["id"],
            },
            handler=_delete_task,
            requires_confirmation=True,
        ),
    ]
