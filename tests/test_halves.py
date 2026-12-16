import math
from datetime import datetime, timedelta, timezone

from football_hunter import patterns as PAT
from football_hunter import service as S
from football_hunter.data.providers import FixtureData
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from tests.test_intel_commands import full_bot, interaction

NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)


def played(home, away, hg, ag, hh, ah, days_ago, ext=None, code="PL", league="Premier League"):
    """A finished match with its half-time score."""
    return FixtureData("football-data.co.uk", ext or f"{home}{away}{days_ago}", code, league,
                       home, away, NOW - timedelta(days=days_ago), "FINISHED", hg, ag, NOW,
                       home_half_goals=hh, away_half_goals=ah)


def upcoming(home, away, ext="up"):
    return FixtureData("test", ext, "PL", "Premier League", home, away, NOW + timedelta(days=1),
                       "TIMED", None, None, NOW)


# ------------------------------------------------------------------ data
def test_each_half_is_read_separately():
    with session_scope() as s:
        S.upsert_fixtures(s, [played("Alpha", "Beta", 3, 1, 1, 0, 2)])
        first = S.stat_matches(s, "first_half")[0]
        second = S.stat_matches(s, "second_half")[0]
        assert (first.home_value, first.away_value) == (1, 0)
        assert (second.home_value, second.away_value) == (2, 1)  # full time minus half time


def test_a_half_time_score_above_the_final_score_is_dropped():
    with session_scope() as s:
        S.upsert_fixtures(s, [played("Alpha", "Beta", 1, 0, 2, 0, 3, ext="corrupt"),  # impossible
                              played("Gamma", "Delta", 2, 2, 1, 1, 4, ext="fine")])
        rows = S.stat_matches(s, "first_half")
        assert [r.home for r in rows] == ["Gamma"]  # the corrupt row never reaches the model


def test_matches_without_a_half_time_score_are_skipped():
    with session_scope() as s:
        S.upsert_fixtures(s, [FixtureData("x", "nohalf", "PL", "Premier League", "Alpha", "Beta",
                                          NOW - timedelta(days=2), "FINISHED", 2, 1, NOW)])
        assert S.stat_matches(s, "first_half") == []


# ------------------------------------------------------------------ model
def history(n=30):
    """Alpha starts fast, Zeta finishes strong."""
    rows = []
    for k in range(2, n + 2):
        rows.append(played("Alpha", "Zeta", 2, 1, 2, 0, k, ext=f"az{k}"))
        rows.append(played("Zeta", "Alpha", 2, 1, 0, 1, k, ext=f"za{k}"))
    return rows


def test_halves_prediction_separates_the_two_halves():
    with session_scope() as s:
        S.upsert_fixtures(s, history() + [upcoming("Alpha", "Zeta")])
        fx = s.query(D.Fixture).filter_by(external_id="up").one()
        out = S.predict_halves(s, fx)
        assert set(out) >= {"first_half", "second_half", "split"}
        first, second = out["first_half"], out["second_half"]
        # Alpha scores all its goals before half time in this history.
        assert first["expected_home"] > second["expected_home"]
        for half in (first, second):
            one = half["markets"]["1X2"]
            assert math.isclose(sum(one.values()), 1, abs_tol=1e-9)
            assert math.isclose(half["markets"]["OU0.5"]["over"] + half["markets"]["OU0.5"]["under"], 1, abs_tol=1e-9)
            assert half["markets"]["OU0.5"]["over"] > half["markets"]["OU1.5"]["over"]
        assert math.isclose(out["split"]["first_share"] + out["split"]["second_share"], 1, abs_tol=1e-9)
        assert out["split"]["busier_half"] in ("first", "second")


def test_no_half_data_returns_nothing_rather_than_a_guess():
    with session_scope() as s:
        S.upsert_fixtures(s, [upcoming("Nobody", "Stranger", ext="u2")])
        fx = s.query(D.Fixture).filter_by(external_id="u2").one()
        assert S.predict_halves(s, fx) is None


