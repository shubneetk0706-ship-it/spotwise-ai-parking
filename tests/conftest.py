from datetime import datetime

import pytest

from spotwise import config, db, graph, guardrails


@pytest.fixture(autouse=True)
def app(tmp_path, monkeypatch):
    """A clean database, a fixed clock (Monday 28 Dec 2026, 2 PM) and no network for every test."""
    clock = {"now": datetime(2026, 12, 28, 14, 0)}
    monkeypatch.setattr(config, "now", lambda: clock["now"])
    monkeypatch.setattr(config, "USE_GEOCODER", False)
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(config, "TAVILY_API_KEY", "")
    guardrails._hits.clear()
    db.connect(f"sqlite:///{tmp_path / 'test.db'}")
    return clock


@pytest.fixture
def talk():
    def run(*messages, state=None):
        state = state or graph.new_state()
        for m in messages:
            guardrails._hits.clear()
            state = graph.chat(state, m)
        assert not db.recent_events("error"), db.recent_events("error")
        return state
    return run
