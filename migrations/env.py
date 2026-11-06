"""Alembic environment: migrations run online against the database in VAGENT_DATABASE__URL.

Only that variable is read, not the service's Settings: a migration needs the owner role's
URL and nothing else (no model keys). Each migration runs in its own transaction, so a
failed one leaves the schema at the previous version.
"""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from vagent.adapters.outbound.postgres.schema import metadata

if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name, disable_existing_loggers=False)

url = os.environ.get("VAGENT_DATABASE__URL")
if not url:
    raise SystemExit("VAGENT_DATABASE__URL is not set: the URL of the role that owns the schema")

engine = create_engine(url, poolclass=pool.NullPool)
with engine.connect() as connection:
    context.configure(
        connection=connection,
        target_metadata=metadata,
        transaction_per_migration=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()
