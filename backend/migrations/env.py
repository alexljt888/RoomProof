"""Explicit migrations only. No dotenv loading or application startup hooks."""

import os
from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from backend.app.persistence.models import metadata

config = context.config


def migrate(connection):
    context.configure(
        connection=connection, target_metadata=metadata, compare_type=True
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(
        dialect_name="postgresql", target_metadata=metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    supplied = config.attributes.get("connection")
    if supplied is not None:
        migrate(supplied)
    else:
        url = os.environ.get("ROOMPROOF_DATABASE_URL")
        if not url:
            raise RuntimeError("ROOMPROOF_DATABASE_URL is required for migrations")
        engine = create_engine(url, poolclass=NullPool)
        try:
            with engine.connect() as connection:
                migrate(connection)
        finally:
            engine.dispose()
