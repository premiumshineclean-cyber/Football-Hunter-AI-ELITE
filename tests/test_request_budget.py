"""OddsPapi disk cache + monthly request counter (MO_MASTER_PLAN.md phase 1, 3.9: 250 requests/month)."""
from datetime import datetime, timezone

import pytest

from football_hunter.data.providers import DataUnavailable
from football_hunter.data.request_budget import DiskTTLCache, MonthlyBudget
from tests.test_oddspapi import Api, billable, provider

DEC = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
JAN = datetime(2027, 1, 1, 0, 1, tzinfo=timezone.utc)


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


# ------------------------------------------------------------------------------------------- monthly budget


def test_budget_counts_and_persists_across_restarts(tmp_path):
    path = tmp_path / "usage.json"
    b = MonthlyBudget(path, 250, now=Clock(DEC))
    for _ in range(3):
        b.spend()
    assert b.remaining == 247
    again = MonthlyBudget(path, 250, now=Clock(DEC))  # a restart reads the file back
    assert again.used == 3 and again.remaining == 247


def test_budget_refuses_when_the_month_is_used_up(tmp_path):
    b = MonthlyBudget(tmp_path / "u.json", 2, now=Clock(DEC))
    b.spend()
    b.spend()
    with pytest.raises(DataUnavailable) as err:
        b.spend()
    assert err.value.kind == "quota"
    assert b.used == 2  # a refused request is not counted


def test_budget_resets_in_a_new_month(tmp_path):
    clock = Clock(DEC)
    b = MonthlyBudget(tmp_path / "u.json", 250, now=clock)
    b.spend(10)
    clock.now = JAN
    assert b.remaining == 250
    b.spend()
    assert MonthlyBudget(tmp_path / "u.json", 250, now=Clock(JAN)).used == 1
    # last month's file is ignored rather than carried over
    assert MonthlyBudget(tmp_path / "u.json", 250, now=Clock(datetime(2027, 2, 1, tzinfo=timezone.utc))).used == 0


def test_budget_adopts_a_higher_provider_count_but_never_lowers_its_own(tmp_path):
    b = MonthlyBudget(tmp_path / "u.json", 250, now=Clock(DEC))
    b.spend(5)
    b.sync(40, 250)
    assert b.used == 40
    b.sync(12, 250)
    assert b.used == 40
    b.sync(None, 100)  # a smaller plan limit wins
    assert b.limit == 100 and b.remaining == 60


def test_budget_survives_a_corrupt_file(tmp_path):
    path = tmp_path / "u.json"
    path.write_text("{not json")
    assert MonthlyBudget(path, 250, now=Clock(DEC)).used == 0


def test_budget_rejects_a_non_positive_limit(tmp_path):
    with pytest.raises(ValueError):
        MonthlyBudget(tmp_path / "u.json", 0)


# ------------------------------------------------------------------------------------------- disk cache


def test_disk_cache_survives_a_restart_and_expires(tmp_path):
    tmp_path = tmp_path / "cache"
    clock = Clock(1000.0)
    key = ("https://api.oddspapi.io/v4/markets", (("apiKey", "secret-key"), ("language", "en")), False)
    DiskTTLCache(tmp_path, clock=clock).set(key, [{"marketId": 1}], ttl=60)
    fresh = DiskTTLCache(tmp_path, clock=clock)  # new process: empty memory
    assert fresh.get(key) == [{"marketId": 1}]
    clock.now = 1061.0
    assert DiskTTLCache(tmp_path, clock=clock).get(key) is None
    assert list(tmp_path.iterdir()) == []  # expired entry removed


def test_disk_cache_never_writes_the_api_key(tmp_path):
    tmp_path = tmp_path / "cache"
    key = ("https://api.oddspapi.io/v4/markets", (("apiKey", "secret-key"),), False)
    DiskTTLCache(tmp_path).set(key, {"ok": 1}, ttl=60)
    for f in tmp_path.iterdir():
        assert "secret-key" not in f.name and "secret-key" not in f.read_text()


def test_disk_cache_ignores_a_corrupt_entry(tmp_path):
    tmp_path = tmp_path / "cache"
    cache = DiskTTLCache(tmp_path)
    key = ("u", (), False)
    cache.set(key, {"a": 1}, ttl=60)
    next(tmp_path.iterdir()).write_text("garbage")
    assert DiskTTLCache(tmp_path).get(key) is None


# ------------------------------------------------------------------------------------------- wired into OddsPapi


async def test_oddspapi_counts_only_billable_network_calls(tmp_path):
    api = Api()
    p = provider(api, bookmakers="bet365,1xbet", usage_path=str(tmp_path / "u.json"), cache_dir=str(tmp_path / "c"))
    await p.odds()
    assert p.budget.used == len(billable(api)) == 5  # /v4/account is free and not counted
    await p.odds()
    assert p.budget.used == 5  # cached: nothing spent
    assert p.quota_status["monthly"]["used"] == 5


async def test_restart_reuses_the_disk_cache_and_spends_nothing(tmp_path):
    kw = dict(bookmakers="bet365", usage_path=str(tmp_path / "u.json"), cache_dir=str(tmp_path / "c"))
    first = Api()
    await provider(first, **kw).odds()
    spent = len(billable(first))
    second = Api()  # a new process: same files, empty memory
    p = provider(second, **kw)
    quotes = await p.odds()
    assert quotes and billable(second) == []
    assert p.budget.used == spent


async def test_local_monthly_limit_blocks_odds_before_spending(tmp_path):
    usage = tmp_path / "u.json"
    MonthlyBudget(usage, 250).spend(245)
    api = Api(request_count=0)  # the server would still allow it; our own counter must not
    p = provider(api, bookmakers="bet365,1xbet,sbobet", usage_path=str(usage), reserve=20)
    with pytest.raises(DataUnavailable) as err:
        await p.odds()
    assert err.value.kind == "quota"
    assert "odds-by-tournaments" not in billable(api)


async def test_server_count_is_adopted_by_the_local_counter(tmp_path):
    api = Api(request_count=100)
    p = provider(api, bookmakers="bet365", usage_path=str(tmp_path / "u.json"))
    await p.odds()
    assert p.budget.used >= 100


def test_app_builds_oddspapi_with_persistence_from_settings(tmp_path):
    from types import SimpleNamespace

    from football_hunter.data.providers import build_odds_providers
    s = SimpleNamespace(pinnfeed_key="", odds_api_key="", football_data_uk_enabled=False, oddspapi_key="k",
                        oddspapi_bookmakers="bet365", oddspapi_tournaments="england/premier-league",
                        oddspapi_min_interval_hours=12, oddspapi_reserve=20, oddspapi_monthly_limit=250,
                        oddspapi_cache_dir=str(tmp_path / "c"), oddspapi_usage_path=str(tmp_path / "u.json"))
    (p,) = build_odds_providers(s)
    assert isinstance(p.cache, DiskTTLCache) and p.budget is not None and p.budget.limit == 250