# ------------------------------------------------------------------ patterns
def test_half_time_patterns_need_significance():
    rows = []
    # League baseline: goals spread across both halves.
    for i in range(70):
        hh, ah = (1, 0) if i % 2 else (0, 0)
        rows.append(played(f"Base{i % 7}", f"Base{(i + 1) % 7}", 2, 1, hh, ah, i + 2, ext=f"b{i}"))
    # Fast FC leads at half time nearly every match.
    for i in range(24):
        rows.append(played("Fast FC", f"Base{i % 7}", 3, 1, 2, 0, i + 2, ext=f"f{i}"))
    with session_scope() as s:
        S.upsert_fixtures(s, rows)
        found = PAT.scan(s)
    fast = [p for p in found if p.team == "Fast FC" and p.kind in PAT.HALF_CHECKS]
    assert fast, "a team leading at half time far above its league should be detected"
    lead = next(p for p in fast if p.kind == "leads_at_half")
    assert lead.rate > lead.base_rate and lead.p_value <= PAT.ALPHA and lead.matches >= PAT.MIN_MATCHES


def test_half_checks_ignore_matches_without_a_half_time_score():
    rows = [played("Half FC", f"O{i}", 2, 0, 1, 0, i + 2, ext=f"h{i}") for i in range(14)]
    rows += [FixtureData("x", f"n{i}", "PL", "Premier League", "Half FC", f"O{i}",
                         NOW - timedelta(days=i + 40), "FINISHED", 2, 0, NOW) for i in range(10)]
    with session_scope() as s:
        S.upsert_fixtures(s, rows)
        matches = [m for m in PAT.team_matches(s) if m.team == "Half FC"]
    assert len(matches) == 24 and sum(1 for m in matches if m.half_for is not None) == 14


def test_second_half_values_derive_from_both_scores():
    m = PAT.TeamMatch("A", "L", True, 3, 2, NOW, half_for=1, half_against=2)
    assert m.second_half_for == 2 and m.second_half_against == 0
    bare = PAT.TeamMatch("A", "L", True, 3, 2, NOW)
    assert bare.second_half_for is None and bare.second_half_against is None


# ------------------------------------------------------------------ command
async def test_halves_command_reports_both_halves(monkeypatch):
    with session_scope() as s:
        S.upsert_fixtures(s, history() + [upcoming("Alpha", "Zeta", ext="cmd")])
        fid = s.query(D.Fixture).filter_by(external_id="cmd").one().id
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["halves"](i, fid)
    embed = i.followup.send.await_args.kwargs["embed"]
    text = " ".join(f.name + f.value for f in embed.fields)
    assert "الشوط الأول" in text and "الشوط الثاني" in text
    assert "نتيجة الشوط" in text and "توزيع الأهداف" in text
    i2 = interaction()
    await bot.tree.commands["halves"](i2, 999999)
    assert "لم أجد" in i2.followup.send.await_args.args[0]


async def test_halves_command_explains_missing_data(monkeypatch):
    with session_scope() as s:
        S.upsert_fixtures(s, [upcoming("Nobody", "Stranger", ext="empty")])
        fid = s.query(D.Fixture).filter_by(external_id="empty").one().id
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["halves"](i, fid)
    embed = i.followup.send.await_args.kwargs["embed"]
    assert "لا توجد بيانات كافية" in embed.fields[0].name


# ------------------------------------------------------------------ deep match
async def test_deep_match_connects_every_engine(monkeypatch):
    from tests.test_intel_commands import seed_market

    fid = seed_market()  # fixtures, odds and enough history for the model
    with session_scope() as s:
        fx = s.get(D.Fixture, fid)
        home, away = fx.home_team.name, fx.away_team.name
        # Give the two sides a half-time record in this fixture's own league.
        code = fx.league.code if fx.league else "TL"
        name = fx.league.name if fx.league else "Test League"
        S.upsert_fixtures(s, [played(home, away, 2, 1, 1, 0, k, ext=f"dm{k}", code=code, league=name)
                              for k in range(2, 32)])
    bot = full_bot(monkeypatch)
    bot.news = None
    i = interaction()
    await bot.tree.commands["deep_match"](i, fid, False)
    embeds = i.followup.send.await_args.kwargs["embeds"]
    assert len(embeds) == 2
    text = " ".join(f.name + f.value for e in embeds for f in e.fields)
    assert "نموذج الأهداف" in text and "الشوطان" in text and "السوق" in text
    assert "فك شفرة" in embeds[0].title


