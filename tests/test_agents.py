from football_hunter.analytics.agents import review_prediction


def test_review_prediction_flags_small_sample_and_stale_data():
    result = review_prediction(
        {"markets": {"1X2": {"home": 0.5, "draw": 0.25, "away": 0.25}}},
        historical_matches=12,
        data_age_hours=30,
    )
    assert result["score"] < 60
    assert any("العينة" in item for item in result["findings"])
    assert any("أقدم" in item for item in result["findings"])


def test_review_prediction_accepts_balanced_recent_evidence():
    result = review_prediction(
        {"markets": {"1X2": {"home": 0.45, "draw": 0.25, "away": 0.30}}},
        historical_matches=80,
        data_age_hours=1,
    )
    assert result["score"] == 100
    assert result["label"] == "جيدة"
