"""Explicit repository composition. Never loads dotenv or applies migrations."""

import os

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import make_url

from ..repository import InMemoryInspectionRepository
from .models import metadata
from .repository import PostgreSQLInspectionRepository

SCHEMA_REVISION = "0001_inspection_foundation"


def _utc_connection(dbapi_connection, connection_record):
    # Apply to every pooled connection, without leaving a startup transaction.
    previous = dbapi_connection.autocommit
    dbapi_connection.autocommit = True
    try:
        with dbapi_connection.cursor() as cursor:
            cursor.execute("SET TIME ZONE 'UTC'")
    finally:
        dbapi_connection.autocommit = previous


def compose_repository():
    """Return (repository, owned engine or None); failures never fall back."""
    mode = os.environ.get("ROOMPROOF_REPOSITORY", "memory")
    if mode == "memory":
        return InMemoryInspectionRepository(), None
    if mode != "postgresql":
        raise RuntimeError("ROOMPROOF_REPOSITORY must be memory or postgresql")
    engine = None
    try:
        configured = os.environ.get("ROOMPROOF_DATABASE_URL", "").strip()
        if not configured:
            raise ValueError("missing configuration")
        url = make_url(configured)
        if url.drivername != "postgresql+psycopg" or not url.database:
            raise ValueError("unsupported database configuration")
        engine = create_engine(
            url, connect_args={"connect_timeout": 5}, pool_pre_ping=True, pool_timeout=5
        )
        event.listen(engine, "connect", _utc_connection)
        with engine.connect() as connection:
            revisions = set(
                connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalars()
            )
            if revisions != {SCHEMA_REVISION}:
                raise ValueError("schema revision mismatch")
            # Also detect missing tables/columns rather than trusting a revision
            # marker alone. This is read-only; Alembic remains explicit.
            for table in metadata.sorted_tables:
                connection.execute(select(table).limit(0))
        return PostgreSQLInspectionRepository(engine), engine
    except Exception:
        if engine is not None:
            engine.dispose()
        raise RuntimeError(
            "PostgreSQL startup failed; check database configuration and explicit migrations"
        ) from None
