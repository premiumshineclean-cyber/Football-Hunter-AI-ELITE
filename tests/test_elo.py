from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from football_hunter import service as S
from football_hunter.analytics.elo import (DEFAULT_START, TIER_START, EloEngine, EloParams, EloState, Match,
                                           OutcomeModel, fit_outcome_model, outcome)
from football_hunter.analytics.fusion import build_signals, pool
from football_hunter.db.session import session_scope
from tests.conftest import make_future, make_history

T0 = datetime(2025, 8, 1, 15, tzinfo=timezone.utc)


def test_winner_gains_what_loser_loses_and_big_wins_move_more():
    st = EloState(EloParams(k=20, home_advantage=40))
    st.update(Match(T0, "PL", "Arsenal FC", "Chelsea FC", 1, 0))
    a, c = st.ratings["arsenal"], st.ratings["chelsea"]
    assert a > TIER_START["PL"] > c and a + c == pytest.approx(2 * TIER_START["PL"])
    small = a - TIER_START["PL"]
    st2 = EloState(EloParams(k=20, home_advantage=40))
    st2.update(Match(T0, "PL", "Arsenal", "Chelsea", 4, 0))
    assert st2.ratings["arsenal"] - TIER_START["PL"] > small
    # Spelling variants share one rating.
    st.update(Match(T0 + timedelta(days=7), "PL", "Arsenal", "Chelsea", 0, 0))
    assert st.games["arsenal"] == 2


def test_tier_priors_and_regression_after_a_long_break():
    st = EloState(EloParams(regression=0.5))
    assert st._rating("Lower Town", "FDUK-E2", T0) == TIER_START["FDUK-E2"]
    assert st._rating("Nowhere FC", "XYZ", T0) == DEFAULT_START
    st.ratings["lower town"] = 1500.0
    st.last["lower town"] = T0
    assert st._rating("Lower Town", "FDUK-E2", T0 + timedelta(days=90)) == pytest.approx(
        0.5 * 1500 + 0.5 * TIER_START["FDUK-E2"])


def test_ordered_logit_recovers_a_known_model_and_sums_to_one():
    rng = np.random.default_rng(3)
    truth = OutcomeModel(beta=0.006, c1=-0.6, c2=0.55)
    diffs = rng.normal(40, 180, 6000)
    outs = []
    for d in diffs:
        h, x, a = truth.probabilities(d)
        outs.append(rng.choice(["home", "draw", "away"], p=[h, x, a]))
    fitted = fit_outcome_model(list(diffs), outs)
    assert fitted.beta == pytest.approx(truth.beta, rel=0.15)
    assert fitted.c1 == pytest.approx(truth.c1, abs=0.1) and fitted.c2 == pytest.approx(truth.c2, abs=0.1)
    probs = fitted.probabilities(120)
    assert sum(probs) == pytest.approx(1.0) and probs[0] > probs[2]
    assert outcome(2, 2) == "draw"


def test_engine_needs_enough_games_before_it_predicts():
    matches = [Match(T0 + timedelta(days=i), "PL", "A" if i % 2 else "B", "B" if i % 2 else "A", i % 3, 1)
               for i in range(20)]
    engine = EloEngine.build(matches)
    probs = engine.probabilities("A", "B", "PL", T0 + timedelta(days=30))
    assert probs and sum(probs[("1X2", k)] for k in ("home", "draw", "away")) == pytest.approx(1.0)
    assert engine.probabilities("A", "Newcomer", "PL", T0 + timedelta(days=30)) is None
    assert [name for name, _, _ in engine.table()] == sorted({"A", "B"}, key=lambda n: -engine.state.ratings[n.lower()])


def test_scan_uses_internal_elo_when_no_external_feed_answers():
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(160) + make_future())
        rows = S.intelligence_scan(s, days=3)
        families = {fam for row in rows for e in row["evaluations"] if e.market == "1X2" for fam in e.families}
        assert "elo" in families
        # Cached: a second build with unchanged results returns the same engine object.
        assert S.elo_engine(s) is S.elo_engine(s)


def test_market_dominates_the_fusion_when_it_exists():
    signals = build_signals(market_probability=0.50, market_kind="sharp", market_quality=100,
                            model_probability=0.65, form_probability=0.65, elo_probability=0.65, reliability=100)
    fused = pool(signals)
    assert 0.50 < fused < 0.53  # models nudge, they do not override the sharp line
    no_market = build_signals(model_probability=0.60, elo_probability=0.64, form_probability=0.55, reliability=100)
    assert 0.59 < pool(no_market) < 0.63
