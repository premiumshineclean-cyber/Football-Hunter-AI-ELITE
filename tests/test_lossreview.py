from football_hunter.analytics import lossreview as LR


def test_grade_markets_and_unsupported():
    assert LR.grade("1X2", "draw", 1, 1) is True
    assert LR.grade("1X2", "1", 0, 2) is False
    assert LR.grade("OU2.5", "over", 2, 1) is True
    assert LR.grade("OU2.5", "under", 2, 1) is False
    assert LR.grade("BTTS", "yes", 1, 0) is False
    assert LR.grade("corners", "over", 1, 0) is None


def test_review_links_exactly_and_flags_only_reliable_patterns():
    fx = [{"home": "A", "away": "B", "hg": 0, "ag": 0, "league": "L"}]
    bets = [{"home_team": "a", "away_team": "B", "market": "1X2", "selection": "draw", "odds": 3.2},
            {"home_team": "X", "away_team": "Y", "market": "1X2", "selection": "draw", "odds": 3.2},
            {"home_team": "A", "away_team": "B", "market": "corners", "selection": "over"}]
    r = LR.review(bets, fx)
    assert (r["linked"], r["unlinked"], r["ungradable"]) == (1, 1, 1) and r["weak_patterns"] == []


def test_weak_pattern_needs_minimum_sample():
    fx = [{"home": f"H{i}", "away": f"A{i}", "hg": 1, "ag": 0, "league": "L"} for i in range(12)]
    bets = [{"home_team": f"H{i}", "away_team": f"A{i}", "market": "1X2", "selection": "1" if i < 6 else "draw",
             "odds": 2.5 if i < 6 else 3.3} for i in range(12)]
    r = LR.review(bets, fx)
    assert r["overall_hit_rate"] == 0.5 and any("3.0-5.0" in w for w in r["weak_patterns"])
