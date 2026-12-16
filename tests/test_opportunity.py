from datetime import datetime, timedelta, timezone

from football_hunter.analytics import opportunity as O

T0 = datetime(2025, 1, 1, tzinfo=timezone.utc)
AS_OF = T0 + timedelta(days=400)


def results(league, pairs, n=60, score=(1, 1)):
    out = []
    for k in range(n):
        h, a = pairs[k % len(pairs)]
        out.append(O.Result(T0 + timedelta(days=k), league, h, a, *score))
    return out


def test_insufficient_data_returns_no_probability():
    idx = O.ResultIndex(results("L", [("A", "B")], n=10))
    a = O.analyze_fixture(idx, "A", "B", "L", AS_OF)
    assert "insufficient" in a and "markets" not in a


def test_lower_division_league_uses_own_base_rate_and_flags_small_sample():
    rows = results("دوري الدرجة الثالثة", [("A", "B"), ("B", "A"), ("C", "D"), ("D", "C")], n=80)
    a = O.analyze_fixture(O.ResultIndex(rows), "A", "B", "دوري الدرجة الثالثة", AS_OF)
    assert a["base"]["scope"] == "league"
    assert a["markets"]["draw"]["base_rate"] == 1.0


def test_unknown_league_falls_back_to_global_and_says_so():
    rows = results("X", [("A", "B"), ("B", "A")], n=60)
    a = O.analyze_fixture(O.ResultIndex(rows), "A", "B", "ليغ جديد", AS_OF)
    assert a["base"]["scope"] == "global"
    assert any("المتوسط العام" in r for r in a["risks"])


def test_no_future_leakage():
    rows = results("L", [("A", "B"), ("B", "A")], n=60)
    idx = O.ResultIndex(rows)
    early = rows[40].kickoff
    a = O.analyze_fixture(idx, "A", "B", "L", early)
    assert a["base"]["n"] == 40  # strictly earlier matches only


def test_poor_data_quality_caps_confidence():
    assert O.confidence_label(95, 30) == "ضعيف"
    assert O.confidence_label(95, 50) == "متوسط"
    assert O.confidence_label(95, 90) == "قوي"
    assert O.confidence_label(10, 90) == "ضعيف"


def test_stale_data_lowers_reliability_and_overall():
    rows = results("L", [("A", "B"), ("B", "A"), ("C", "D"), ("D", "C")], n=120)
    idx = O.ResultIndex(rows)
    fresh = O.analyze_fixture(idx, "A", "C", "L", AS_OF, data_age_hours=1)
    stale = O.analyze_fixture(idx, "A", "C", "L", AS_OF, data_age_hours=200)
    assert stale["reliability"] < fresh["reliability"]
    assert stale["markets"]["draw"]["overall"] <= fresh["markets"]["draw"]["overall"]


def test_value_only_with_real_odds():
    rows = results("L", [("A", "B"), ("B", "A"), ("C", "D"), ("D", "C")], n=120)
    idx = O.ResultIndex(rows)
    none = O.analyze_fixture(idx, "A", "C", "L", AS_OF)
    assert all(m["value"] is None for m in none["markets"].values())
    assert any("أسعار" in x for x in none["missing"])
    priced = O.analyze_fixture(idx, "A", "C", "L", AS_OF, odds={("1X2", "draw"): 1.5})
    assert priced["markets"]["draw"]["value"]["odds"] == 1.5


def test_agents_report_labels_local_engines_and_handles_missing():
    assert O.agents_report({"insufficient": "x"})[0]["kind"] == O.AGENT_KIND
    rows = results("L", [("A", "B"), ("B", "A"), ("C", "D"), ("D", "C")], n=120)
    rep = O.agents_report(O.analyze_fixture(O.ResultIndex(rows), "A", "C", "L", AS_OF))
    assert len(rep) == 8 and all(r["kind"] == O.AGENT_KIND for r in rep)


def test_wilson_interval_and_shrinkage():
    lo, hi = O.wilson(5, 10)
    assert lo < 0.5 < hi and O.wilson(0, 0) == (0.0, 1.0)
    assert O.shrink(3, 3, 0.25) < 1.0


def test_backtest_is_leak_free_and_reports_baseline():
    from football_hunter.analytics.backtest import backtest
    rows = results("L", [("A", "B"), ("B", "A"), ("C", "D"), ("D", "C")], n=200)
    rep = backtest(rows)
    assert rep["test_matches"] < len(rows) and rep["roi"] is None
    o = rep["overall"]
    assert o["n"] > 0 and 0 <= o["brier"] <= 1 and "brier_baseline" in o
    assert "calibration" in o
    assert all({"bin", "n", "mean_pred", "observed"} <= item.keys() for item in o["calibration"])
    assert "insufficient" in backtest(rows[:30])

 

def test_provider_team_name_variants_match_same_historical_team():
    rows = [
        O.Result(T0 + timedelta(days=k), "L",
                 "FC Example" if k % 2 == 0 else "Rivals",
                 "Rivals" if k % 2 == 0 else "Example FC",
                 2 if k % 2 == 0 else 0,
                 0 if k % 2 == 0 else 1)
        for k in range(40)
    ]
    analysis = O.analyze_fixture(O.ResultIndex(rows), "Example", "Rivals", "L", AS_OF)
    assert "markets" in analysis
    assert analysis["form"]["Example"]["n"] >= 8
    assert analysis["form"]["Rivals"]["n"] >= 8


def test_results_fetched_after_prediction_time_are_excluded():
    rows = results("L", [("A", "B"), ("B", "A")], n=60)
    as_of = T0 + timedelta(days=100)
    rows = [
        row._replace(fetched_at=T0 + timedelta(days=80 if i < 40 else 120))
        for i, row in enumerate(rows)
    ]
    index = O.ResultIndex(rows)
    base = index.base_rates("L", as_of)
    assert base is not None and base["n"] == 40
    assert len(index.games("A", as_of)) == 40
    assert len(index.head_to_head("A", "B", as_of)) == 40


def test_venue_and_form_matching_normalize_team_name_variants():
    rows = [
        O.Result(T0 + timedelta(days=i), "L", "FC Example", "Rival", 2, 0)
        for i in range(5)
    ] + [
        O.Result(T0 + timedelta(days=i + 5), "L", "Rival", "Example FC", 0, 1)
        for i in range(5)
    ]
    index = O.ResultIndex(rows)
    assert len(index.games("Example", AS_OF, "home")) == 5
    assert len(index.games("Example", AS_OF, "away")) == 5
    assert O.form_stats("Example", rows)["ppg"] == 3.0
