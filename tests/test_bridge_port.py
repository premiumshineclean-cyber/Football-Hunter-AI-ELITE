"""The web server port the bot opens: PORT from the environment, 8080 when it is unset or empty."""

from football_hunter.__main__ import bridge_port


def test_unset_port_means_8080(monkeypatch):
    monkeypatch.delenv("PORT", raising=False)
    assert bridge_port() == 8080


def test_empty_port_from_env_example_means_8080(monkeypatch):
    # .env.example ships "PORT=", which dotenv passes through as an empty string.
    monkeypatch.setenv("PORT", "")
    assert bridge_port() == 8080


def test_explicit_port_is_used(monkeypatch):
    monkeypatch.setenv("PORT", " 8090 ")
    assert bridge_port() == 8090
