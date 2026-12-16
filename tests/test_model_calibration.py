import dataclasses
import math
import random
from datetime import datetime, timedelta, timezone

import pytest

from football_hunter import service as S
from football_hunter.analytics import calibration as C
from football_hunter.analytics import models as M
from football_hunter.data import football_data_uk as FD
from football_hunter.data.providers import FixtureData
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from tests.conftest import TEAMS, make_future, make_history

NOW = datetime(2026, 11, 1, tzinfo=timezone.utc)


def season(n=300, seed=3, shots=False, start=NOW - timedelta(days=300)):
    rnd = random.Random(seed)
    rows = []
    for k in range(n):
        h, a = rnd.sample(TEAMS, 2)
        hg, ag = rnd.randint(0, 3), rnd.randint(0, 2)
        rows.append(M.Result(h, a, hg, ag, start + timedelta(days=k * 300 / n),
                             hg + 3 if shots else None, ag + 3 if shots else None))
    return rows


# ------------------------------------------------------------------ scoring model
def test_plain_tuples_still_work_and_probabilities_stay_coherent():
    r = M.fit_ratings([(x.home, x.away, x.hg, x.ag) for x in season()])
    p = M.predict_match(r, "Alpha", "Beta")["markets"]
    assert math.isclose(sum(p["1X2"].values()), 1, abs_tol=1e-9)
    assert r.shots_used == 0 and r.home_avg and r.away_avg


def test_recent_matches_weigh_more_than_old_ones():
    old = [M.Result("Alpha", t, 0, 3, NOW - timedelta(days=400 + k)) for k, t in enumerate(TEAMS[1:] * 4)]
    recent = [M.Result("Alpha", t, 3, 0, NOW - timedelta(days=10 + k)) for k, t in enumerate(TEAMS[1:] * 2)]
    filler = season()
    decayed = M.fit_ratings(old + recent + filler, now=NOW)
    flat = M.fit_ratings(old + recent + filler, now=NOW, decay=0)
    assert decayed.attack["Alpha"] > flat.attack["Alpha"]  # the recent good run counts more


def test_shots_on_target_soften_lucky_and_unlucky_scorelines():
    rows = season()
    rows = [r._replace(hst=4, ast=4) for r in rows]
    # Alpha keeps winning 1-0 while being out-shot 1 to 9 on target: goals flatter it.
    lucky = [M.Result("Alpha", t, 1, 0, NOW - timedelta(days=k + 1), 1, 9) for k, t in enumerate(TEAMS[1:] * 3)]
    with_shots = M.fit_ratings(rows + lucky, now=NOW)
    goals_only = M.fit_ratings(rows + lucky, now=NOW, goals_weight=1.0)
    assert with_shots.shots_used == len(rows + lucky) and goals_only.shots_used == 0
    assert with_shots.defence["Alpha"] > goals_only.defence["Alpha"]  # conceding chances is not ignored


def test_opponent_strength_is_taken_into_account():
    rows = []
    for k in range(40):  # Beta beats the weak Zeta, Gamma beats the strong Alpha, same scores
        rows.append(M.Result("Alpha", "Zeta", 3, 0, NOW - timedelta(days=k)))
        rows.append(M.Result("Beta", "Zeta", 2, 1, NOW - timedelta(days=k)))
        rows.append(M.Result("Gamma", "Alpha", 2, 1, NOW - timedelta(days=k)))
    r = M.fit_ratings(rows, now=NOW)
    assert r.attack["Gamma"] > r.attack["Beta"]


# ------------------------------------------------------------------ calibration
def test_overconfident_binary_probabilities_get_a_flatter_slope():
    rnd = random.Random(1)
    probs, outcomes = [], []
    for _ in range(4000):
        true = rnd.uniform(0.3, 0.7)
        stated = 1 / (1 + math.exp(-2 * math.log(true / (1 - true))))  # twice as extreme as reality
        probs.append(stated)
        outcomes.append(rnd.random() < true)
    cal = C.fit_binary(probs, outcomes)
    assert 0.35 < cal.b < 0.7 and cal.n == 4000
    assert abs(cal.apply(0.8) - 0.67) < 0.06


def test_small_samples_keep_the_identity_mapping():
    cal = C.fit_binary([0.9] * 50, [False] * 50)
    assert (cal.a, cal.b) == (0.0, 1.0) and cal.apply(0.9) == pytest.approx(0.9)
    assert not C.Calibrator().active


def test_corrected_markets_stay_coherent():
    calibrator = C.Calibrator(C.OutcomeCalibration(1.3, (0.0, 0.15, 0.0), 500),
                              {"OU2.5": C.BinaryCalibration(0.1, 0.7, 500)}, NOW)
    raw = M.predict_match(M.fit_ratings(season(), now=NOW), "Alpha", "Beta")["markets"]
    out = calibrator.apply(raw)
    one = out["1X2"]
    assert math.isclose(sum(one.values()), 1, abs_tol=1e-9)
    assert out["DC"]["1X"] == pytest.approx(one["home"] + one["draw"])
    assert out["OU2.5"]["over"] + out["OU2.5"]["under"] == pytest.approx(1)
    assert out["OU1.5"] == raw["OU1.5"]  # no fitted correction -> untouched
    assert raw["1X2"] != one  # the input is not modified in place
    assert calibrator.applies_to(NOW + timedelta(days=1)) and not calibrator.applies_to(NOW - timedelta(days=1))


