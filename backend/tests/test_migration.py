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
