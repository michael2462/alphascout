"""Feature engine against the insert-only stores: news coverage is required, not assumed."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.core.calendar import MarketCalendar
from app.features.compute import FeatureEngine
from app.research.news import NewsStore
from tests.integration.test_research import FakeNews, news, sym

pytestmark = pytest.mark.integration


def test_news_loading_requires_fetched_windows_and_applies_visibility(
    session_factory: sessionmaker[Session],
) -> None:
    s1, s2 = sym(), sym()
    t0 = datetime(2025, 3, 3, 13, 0, tzinfo=UTC)
    items = {
        s1: [
            news(900_000_001, s1, t0 - timedelta(hours=5)),
            news(900_000_002, s1, t0 + timedelta(hours=1)),
        ]
    }
    store = NewsStore(session_factory, FakeNews(items))
    lo, hi = datetime(2025, 1, 1, tzinfo=UTC), datetime(2025, 4, 1, tzinfo=UTC)
    store.ensure(s1, lo, datetime(2025, 2, 15, tzinfo=UTC))
    store.ensure(s1, datetime(2025, 2, 15, tzinfo=UTC), hi)  # two windows that together cover

    eng = FeatureEngine(MarketCalendar(), None, None, session_factory, {}, {})  # type: ignore[arg-type]
    eng.first, eng.first_signal, eng.last = date(2025, 2, 3), date(2025, 2, 3), date(2025, 3, 28)
    eng._load_news([s1])
    assert sorted(n.id for n in eng._news[s1]) == [900_000_001, 900_000_002]
    with pytest.raises(LookupError, match="do not cover"):
        eng._load_news([s2])  # no windows fetched for s2: absence of news is not assumed
