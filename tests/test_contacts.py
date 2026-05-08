"""Phase 15 tests: contact CRM tools."""
from __future__ import annotations

import json
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import create_async_engine

from assistant.storage.db import override_engine
from assistant.storage.models import Base, User, Contact


@pytest_asyncio.fixture(autouse=True)
async def in_memory_db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    override_engine(engine)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def user(in_memory_db):
    from assistant.storage.db import get_session
    async with get_session() as session:
        u = User(id=1, telegram_id=111)
        session.add(u)
        await session.flush()
    return u


# ── upsert_contact ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_create_contact(user):
    from assistant.tools.contact_tools import _upsert_contact
    result = await _upsert_contact(user_id=1, name="Alice", email="alice@example.com", tags=["client"])
    assert "Created" in result

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(Contact).where(Contact.name == "Alice"))
        c = r.scalar_one()
    assert c.email == "alice@example.com"
    assert json.loads(c.tags_json) == ["client"]


@pytest.mark.asyncio
async def test_update_existing_contact(user):
    from assistant.tools.contact_tools import _upsert_contact
    await _upsert_contact(user_id=1, name="Bob", email="bob@old.com")
    result = await _upsert_contact(user_id=1, name="Bob", email="bob@new.com")
    assert "Updated" in result

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(Contact).where(Contact.name == "Bob"))
        contacts = r.scalars().all()
    assert len(contacts) == 1
    assert contacts[0].email == "bob@new.com"


# ── get_contact ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_contact_found(user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Contact(user_id=1, name="Carol", email="carol@example.com", notes="Met at conf"))
        await session.flush()

    from assistant.tools.contact_tools import _get_contact
    result = await _get_contact(user_id=1, name="Carol")
    assert "Carol" in result
    assert "carol@example.com" in result


@pytest.mark.asyncio
async def test_get_contact_partial_match(user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Contact(user_id=1, name="David Smith"))
        await session.flush()

    from assistant.tools.contact_tools import _get_contact
    result = await _get_contact(user_id=1, name="David")
    assert "David Smith" in result


@pytest.mark.asyncio
async def test_get_contact_not_found(user):
    from assistant.tools.contact_tools import _get_contact
    result = await _get_contact(user_id=1, name="Nobody")
    assert "No contact" in result


# ── note_contact ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_note_contact_appends(user):
    from assistant.tools.contact_tools import _upsert_contact, _note_contact
    await _upsert_contact(user_id=1, name="Eve", notes="First note")
    await _note_contact(user_id=1, name="Eve", note="Second note")

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(Contact).where(Contact.name == "Eve"))
        c = r.scalar_one()
    assert "First note" in c.notes
    assert "Second note" in c.notes
    assert c.last_interaction_at is not None


@pytest.mark.asyncio
async def test_note_contact_autocreates(user):
    """note_contact on unknown name auto-creates the contact."""
    from assistant.tools.contact_tools import _note_contact
    result = await _note_contact(user_id=1, name="Frank", note="Met at meetup")
    assert "Created" in result

    from sqlalchemy import select
    from assistant.storage.db import get_session
    async with get_session() as session:
        r = await session.execute(select(Contact).where(Contact.name == "Frank"))
        c = r.scalar_one_or_none()
    assert c is not None
    assert "meetup" in c.notes


# ── list_contacts ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_list_contacts_empty(user):
    from assistant.tools.contact_tools import _list_contacts
    result = await _list_contacts(user_id=1)
    assert "No contacts" in result


@pytest.mark.asyncio
async def test_list_contacts_all(user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Contact(user_id=1, name="Grace", email="g@g.com"))
        session.add(Contact(user_id=1, name="Hank", tags_json=json.dumps(["vip"])))
        await session.flush()

    from assistant.tools.contact_tools import _list_contacts
    result = await _list_contacts(user_id=1)
    assert "Grace" in result
    assert "Hank" in result


@pytest.mark.asyncio
async def test_list_contacts_filter_by_tag(user):
    from assistant.storage.db import get_session
    async with get_session() as session:
        session.add(Contact(user_id=1, name="Ian", tags_json=json.dumps(["vip"])))
        session.add(Contact(user_id=1, name="Jane", tags_json=json.dumps(["client"])))
        await session.flush()

    from assistant.tools.contact_tools import _list_contacts
    result = await _list_contacts(user_id=1, tag="vip")
    assert "Ian" in result
    assert "Jane" not in result


# ── Spec exported ─────────────────────────────────────────────────────────────

def test_contact_tools_exported():
    from assistant.tools.contact_tools import get_contact_tools
    specs = {s.name for s in get_contact_tools()}
    assert {"upsert_contact", "get_contact", "note_contact", "list_contacts"} == specs
