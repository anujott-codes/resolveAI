from alembic import context
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import Connection

from app.core.config import Settings
from app.core.database import Base
from app.models import chat, github, indexing, user

target_metadata = Base.metadata


def include_name(name, kind, parents):
    return kind != "table" or name not in {
        "checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations",
    }


def run_with_connection(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, include_name=include_name)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=Settings().database_url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        run_with_connection(connection)
    else:
        engine = create_engine(Settings().database_url, poolclass=pool.NullPool)
        with engine.connect() as connection:
            run_with_connection(connection)
        engine.dispose()
