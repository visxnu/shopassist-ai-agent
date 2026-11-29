from datetime import datetime

import pytest

from shopassist.db import make_engine, make_session_factory
from shopassist.seed import reset_and_seed
from shopassist.tools import ToolContext

NOW = datetime(2026, 11, 29, 12, 0, 0)   # fixed clock: tests never depend on today's date


@pytest.fixture
def session(tmp_path):
    engine = make_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    reset_and_seed(engine, now=NOW)
    with make_session_factory(engine)() as s:
        yield s
    engine.dispose()


@pytest.fixture
def anjali(session):
    """Customer 1: orders 1001 (refundable), 1002 (too old), 1003 (in transit), 1004 (big refund)."""
    return ToolContext(session=session, customer_id=1, now=NOW)


@pytest.fixture
def rahul(session):
    """Customer 2: orders 1005 (gift card + case), 1006 (not shipped)."""
    return ToolContext(session=session, customer_id=2, now=NOW)