async def test_deep_match_names_what_is_missing_instead_of_hiding_it(monkeypatch):
    with session_scope() as s:
        S.upsert_fixtures(s, [upcoming("Nobody", "Stranger", ext="bare")])
        fid = s.query(D.Fixture).filter_by(external_id="bare").one().id
    bot = full_bot(monkeypatch)
    bot.news = None
    i = interaction()
    await bot.tree.commands["deep_match"](i, fid, False)
    embeds = i.followup.send.await_args.kwargs["embeds"]
    text = " ".join(f.name + f.value for e in embeds for f in e.fields)
    assert "غير متوفر (لم يُخمَّن)" in text
    assert "نموذج الأهداف" in text and "تحليل الشوطين" in text  # listed as missing, not silently dropped
    i2 = interaction()
    await bot.tree.commands["deep_match"](i2, 999999, False)
    assert "لم أجد" in i2.followup.send.await_args.args[0]


# ------------------------------------------------------------------ team profile
def league_history(team="Alpha", n=26):
    """Enough matches for Elo, form and the per-half rates to exist."""
    rows = []
    others = ["Zeta", "Beta", "Gamma", "Delta", "Epsilon"]
    for k in range(n):
        other = others[k % len(others)]
        if k % 2:
            rows.append(played(team, other, 2, 0, 1, 0, k + 2, ext=f"tp{k}"))
        else:
            rows.append(played(other, team, 0, 1, 0, 1, k + 2, ext=f"tp{k}"))
    for k in range(n):  # give the other sides their own games so the league has a base rate
        rows.append(played(others[k % 5], others[(k + 1) % 5], 1, 1, 0, 1, k + 40, ext=f"tq{k}"))
    return rows


def test_team_profile_gathers_every_engine_that_has_data():
    with session_scope() as s:
        S.upsert_fixtures(s, league_history())
        p = S.team_profile(s, "Alpha")
        assert p is not None and p["name"] == "Alpha"
        assert p["rank"] >= 1 and p["rated_teams"] >= 1 and p["games"] > 0
        assert p["form"]["n"] > 0 and p["form"]["wins"] + p["form"]["draws"] + p["form"]["losses"] == p["form"]["n"]
        assert p["form"]["gf"] > p["form"]["ga"]  # Alpha wins every match in this history
        assert "first_half" in p["stats"] and "second_half" in p["stats"]
        assert p["league"] == "Premier League"


def test_team_profile_matches_a_close_spelling_and_refuses_a_stranger():
    with session_scope() as s:
        S.upsert_fixtures(s, league_history())
        assert S.team_profile(s, "Alpha FC")["name"] == "Alpha"  # close spelling resolves
        assert S.team_profile(s, "Nowhere United") is None       # a stranger is refused, not guessed


def test_team_profile_counts_one_row_per_real_match():
    with session_scope() as s:
        rows = league_history()
        # The same real match arriving from a second source must not double the form sample.
        # (Alpha also plays a different opponent that day, which must still be counted.)
        duplicate = FixtureData("football-data.org", "dup", "PL", "Premier League", "Alpha", "Zeta",
                                NOW - timedelta(days=3), "FINISHED", 2, 0, NOW)
        S.upsert_fixtures(s, rows + [duplicate, played("Alpha", "Zeta", 2, 0, 1, 0, 3, ext="dup-fduk")])
        p = S.team_profile(s, "Alpha")
        same_match = [m for m in p["recent"]
                      if m["opponent"] == "Zeta" and m["kickoff"].date() == (NOW - timedelta(days=3)).date()]
        assert len(same_match) == 1  # two sources, one real match


async def test_team_intelligence_command(monkeypatch):
    with session_scope() as s:
        S.upsert_fixtures(s, league_history())
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["team_intelligence"](i, "Alpha")
    embed = i.followup.send.await_args.kwargs["embed"]
    text = (embed.description or "") + " ".join(f.name + f.value for f in embed.fields)
    assert "تصنيف Elo" in text and "الشكل في آخر" in text and "آخر النتائج" in text
    i2 = interaction()
    await bot.tree.commands["team_intelligence"](i2, "Nowhere United")
    assert "لم أجد فريقاً" in i2.followup.send.await_args.args[0]
