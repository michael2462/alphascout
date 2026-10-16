"""Integration fixtures: a dedicated, freshly migrated test database on the compose Postgres.

These tests fail loudly (they do not skip) when Postgres is unreachable, so a green run always
means the database paths were actually exercised. Start it with: docker compose up -d postgres
"""

from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config.settings import get_settings
from app.db.session import make_engine, make_session_factory

BACKEND_DIR = __import__("pathlib").Path(__file__).resolve().parents[2]
TEST_DB = "alphascout_test"


def _admin_url() -> str:
    return get_settings().database_url.get_secret_value()


@pytest.fixture(scope="session")
def test_db_url() -> str:
    admin_url = _admin_url()
    try:
        admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)"))
            c.execute(text(f"CREATE DATABASE {TEST_DB}"))
        admin.dispose()
    except Exception as exc:  # pragma: no cover - environment failure path
        pytest.fail(
            f"Postgres unreachable for integration tests ({type(exc).__name__}). "
            "Run: docker compose up -d postgres",
            pytrace=False,
        )
    return make_url(admin_url).set(database=TEST_DB).render_as_string(hide_password=False)


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.attributes["database_url"] = url
    return cfg


@pytest.fixture(scope="session")
def migrated_engine(test_db_url: str) -> Iterator[Engine]:
    command.upgrade(alembic_config(test_db_url), "head")
    engine = make_engine(test_db_url)
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(migrated_engine: Engine) -> sessionmaker[Session]:
    return make_session_factory(migrated_engine)


@pytest.fixture
def session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    with session_factory() as s:
        yield s
        s.rollback()
