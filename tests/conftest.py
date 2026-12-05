"""Shared fixtures. `home` points INFOCOLLECTOR_HOME at a temp dir and reloads config/storage so the
default store is isolated. `mock_http` swaps net's httpx client for a MockTransport."""

from __future__ import annotations

import importlib

import httpx
import pytest


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("INFOCOLLECTOR_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("INFOCOLLECTOR_NO_LLM", "1")
    from infocollector import config, storage

    importlib.reload(config)
    importlib.reload(storage)
    return tmp_path / "home"


@pytest.fixture
def mock_http(monkeypatch):
    """Usage: mock_http(lambda request: httpx.Response(200, json={...})). Disables rate-limit sleeps."""
    from infocollector import net

    def install(handler):
        monkeypatch.setattr(net, "_client", httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True))
        monkeypatch.setattr(net.time, "sleep", lambda s: None)
        net._last_hit.clear()

    return install