def test_walk_forward_samples_only_use_earlier_matches(monkeypatch):
    rows = season(400)
    seen = []
    real_fit = M.fit_ratings

    def spy(results, *a, now=None, **k):
        seen.append((max(r.kickoff for r in results), now))
        return real_fit(results, *a, now=now, **k)

    monkeypatch.setattr(M, "fit_ratings", spy)
    samples = C.walk_forward_samples({"L": rows}, min_history=150)
    assert samples and seen and all(last < cutoff for last, cutoff in seen)
    assert all(s["kickoff"] >= rows[150].kickoff for s in samples)
    report = C.accuracy_report(samples)
    assert report["train"] + report["test"] == len(samples) and report["1X2"]["n"] == report["test"]



def test_corrections_that_did_not_help_out_of_sample_stay_switched_off(monkeypatch):
    monkeypatch.setattr(C, "MIN_SAMPLES", 50)
    samples = C.walk_forward_samples({"L": season(600)}, min_history=150)
    cal = C.proven_calibrator(samples, {"gains": {"1X2": -0.01, "OU2.5": 0.02}})
    assert cal.enabled("OU2.5") and not cal.enabled("1X2") and not cal.enabled("BTTS")
    raw = samples[-1]["markets"]
    out = cal.apply(raw)
    assert out["1X2"] == raw["1X2"] and out["BTTS"] == raw["BTTS"] and out["OU2.5"] != raw["OU2.5"]
    report = C.accuracy_report(samples)
    assert set(report["gains"]) == {"1X2", *C.BINARY_MARKETS}

# ------------------------------------------------------------------ data plumbing
def test_football_data_uk_reads_shots_of_finished_matches():
    provider = FD.FootballDataUK("E0")
    row = {"Div": "E0", "Date": "01/11/26", "Time": "15:00", "HomeTeam": "Arsenal", "AwayTeam": "Chelsea",
           "FTHG": "2", "FTAG": "1", "HS": "14", "AS": "9", "HST": "6", "AST": "3"}
    fx = provider._fixture(row, "E0", NOW, finished=True)
    assert (fx.home_shots, fx.away_shots, fx.home_shots_target, fx.away_shots_target) == (14, 9, 6, 3)
    upcoming = provider._fixture(row, "E0", NOW, finished=False)
    assert upcoming.home_shots_target is None


def test_a_source_without_shots_never_erases_them_and_the_shots_copy_wins():
    kickoff = NOW - timedelta(days=3)
    with_shots = FixtureData("football-data.co.uk", "x1", "PL", "Premier League", "Arsenal", "Chelsea", kickoff,
                             "FINISHED", 2, 1, NOW, 14, 9, 6, 3)
    without = FixtureData("football-data.org", "77", "PL", "Premier League", "Arsenal", "Chelsea", kickoff,
                          "FINISHED", 2, 1, NOW)
    with session_scope() as s:
        S.upsert_fixtures(s, [without, with_shots])
        S.upsert_fixtures(s, [dataclasses.replace(with_shots, home_shots_target=None, away_shots_target=None)])
        stored = s.query(D.Fixture).filter_by(source="football-data.co.uk").one()
        assert (stored.home_shots_target, stored.away_shots_target) == (6, 3)
        rows = S.finished_matches(s)
        assert len(rows) == 1 and (rows[0].hst, rows[0].ast) == (6, 3)
        assert S.finished_results(s) == [("Arsenal", "Chelsea", 2, 1)]


def test_predictions_are_calibrated_only_for_fixtures_after_the_calibration_data(monkeypatch):
    monkeypatch.setattr(C, "MIN_SAMPLES", 50)
    S._CALIBRATION_CACHE.clear()
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(400) + make_future())
        info = S.model_calibration(s)
        assert info["samples"] > 50 and info["calibrator"].active
        assert S.model_calibration(s) is info  # cached until the stored results change
        future = S.fixtures_between(s, datetime.now(timezone.utc), datetime.now(timezone.utc) + timedelta(days=2))[0]
        pred = S.predict_fixture(s, future)
        assert pred["calibrated"] and pred["markets"] != pred["raw_markets"]
        assert math.isclose(sum(pred["markets"]["1X2"].values()), 1, abs_tol=1e-9)


async def test_accuracy_command_reports_raw_calibrated_and_market(monkeypatch):
    from football_hunter import intel_commands
    from tests.test_intel_commands import full_bot, interaction

    monkeypatch.setattr(C, "MIN_SAMPLES", 50)
    S._CALIBRATION_CACHE.clear()
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(400))
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["accuracy"](i)
    embed = i.followup.send.await_args.kwargs["embed"]
    text = " ".join(f.name + f.value for f in embed.fields)
    assert "قبل التصحيح" in text and "بعد التصحيح" in text and "📏" in text
    empty = intel_commands.accuracy_embed({"report": {}})
    assert "لا توجد بيانات كافية" in empty.fields[0].name
