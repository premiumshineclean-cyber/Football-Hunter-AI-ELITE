from datetime import datetime, timedelta, timezone

from football_hunter import learning as LEARN
from football_hunter import service as S
from football_hunter.analytics import lossreview as LR
from football_hunter.data.providers import FixtureData
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from tests.test_intel_commands import full_bot, interaction

NOW = datetime.now(timezone.utc)


# ------------------------------------------------------------------ linking
def test_ocr_spellings_link_to_the_stored_fixture():
    fixtures = [{"id": 1, "home": "Man United", "away": "Liverpool", "hg": 2, "ag": 1, "league": "PL"},
                {"id": 2, "home": "Arsenal", "away": "Chelsea", "hg": 0, "ag": 0, "league": "PL"}]
    assert LR.link_bet({"home_team": "Man Utd", "away_team": "Liverpool"}, fixtures)["id"] == 1
    assert LR.link_bet({"home_team": "Manchester United", "away_team": "Liverpool FC"}, fixtures)["id"] == 1
    assert LR.link_bet({"home_team": "Arsenal", "away_team": "Chelsea"}, fixtures)["id"] == 2


def test_unknown_or_ambiguous_teams_are_never_linked():
    fixtures = [{"id": 1, "home": "Man United", "away": "Liverpool", "hg": 2, "ag": 1, "league": "PL"},
                {"id": 2, "home": "Man United", "away": "Liverpool", "hg": 0, "ag": 3, "league": "PL"}]
    assert LR.link_bet({"home_team": "Man United", "away_team": "Liverpool"}, fixtures) is None  # two candidates
    assert LR.link_bet({"home_team": "Nowhere FC", "away_team": "Nobody"}, fixtures) is None
    assert LR.link_bet({"home_team": None, "away_team": "Liverpool"}, fixtures) is None


# ------------------------------------------------------------------ memory
def seed(monkeypatch, bets):
    """Store finished fixtures plus the user's confirmed bets on them."""
    with session_scope() as s:
        rows = []
        for n, (home, away, hg, ag, *_rest) in enumerate(bets):
            rows.append(FixtureData("test", f"m{n}", "TL", "Test League", home, away,
                                    NOW - timedelta(days=n + 2), "FINISHED", hg, ag, NOW))
        S.upsert_fixtures(s, rows)
        user = S.get_user(s, 1, "ar")
        for n, (home, away, hg, ag, market, selection, odds) in enumerate(bets):
            s.add(D.HistoricalBet(user_id=user.id, home_team=home, away_team=away, market=market,
                                  selection=selection, odds=odds, result="pending",
                                  verification="confirmed", created_at=NOW - timedelta(days=n + 1)))
        return user.id


def test_bets_are_graded_from_the_real_score():
    with session_scope() as s:
        uid = seed(None, [("Alpha", "Beta", 2, 0, "1X2", "home", 1.8),      # won
                          ("Gamma", "Delta", 0, 1, "1X2", "home", 2.1),      # lost
                          ("Epsilon", "Zeta", 1, 1, "BTTS", "yes", 1.7)])    # won
        out = LEARN.linked_bets(s, uid)
        assert out["total"] == 3 and len(out["linked"]) == 3 and out["unlinked"] == 0
        assert [b["won"] for b in sorted(out["linked"], key=lambda b: b["home_team"])] == [True, True, False]


def test_a_bet_with_no_stored_fixture_is_counted_as_unlinked_not_dropped():
    with session_scope() as s:
        user = S.get_user(s, 1, "ar")
        s.add(D.HistoricalBet(user_id=user.id, home_team="Ghost", away_team="Phantom", market="1X2",
                              selection="home", odds=2.0, result="pending", verification="confirmed"))
        s.flush()
        out = LEARN.linked_bets(s, user.id)
        assert out["total"] == 1 and out["linked"] == [] and out["unlinked"] == 1


def test_an_ungradable_market_is_reported_separately():
    with session_scope() as s:
        uid = seed(None, [("Alpha", "Beta", 2, 0, "CORNERS", "over", 1.9)])
        out = LEARN.linked_bets(s, uid)
        assert out["ungradable"] == 1 and out["linked"] == []


def test_memory_summarises_rate_and_sample_warning():
    with session_scope() as s:
        uid = seed(None, [("Alpha", "Beta", 2, 0, "1X2", "home", 1.8),
                          ("Gamma", "Delta", 0, 1, "1X2", "home", 2.1)])
        d = LEARN.memory(s, uid)
        assert d["graded"] == 2 and d["wins"] == 1 and d["hit_rate"] == 0.5
        assert d["reliable"] is False  # two bets is nowhere near enough
        assert d["by_market"]["1X2"]["n"] == 2


def test_the_model_opinion_cannot_see_the_result_it_is_judged_against(monkeypatch):
    """predict_fixture must only read matches played before the bet's own kick-off."""
    seen = {}
    real = S.finished_matches

    def spy(s, league_id=None, as_of=None):
        seen["as_of"] = as_of
        return real(s, league_id, as_of)

    with session_scope() as s:
        uid = seed(None, [("Alpha", "Beta", 2, 0, "1X2", "home", 1.8)])
        linked = LEARN.linked_bets(s, uid)["linked"]
        monkeypatch.setattr(S, "finished_matches", spy)
        opinions = LEARN.model_opinions(s, linked)
    assert len(opinions) == 1
    assert seen["as_of"] is not None  # history was cut off, not read wholesale
    kickoff = linked[0]["kickoff"]
    assert S._utc(seen["as_of"]) <= kickoff


def test_model_opinion_is_none_when_the_model_cannot_speak():
    with session_scope() as s:
        uid = seed(None, [("Alpha", "Beta", 2, 0, "1X2", "home", 1.8)])
        linked = LEARN.linked_bets(s, uid)["linked"]
        opinions = LEARN.model_opinions(s, linked)
    assert opinions[0]["model_probability"] is None  # one match is not a model


# ------------------------------------------------------------------ command
async def test_learning_memory_command_is_private_and_explains_an_empty_record(monkeypatch):
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["learning_memory"](i, 0)
    assert i.response.defer.await_args.kwargs.get("ephemeral") is True  # nobody else sees your bets
    embed = i.followup.send.await_args.kwargs["embed"]
    assert "لا يوجد سجل بعد" in embed.fields[0].name and "/upload" in embed.fields[0].value


async def test_learning_memory_command_reports_a_record(monkeypatch):
    seed(None, [("Alpha", "Beta", 2, 0, "1X2", "home", 1.8),
                ("Gamma", "Delta", 0, 1, "1X2", "home", 2.1)])
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["learning_memory"](i, 0)
    embed = i.followup.send.await_args.kwargs["embed"]
    text = " ".join(f.name + f.value for f in embed.fields)
    assert "الخلاصة" in text and "نسبة فوزك" in text and "العينة صغيرة" in text
