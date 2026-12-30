"""Alembic migration environment for the Personal Finance Tracker.

Uses the app's SQLAlchemy models and database URI so that autogenerate
always tracks the real model definitions:

    alembic revision --autogenerate -m "describe change"
    alembic upgrade head

The database URL resolution mirrors app.create_app():
FPU_DATABASE_URL → DATABASE_URI → sqlite:///finance.db
"""
import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

# Make the repo root importable (alembic runs from the project root).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Load .env if present so FPU_DATABASE_URL etc. work outside the web app.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from models import db  # noqa: E402

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# target_metadata points at the app's models for autogenerate support.
target_metadata = db.metadata


def _database_uri() -> str:
    """Mirror app.create_app() URL resolution so migrations use the same DB."""
    raw_uri = (
        os.environ.get('FPU_DATABASE_URL')
        or os.environ.get('DATABASE_URI')
        or 'sqlite:///instance/finance.db'
    ).strip()
    if raw_uri.lower().startswith('psql '):
        raw_uri = raw_uri[5:].strip()
    raw_uri = raw_uri.strip("'\"")
    if raw_uri.startswith('postgres://'):
        raw_uri = raw_uri.replace('postgres://', 'postgresql://', 1)
    return raw_uri


# Keep the ini's sqlalchemy.url in sync with the app's URI resolution.
config.set_main_option('sqlalchemy.url', _database_uri())


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,  # SQLite ALTER COLUMN support
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
