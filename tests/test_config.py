import importlib

import pytest


def _reload(tmp_path, monkeypatch):
    monkeypatch.setenv("INFOCOLLECTOR_HOME", str(tmp_path / "h"))
    from infocollector import config

    return importlib.reload(config)


def test_defaults_and_dirs(tmp_path, monkeypatch):
    c = _reload(tmp_path, monkeypatch)
    assert c.CACHE_DIR.is_dir() and c.STORE_DIR.is_dir()
    assert c.LOCK.parent == c.HOME
    assert c.DEFAULT_DELAY == 2.0 and c.get("max_pdf_pages") == 200
    assert c.get("nope", 5) == 5


def test_toml_and_env_override(tmp_path, monkeypatch):
    home = tmp_path / "h"
    home.mkdir()
    (home / "config.toml").write_text('delay = 0.5\nmodel = "m1"\nmax_pdf_pages = 10\n')
    monkeypatch.delenv("INFOCOLLECTOR_MODEL", raising=False)
    monkeypatch.delenv("INFOCOLLECTOR_DELAY", raising=False)
    c = _reload(tmp_path, monkeypatch)
    assert c.DEFAULT_DELAY == 0.5 and c.CLAUDE_MODEL == "m1" and c.get("max_pdf_pages") == 10
    monkeypatch.setenv("INFOCOLLECTOR_MODEL", "m2")
    monkeypatch.setenv("INFOCOLLECTOR_MAX_PDF_PAGES", "7")
    c = _reload(tmp_path, monkeypatch)
    assert c.CLAUDE_MODEL == "m2" and c.get("max_pdf_pages") == 7


def test_bad_types_raise(tmp_path, monkeypatch):
    home = tmp_path / "h"
    home.mkdir()
    (home / "config.toml").write_text('delay = "fast"\n')
    monkeypatch.delenv("INFOCOLLECTOR_DELAY", raising=False)
    with pytest.raises(ValueError, match="delay"):
        _reload(tmp_path, monkeypatch)
    (home / "config.toml").write_text("")
    monkeypatch.setenv("INFOCOLLECTOR_MAX_PDF_PAGES", "lots")
    with pytest.raises(ValueError, match="max_pdf_pages"):
        _reload(tmp_path, monkeypatch)


def test_log_setup():
    import logging

    from infocollector import log

    assert log.setup(1).level == logging.DEBUG
    assert log.setup(-1).level == logging.WARNING
    assert log.setup(0).level == logging.INFO
    assert len([h for h in log.get().handlers if getattr(h, "_infocollector", False)]) == 1
    assert log.get("net").name == "infocollector.net"
