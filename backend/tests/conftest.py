"""Suite-wide fixtures."""

from collections.abc import Iterator

import pytest
import structlog


@pytest.fixture(autouse=True)
def _reset_logging() -> Iterator[None]:
    """Tests that configure logging onto a captured stream must not leak that (soon closed)
    stream into later tests."""
    yield
    structlog.reset_defaults()
