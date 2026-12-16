import random
from datetime import datetime, timedelta, timezone

import pytest

from football_hunter.config import get_settings
from football_hunter.data.providers import FixtureData
from football_hunter.db import session as dbs

TEAMS = ["Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta"]


@pytest.fixture(autouse=True)
def db(tmp_path, monkeypatch):
    # Tests must not depend on a developer's local .env (pydantic-settings reads it by default).
    from football_hunter.config import Settings
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("DISCORD_TOKEN", "x")
    monkeypatch.setenv("DISCORD_ALLOWED_USER_IDS", "")
    # The shared football-data.co.uk disk cache must never feed real files into mocked tests.
    monkeypatch.setenv("FOOTBALL_CACHE_DIR", str(tmp_path / "football_cache"))
    get_settings.cache_clear()
    dbs.init_db(f"sqlite:///{tmp_path}/t.db", create_all=True)
    yield
    get_settings.cache_clear()


def make_history(n=80, seed=1):
    rnd = random.Random(seed)
    now = datetime.now(timezone.utc)
    out = []
    for i in range(n):
        h, a = rnd.sample(TEAMS, 2)
        out.append(FixtureData("test", f"h{i}", "TL", "Test League", h, a, now - timedelta(days=n - i + 1),
                               "FINISHED", rnd.randint(0, 4), rnd.randint(0, 3), now))
    return out


def make_future(now=None):
    now = now or datetime.now(timezone.utc)
    return [FixtureData("test", f"f{i}", "TL", "Test League", h, a, now + timedelta(hours=3 + i), "TIMED", None, None, now)
            for i, (h, a) in enumerate([("Alpha", "Beta"), ("Gamma", "Delta"), ("Epsilon", "Zeta")])]
