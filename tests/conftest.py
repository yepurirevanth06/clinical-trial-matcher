import asyncio
import os
import subprocess
from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.deps import get_current_user  # noqa: F401  (kept for override examples)
from app.db.session import get_db
from app.main import app

# Tests run on the SAME engine as production. Keyset pagination depends on
# Postgres-specific semantics -- bytewise uuid ordering, now() as the
# TRANSACTION timestamp, and the composite btree -- none of which SQLite
# reproduces. Week 2 adds to_tsvector, which SQLite cannot run at all.
TEST_DB_URL = os.getenv(
    "TEST_DATABASE_URL",
    f"postgresql+asyncpg://{settings.POSTGRES_USER}:{settings.POSTGRES_PASSWORD}@{settings.POSTGRES_HOST}:{settings.POSTGRES_PORT}/ctm_test",
)

# Fail loudly rather than operate on a non-test database. The fixtures run
# DDL, and during development a schema-drop helper reached the dev database
# through a different code path (alembic env.py resolving its own URL from
# settings) and destroyed it. Cheap insurance against any future path doing
# the same.
if not TEST_DB_URL.rstrip("/").endswith("_test"):
    raise RuntimeError(
        f"tests refuse to run against a database not ending in _test: {TEST_DB_URL}"
    )


def _run_migrations_sync() -> None:
    """Run `alembic upgrade head` as a subprocess against ctm_test.

    Subprocess rather than Alembic's Python API: env.py's
    run_migrations_online() calls asyncio.run(...), which raises if invoked
    from inside an already-running event loop -- exactly the situation
    pytest-asyncio creates for every test. A subprocess sidesteps that
    entirely, and as a bonus exercises the literal CLI path that actually
    runs in CI and in a developer's terminal, rather than a Python-API
    shortcut that could drift from it.
    """
    env = {**os.environ, "POSTGRES_DB": "ctm_test"}
    result = subprocess.run(
        ["alembic", "upgrade", "head"],
        cwd="/code",
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"alembic upgrade head failed in test fixture:\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    setup_engine = create_async_engine(TEST_DB_URL)

    # DROP SCHEMA rather than Base.metadata.drop_all: drop_all only removes
    # tables, not the five Postgres enum types, which would otherwise
    # survive into the next migration's CREATE TYPE and raise
    # DuplicateObjectError -- the same gap fixed in the downgrade path.
    async with setup_engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    # Dispose before migrating: nothing should hold a connection while a
    # separate process runs DDL against the same database.
    await setup_engine.dispose()

    await asyncio.to_thread(_run_migrations_sync)

    engine = create_async_engine(TEST_DB_URL)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        yield session

    await engine.dispose()


@pytest.fixture
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.fixture
def user_payload() -> dict:
    return {
        "email": "coordinator@example.com",
        "password": "a-sufficiently-long-password",
        "full_name": "Test Coordinator",
    }


@pytest.fixture(autouse=True)
async def _reset_cache_client():
    """Each test gets its own event loop, so the cached Redis client from the
    previous test is bound to a dead one. Reset before and after.

    FLUSHDB because the cache tests assert things like "this is the first
    request for term X" -- a claim about global Redis state. Distinct search
    terms isolate tests within a run but not across runs: cached pages and the
    version counter both persist, so a second `pytest` would read run 1's
    entries and fail. Flushing also puts get_version() at a known 0.

    Note this wipes db 0, which Celery also uses as its broker. Fine in CI and
    for a normal test run; it would drop queued tasks if a real sync happened
    to be pending locally.
    """
    from app.core import cache

    await cache.aclose()
    await cache.get_client().flushdb()
    yield
    await cache.aclose()
