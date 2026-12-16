import math
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from football_hunter import intel_commands
from football_hunter import performance as P
from football_hunter import service as S
from football_hunter.bridge import app
from football_hunter.config import get_settings
from football_hunter.data.providers import FixtureData
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from tests.conftest import make_history

KEY = "a-long-performance-key-123"
NOW = datetime.now(timezone.utc)


def enable(monkeypatch, token=KEY, public=False):
    monkeypatch.setenv("PERFORMANCE_PAGE_TOKEN", token)
    monkeypatch.setenv("PERFORMANCE_PAGE_PUBLIC", "true" if public else "false")
    get_settings.cache_clear()


def seed_picks():
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(60) + [FixtureData(
            "test", "evil", "TL", "Test League", "<script>alert(1)</script> FC", "Beta", NOW - timedelta(days=2),
            "FINISHED", 2, 0, NOW)])
        rows = s.query(D.Fixture).filter(D.Fixture.status == "FINISHED").order_by(D.Fixture.kickoff.desc()).limit(3)
        for fx, (won, price) in zip(rows, ((True, 2.0), (False, 1.8), (True, 2.5))):
            s.add(D.TrackedPick(fixture_id=fx.id, origin="auto", mode="balanced", market="1X2", selection="home",
                                label="فوز", tier="🥇 قوي", score=70, probability=0.55, conservative=0.5, price=price,
                                bookmaker="Bet365", kickoff=fx.kickoff, created_at=NOW - timedelta(days=3),
                                status="won" if won else "lost", profit=price - 1 if won else -1.0, clv=0.03))


def test_page_is_off_without_a_long_enough_key(monkeypatch):
    client = TestClient(app)
    enable(monkeypatch, token="")
    assert client.get("/performance").status_code == 404
    enable(monkeypatch, token="short")
    assert client.get("/performance?key=short").status_code == 404
    assert not P.page_enabled()


def test_wrong_or_missing_key_is_refused(monkeypatch):
    enable(monkeypatch)
    client = TestClient(app)
    assert client.get("/performance").status_code == 401
    assert client.get("/performance?key=wrong-key-wrong-key").status_code == 401
    assert client.get("/performance/data.json").status_code == 401


def test_page_shows_record_curve_and_escapes_untrusted_names(monkeypatch):
    enable(monkeypatch)
    seed_picks()
    response = TestClient(app).get(f"/performance?key={KEY}&days=30")
    assert response.status_code == 200
    html = response.text
    assert "سجل الاختيارات" in html and "تنبيهات حركة السعر" in html and "دقة نموذج الأهداف" in html
    assert '<div class="chart" data-chart="profit">' in html and "+1.50" in html  # kick-off order: +1.5 -1 +1
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert response.headers["cache-control"] == "no-store"
    assert "noindex" in response.headers["x-robots-tag"] and "default-src 'none'" in response.headers[
        "content-security-policy"]
    assert f"key={KEY}" in html  # period links keep the key


def test_public_mode_needs_no_key_and_json_mirrors_the_page(monkeypatch):
    enable(monkeypatch, token="", public=True)
    seed_picks()
    client = TestClient(app)
    assert client.get("/performance").status_code == 200
    data = client.get("/performance/data.json?days=0").json()
    assert data["record"]["settled"] == 3 and [p["profit"] for p in data["curve"]] == [1.5, 0.5, 1.5]
    assert {"steam", "accuracy", "sources", "generated_at"} <= set(data)


def test_empty_database_renders_explanations_instead_of_charts(monkeypatch):
    enable(monkeypatch)
    html = TestClient(app).get(f"/performance?key={KEY}").text
    assert "يظهر منحنى الربح بعد حسم اختيارين" in html and '<div class="chart" data-chart="profit">' not in html
    assert "لا توجد تنبيهات مسجلة" in html


def test_json_safe_and_nice_axis_steps():
    assert P.json_safe({"a": math.nan, "b": (1, 2), "c": NOW}) == {"a": None, "b": [1, 2], "c": NOW.isoformat()}
    assert P._nice_step(7.3) == 2 and P._nice_step(0.9) == 0.25


