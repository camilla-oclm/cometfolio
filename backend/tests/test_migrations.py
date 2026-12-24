"""A new database built by Alembic has exactly the tables the models describe."""
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from app import database, models  # noqa: F401  (registers the tables)

BACKEND = Path(__file__).resolve().parents[1]


def test_the_migrations_and_the_models_agree(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'fresh.db'}"
    monkeypatch.setattr(database, "DATABASE_URL", url)  # what alembic/env.py reads
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    command.upgrade(cfg, "head")
    engine = create_engine(url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), database.Base.metadata)
    engine.dispose()
    assert diff == []
