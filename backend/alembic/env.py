from logging.config import fileConfig

from alembic import context
from app.config import settings
from app.models import Base
from app.services.rfm_retention import RFM_LOCK
from sqlalchemy import engine_from_config, pool, text
from start_backend import SCHEMA_LOCK

config = context.config
supplied_connection = config.attributes.get("connection")
if supplied_connection is None:
    config.set_main_option(
        "sqlalchemy.url", settings.database_url.replace("+asyncpg", "+psycopg")
    )
if config.config_file_name:
    fileConfig(config.config_file_name)


def guard_online_migrations():
    migration = context.get_context()
    conn = migration.connection
    # Alembic marks read-only commands such as 'current' as non-mutating.
    if conn.dialect.name != "postgresql" or migration.opts.get("dont_mutate"):
        return

    # Legacy launcher jobs through schema 29 own SCHEMA_LOCK in a parent
    # process. Allow that existing protocol only below 31. Always take RFM_LOCK
    # before reading the current revision, so concurrent RFM DDL cannot change
    # the revision between this check and Alembic's planning.
    lock = text("SELECT pg_try_advisory_xact_lock(:key)")
    schema_owned = conn.scalar(lock, {"key": SCHEMA_LOCK})
    if not conn.scalar(lock, {"key": RFM_LOCK}):
        raise RuntimeError("RFM work is active; migration refused")
    if "20261217_31" in migration.get_current_heads() and not schema_owned:
        raise RuntimeError("RFM schema runtime is active; migration refused")


def run_migrations(connection=None):
    if connection is None:
        context.configure(
            url=config.get_main_option("sqlalchemy.url"),
            target_metadata=Base.metadata,
            literal_binds=True,
        )
    else:
        context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        if connection is not None:
            guard_online_migrations()
        context.run_migrations()


if context.is_offline_mode():
    run_migrations()
elif supplied_connection is not None:
    run_migrations(supplied_connection)
else:
    engine = engine_from_config(
        config.get_section(config.config_ini_section),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with engine.connect() as connection:
        run_migrations(connection)
