import webbrowser

import pytest


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch):
    """A relay session opens its web UI at startup; tests must never launch a real browser."""
    monkeypatch.setattr(webbrowser, "open", lambda *args, **kwargs: True)
