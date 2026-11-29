"""Prepare the database when a container starts: create tables, seed demo data once.

    python -m shopassist.bootstrap

Safe to run on every start: it only seeds an empty database, so data in a
persistent PostgreSQL volume survives restarts.
"""
import time

from sqlalchemy import inspect, select
from sqlalchemy.exc import OperationalError

from .db import Base, make_engine, make_session_factory
from .models import Customer
from .seed import seed


def bootstrap(retries: int = 20) -> str:
    engine = make_engine()
    for attempt in range(retries):          # the database container may still be starting
        try:
            with engine.connect():
                break
        except OperationalError:
            if attempt == retries - 1:
                raise
            time.sleep(1.5)
    fresh = not inspect(engine).has_table("customers")
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as s:
        if fresh or s.scalar(select(Customer.id).limit(1)) is None:
            seed(s)
            return "seeded demo data"
    return "existing data kept"


if __name__ == "__main__":
    print(f"bootstrap: {bootstrap()}")
