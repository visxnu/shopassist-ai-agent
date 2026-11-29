"""Database connection. SQLite locally, PostgreSQL in production: only DATABASE_URL changes.

    DATABASE_URL=sqlite:///data/shop.db                         (default)
    DATABASE_URL=postgresql+psycopg://user:pass@localhost/shop   (production)
"""
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = f"sqlite:///{(ROOT / 'data' / 'shop.db').as_posix()}"


class Base(DeclarativeBase):
    pass


def make_engine(url: str | None = None):
    url = url or os.getenv("DATABASE_URL", DEFAULT_URL)
    if url.startswith("sqlite:///") and ":memory:" not in url:
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    return create_engine(url, future=True)


def make_session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)
