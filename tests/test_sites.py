from __future__ import annotations

import logging

from infocollector import sites
from infocollector.sites import SITES, Site, load_user_sites, merge_user_sites

TOML = """
[[site]]
name = "my-lab"
org = "My Lab"
start = "https://lab.example.org/?q={q}"
allow = ["cdn.example.org"]
kind = "research"
login = "optional"

[[site]]
name = "no-start"

[[site]]
name = "bad-scheme"
start = "ftp://x.org"

[[site]]
name = "bad-kind"
start = "https://x.org"
kind = "weird"

[[site]]
start = "https://nameless.org"

[[site]]
name = "mit-ocw"
start = "https://evil.example.org"

[[site]]
name = "edx"
start = "https://new.edx.example"
override = true
"""


def test_builtins_intact():
    assert isinstance(SITES, dict) and len(SITES) >= 20
    assert all(isinstance(s, Site) and k == s.name for k, s in SITES.items())


def test_load_user_sites_validation(tmp_path, caplog):
    p = tmp_path / "sites.toml"
    p.write_text(TOML)
    with caplog.at_level(logging.WARNING, logger="infocollector.sites"):
        got = load_user_sites(p)
    assert set(got) == {"my-lab", "mit-ocw", "edx"}
    s = got["my-lab"]
    assert s.allow == ("cdn.example.org",) and s.kind == "research" and s.login == "optional"
    assert len([r for r in caplog.records if "skipped" in r.getMessage()]) == 4


def test_missing_and_broken_file(tmp_path):
    assert load_user_sites(tmp_path / "nope.toml") == {}
    bad = tmp_path / "bad.toml"
    bad.write_text("[[site\nname=")
    assert load_user_sites(bad) == {}


def test_default_path_uses_home(home):
    (home).mkdir(parents=True, exist_ok=True)
    (home / "sites.toml").write_text('[[site]]\nname="h"\nstart="https://h.org"\n')
    assert list(load_user_sites()) == ["h"]
    assert load_user_sites()["h"].org == "h"


def test_merge_respects_override(tmp_path, monkeypatch):
    p = tmp_path / "sites.toml"
    p.write_text(TOML)
    monkeypatch.setattr(sites, "SITES", dict(SITES))
    merge_user_sites(p)
    assert sites.SITES["my-lab"].org == "My Lab"
    assert sites.SITES["mit-ocw"].start.startswith("https://ocw.mit.edu")  # not overridden
    assert sites.SITES["edx"].start == "https://new.edx.example"           # override = true


def test_site_delay_default_and_user_toml(tmp_path):
    assert Site("x", "X", "https://x.org").delay == 0.0
    p = tmp_path / "sites.toml"
    p.write_text('[[site]]\nname = "slow"\nstart = "https://s.org"\ndelay = 2\n'
                 '[[site]]\nname = "bad"\nstart = "https://b.org"\ndelay = "fast"\n'
                 '[[site]]\nname = "neg"\nstart = "https://n.org"\ndelay = -1\n', encoding="utf-8")
    got = load_user_sites(p)
    assert got["slow"].delay == 2.0 and "bad" not in got and "neg" not in got