async def test_dashboard_command_gives_admins_the_link_privately(monkeypatch):
    from tests.test_intel_commands import full_bot, interaction

    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["dashboard"](i)
    assert "🔒" in i.response.send_message.await_args.args[0]
    monkeypatch.setenv("DISCORD_ALLOWED_USER_IDS", "1")
    enable(monkeypatch, token="")
    i = interaction()
    await bot.tree.commands["dashboard"](i)
    assert "غير مفعّلة" in i.response.send_message.await_args.args[0]
    enable(monkeypatch)
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "mo.example.app")
    i = interaction()
    await bot.tree.commands["dashboard"](i)
    call = i.response.send_message.await_args
    assert f"https://mo.example.app/performance?key={KEY}" in call.args[0] and call.kwargs["ephemeral"] is True
    assert intel_commands.dashboard_text() == call.args[0]



def test_tiny_p_values_are_shown_as_a_bound_not_as_zero():
    from football_hunter.intel_commands import p_value_text

    for fn in (P._p_value, p_value_text):
        assert fn(0.0) == "< 0.0001"      # a p-value is never exactly zero
        assert fn(0.00005) == "< 0.0001"
        assert fn(0.0023) == "0.0023"


def test_page_reports_coverage_and_patterns(monkeypatch):
    from datetime import timedelta as _td

    from football_hunter.data.providers import FixtureData

    enable(monkeypatch)
    with session_scope() as s:
        S.upsert_fixtures(s, [FixtureData("test", f"c{i}", "TL", "Test League", "Alpha", "Beta",
                                          NOW - _td(days=i + 2), "FINISHED", 2, 1, NOW,
                                          home_corners=6, away_corners=4, home_half_goals=1, away_half_goals=0)
                              for i in range(3)])
    data = TestClient(app).get(f"/performance/data.json?key={KEY}").json()
    cov = data["coverage"]
    assert cov["matches"] == 3 and cov["leagues"] >= 1
    assert cov["with_corners"] == 3 and cov["with_halves"] == 3
    html = TestClient(app).get(f"/performance?key={KEY}").text
    assert "تغطية البيانات" in html and "أنماط مثبتة إحصائياً" in html
    assert "مباريات مخزنة" in html

def test_source_health_does_not_hide_a_newer_error():
    with session_scope() as s:
        s.add(D.DataSource(
            name="health-test-failed",
            successes=1,
            failures=1,
            last_success_at=NOW - timedelta(hours=2),
            last_error="Latest request failed",
        ))
        s.add(D.DataSource(
            name="health-test-ok",
            successes=2,
            failures=0,
            last_success_at=NOW,
            last_error=None,
        ))

    with session_scope() as s:
        data = P.collect(s, 30, NOW)
        sources = {x["name"]: x["ok"] for x in data["sources"]}

    assert sources["health-test-failed"] is False
    assert sources["health-test-ok"] is True
    details = {x["name"]: x for x in data["sources"]}
    assert details["health-test-failed"]["successes"] == 1
    assert details["health-test-failed"]["failures"] == 1
    assert details["health-test-failed"]["has_error"] is True
    assert details["health-test-ok"]["successes"] == 2
    assert details["health-test-ok"]["failures"] == 0



def test_oddspapi_quota_snapshot_reads_local_file_without_writing(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    path = tmp_path / "usage.json"
    payload = {
        "provider": "OddsPapi",
        "month": NOW.strftime("%Y-%m"),
        "used": 66,
        "limit": 250,
        "updated_at": NOW.isoformat(),
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    before = path.read_bytes()
    monkeypatch.setattr(P, "get_settings", lambda: SimpleNamespace(oddspapi_usage_path=str(path)))

    result = P._quota_snapshot(NOW)
    assert len(result) == 1
    assert result[0]["used"] == 66
    assert result[0]["limit"] == 250
    assert result[0]["remaining"] == 184
    assert result[0]["current_month"] is True
    assert path.read_bytes() == before


def test_oddspapi_quota_snapshot_does_not_show_old_month_remaining(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    path = tmp_path / "usage.json"
    path.write_text(json.dumps({
        "provider": "OddsPapi",
        "month": "2020-01",
        "used": 66,
        "limit": 250,
        "updated_at": "2020-01-02T00:00:00+00:00",
    }), encoding="utf-8")
    monkeypatch.setattr(P, "get_settings", lambda: SimpleNamespace(oddspapi_usage_path=str(path)))

    result = P._quota_snapshot(NOW)
    assert result[0]["current_month"] is False
    assert result[0]["remaining"] is None


def test_oddspapi_quota_snapshot_ignores_invalid_file(monkeypatch, tmp_path):
    from types import SimpleNamespace

    path = tmp_path / "usage.json"
    path.write_text("{invalid", encoding="utf-8")
    monkeypatch.setattr(P, "get_settings", lambda: SimpleNamespace(oddspapi_usage_path=str(path)))
    assert P._quota_snapshot(NOW) == []
