import asyncio
import os
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from app.core.config import settings
from app.db.registry import Base  # imports every model

config = context.config
if not config.get_main_option("sqlalchemy.url"):
    config.set_main_option("sqlalchemy.url", settings.database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _guard_destructive_downgrade() -> None:
    """Refuse `alembic downgrade` against a non-test database.

    tests/conftest.py refuses to run against anything not ending in
    _test, added after a schema-drop helper destroyed the dev database.
    This is the equivalent guard for env.py: `alembic upgrade` is safe to
    run against the real dev DB and stays unaffected, but `downgrade`
    drops tables (and, since the enum-type fix, Postgres types), and it
    ran through this same entrypoint with no check at all before.
    """
    cmd_opts = getattr(config, "cmd_opts", None)
    cmd = getattr(cmd_opts, "cmd", None)
    is_downgrade = bool(cmd and cmd[0].__name__ == "downgrade")
    if not is_downgrade:
        return

    db_name = settings.database_url.rsplit("/", 1)[-1]
    if db_name.endswith("_test"):
        return

    if os.environ.get("CONFIRM_DESTRUCTIVE_MIGRATION") != "1":
        raise RuntimeError(
            f"Refusing to downgrade database {db_name!r}: it does not end in "
            "_test, and downgrade drops tables and types. Set "
            "CONFIRM_DESTRUCTIVE_MIGRATION=1 if this is really what you want."
        )


_guard_destructive_downgrade()


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection, target_metadata=target_metadata, compare_type=True
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        # asyncpg caches prepared statements client-side by query text. In a
        # test fixture that runs upgrade/downgrade cycles rapidly against
        # the same connection, a cached plan can reference a type OID from
        # before a DROP TYPE, producing a DuplicateObjectError that does not
        # match real catalog state. Disabling the cache trades a small
        # amount of performance -- irrelevant for a migration runner -- for
        # correctness under repeated schema churn.
        connect_args={"statement_cache_size": 0},
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())