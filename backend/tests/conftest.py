import os
from collections.abc import Iterator
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.config import Settings
from app.core.database import get_session
from app.main import create_app


@pytest.fixture(scope="session")
def settings() -> Settings:
    url = os.getenv("TEST_DATABASE_URL")
    if not url or make_url(url).drivername != "postgresql+psycopg":
        pytest.fail("Set TEST_DATABASE_URL to a postgresql+psycopg URL for integration tests.")
    return Settings(database_url=url, jwt_secret=token_hex(32), access_token_minutes=30, _env_file=None)


@pytest.fixture(scope="session")
def engine(settings: Settings) -> Iterator[Engine]:
    schema = f"test_{uuid4().hex}"
    admin = create_engine(settings.database_url)
    scoped = create_engine(settings.database_url, connect_args={"options": f"-csearch_path={schema}"})
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    try:
        config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
        with scoped.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        original = settings.database_url
        settings.database_url = make_url(original).update_query_dict(
            {"options": f"-csearch_path={schema}"}).render_as_string(hide_password=False)
        yield scoped
        settings.database_url = original
    finally:
        scoped.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as session:
            yield session
        transaction.rollback()


@pytest.fixture
def client(settings: Settings, session: Session) -> Iterator[TestClient]:
    app = create_app(settings)
    app.state.session_factory = sessionmaker(bind=session.get_bind(), expire_on_commit=False,
                                             join_transaction_mode="create_savepoint")
    app.dependency_overrides[get_session] = lambda: session
    with TestClient(app) as client:
        yield client
