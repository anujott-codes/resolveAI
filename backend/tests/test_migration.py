from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.engine import Engine


def test_initial_migration_can_be_reversed_and_reapplied(engine: Engine) -> None:
    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "base")
        assert not inspect(connection).has_table("users")

        command.upgrade(config, "head")
        columns = inspect(connection).get_columns("users")
        assert {column["name"] for column in columns} == {"id", "name", "email", "password_hash"}
        constraints = inspect(connection).get_unique_constraints("users")
        assert [constraint["column_names"] for constraint in constraints] == [["email"]]


def test_github_migration_preserves_phase_one_schema(engine: Engine) -> None:
    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0001")
        assert inspect(connection).has_table("users")
        assert not {"projects", "github_connections", "github_oauth_attempts"} & set(inspect(connection).get_table_names())
        command.upgrade(config, "head")
        metadata = inspect(connection)
        assert {"projects", "github_connections", "github_oauth_attempts"} <= set(metadata.get_table_names())
        assert {"user_id", "repository_id"} in [
            set(constraint["column_names"]) for constraint in metadata.get_unique_constraints("projects")
        ]
        command.check(config)


def test_snapshot_migration(engine: Engine) -> None:
    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0002")
        assert inspect(connection).has_table("projects")
        assert not inspect(connection).has_table("repository_snapshots")
        command.upgrade(config, "head")
        assert inspect(connection).has_table("repository_snapshots")
        command.check(config)


def test_chat_migration(engine: Engine) -> None:
    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0003")
        tables = {"chats", "messages", "pending_actions"}
        assert not tables.intersection(inspect(connection).get_table_names())
        command.upgrade(config, "head")
        assert tables <= set(inspect(connection).get_table_names())
        command.check(config)
