"""DB tests need TEST_DATABASE_URL: an admin URL to a disposable Postgres server."""

import asyncio
import os
import secrets
from dataclasses import dataclass
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from core import ai, storage
from core.db import Sessions, make_sessions
from core.migrate import upgrade

FIXTURE_PRODUCTS = "tests.fixtures.products"


@dataclass
class Database:
    admin: str
    app: str
    relay: str
    watchdog: str
    console: str


async def _admin(url: str, *statements: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with engine.connect() as connection:
        for statement in statements:
            await connection.execute(text(statement))
    await engine.dispose()


@pytest.fixture(scope="session")
def database() -> Database:
    server = os.environ.get("TEST_DATABASE_URL")
    if not server:
        pytest.fail("TEST_DATABASE_URL is not set (see README). DB tests are never skipped.")
    name = f"test_{secrets.token_hex(4)}"
    asyncio.run(_admin(server, f"CREATE DATABASE {name}"))
    url = make_url(server).set(database=name)
    admin = url.render_as_string(hide_password=False)
    upgrade(admin, ("products", FIXTURE_PRODUCTS))
    password = secrets.token_hex(16)
    asyncio.run(
        _admin(
            admin,
            f"ALTER ROLE platform_app LOGIN PASSWORD '{password}'",
            f"ALTER ROLE platform_relay LOGIN PASSWORD '{password}'",
            f"ALTER ROLE platform_watchdog LOGIN PASSWORD '{password}'",
            f"ALTER ROLE platform_console LOGIN PASSWORD '{password}'",
        )
    )
    return Database(
        admin,
        *(
            url.set(username=role, password=password).render_as_string(hide_password=False)
            for role in (
                "platform_app", "platform_relay", "platform_watchdog", "platform_console"
            )
        ),
    )


@pytest.fixture
async def sessions(database: Database) -> dict[str, Sessions]:
    made = {k: make_sessions(getattr(database, k)) for k in (
        "admin", "app", "relay", "watchdog", "console"
    )}
    async with made["admin"]() as session, session.begin():
        await session.execute(text("TRUNCATE tenants, deletion_requests CASCADE"))
    yield made
    for maker in made.values():
        await maker.kw["bind"].dispose()


@pytest.fixture
async def tenants(sessions: dict[str, Sessions]) -> tuple[UUID, UUID]:
    async with sessions["admin"]() as session, session.begin():
        ids = [
            await session.scalar(
                text(
                    "INSERT INTO tenants (name, timezone, currency) "
                    "VALUES (:n, 'Australia/Sydney', 'AUD') RETURNING id"
                ),
                {"n": name},
            )
            for name in ("a", "b")
        ]
    return ids[0], ids[1]


class MemoryStore:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        self.files[key] = data

    async def get(self, key: str) -> bytes:
        return self.files[key]

    async def delete_prefix(self, prefix: str) -> None:
        for key in [k for k in self.files if k.startswith(prefix)]:
            del self.files[key]


@pytest.fixture(autouse=True)
def files(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    """No test touches real storage or a real model."""
    made = MemoryStore()
    monkeypatch.setattr(storage, "override", made)
    monkeypatch.setattr(ai, "backend", None)
    return made
