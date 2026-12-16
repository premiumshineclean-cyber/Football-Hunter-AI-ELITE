from datetime import datetime, timedelta, timezone

import pytest

from football_hunter.analytics import fusion as F
from football_hunter.analytics import market as MK
from football_hunter.analytics.odds import remove_margin

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def quotes(book, prices, market="1X2", age_hours=1.0, selections=("home", "draw", "away")):
    return [MK.Quote(book, market, sel, price, NOW - timedelta(hours=age_hours)) for sel, price in zip(selections, prices)]


def test_shin_probabilities_sum_to_one_and_correct_longshot_bias():
    shin, z = MK.shin_probabilities([1.8, 3.6, 4.5])
    proportional = remove_margin([1.8, 3.6, 4.5])
    assert sum(shin) == pytest.approx(1.0)
    assert z > 0
    # Shin assigns the favourite more and the longshot less than proportional normalisation.
    assert shin[0] > proportional[0] and shin[2] < proportional[2]
    with pytest.raises(ValueError):
        MK.shin_probabilities([1.0, 2.0])


def test_market_consensus_sharp_line_best_price_and_synthetic_books():
    data = (quotes("Pinnacle", (2.0, 3.5, 4.0)) + quotes("Bet365", (2.1, 3.3, 3.7))
            + quotes("Market Max", (2.4, 3.9, 4.6)) + quotes("Market Average", (2.02, 3.4, 3.8)))
    analysis = MK.analyze_market(data, now=NOW)
    home = analysis["markets"]["1X2"]["selections"]["home"]
    assert analysis["books"] == ["Bet365", "Pinnacle"]
    assert analysis["markets"]["1X2"]["has_sharp"]
    assert home["best_odds"] == 2.1 and home["best_book"] == "Bet365"  # Market Max is not purchasable
    assert home["max_odds"] == 2.4
    assert home["sharp"] == pytest.approx(MK.shin_probabilities([2.0, 3.5, 4.0])[0][0])
    assert home["ev_vs_sharp"] == pytest.approx(2.1 * home["sharp"] - 1)
    assert home["dispersion"] is not None
    assert 0 < analysis["quality"] <= 100


def test_incomplete_or_stale_markets_are_ignored_not_normalised():
    data = quotes("BookA", (2.0, 3.5), selections=("home", "draw")) + quotes("BookB", (2.0, 3.4, 3.9), age_hours=40)
    analysis = MK.analyze_market(data, now=NOW, max_age_hours=24)
    assert analysis["markets"] == {}
    assert analysis["quality"] == 0


def test_arbitrage_is_detected_only_when_best_prices_sum_below_one():
    data = quotes("BookA", (2.3, 3.6, 3.2)) + quotes("BookB", (1.9, 4.2, 4.4))
    arb = MK.analyze_market(data, now=NOW)["markets"]["1X2"]["arbitrage"]
    assert arb is not None and arb["profit"] > 0
    assert sum(arb["stakes"].values()) == pytest.approx(1.0)
    assert arb["books"] == {"home": "BookA", "draw": "BookB", "away": "BookB"}
    normal = MK.analyze_market(quotes("BookA", (1.9, 3.4, 4.0)), now=NOW)
    assert normal["markets"]["1X2"]["arbitrage"] is None


def test_line_movement_detects_steam_and_drift():
    data = quotes("Pinnacle", (2.4, 3.4, 3.1), age_hours=20) + quotes("Pinnacle", (1.9, 3.6, 4.4), age_hours=1)
    sels = MK.analyze_market(data, now=NOW)["markets"]["1X2"]["selections"]
    assert sels["home"]["movement"]["direction"] == "steam"
    assert sels["away"]["movement"]["direction"] == "drift"
    assert sels["home"]["movement"]["price_change"] < 0


def test_sharp_value_lists_soft_prices_above_the_sharp_fair_line():
    data = quotes("Pinnacle", (2.0, 3.5, 4.0)) + quotes("SoftBook", (2.25, 3.2, 3.6))
    bets = MK.sharp_value_bets(MK.analyze_market(data, now=NOW), min_edge=0.02)
    assert [(b["bookmaker"], b["selection"]) for b in bets] == [("SoftBook", "home")]
    assert bets[0]["edge"] > 0.02


def test_fusion_rewards_agreement_and_penalises_conflict():
    agree = F.build_signals(market_probability=0.55, market_kind="sharp", market_quality=90,
                            model_probability=0.57, form_probability=0.56, reliability=85)
    conflict = F.build_signals(market_probability=0.40, market_kind="sharp", market_quality=90,
                               model_probability=0.62, form_probability=0.58, reliability=85)
    good = F.evaluate("1X2", "home", "home", agree, reliability=85, price=2.05, bookmaker="Bet365", market_quality=90)
    bad = F.evaluate("1X2", "home", "home", conflict, reliability=85, price=2.05, bookmaker="Bet365", market_quality=90)
    assert good.spread < 0.05 < bad.spread
    assert good.uncertainty < bad.uncertainty
    assert good.score > bad.score
    assert F.passes(good, "balanced")
    assert not F.passes(bad, "balanced")


def test_fusion_never_passes_single_source_trivial_or_unpriced_value_picks():
    only_market = F.build_signals(market_probability=0.6, market_kind="sharp", market_quality=90)
    e = F.evaluate("1X2", "home", "x", only_market, price=1.8)
    assert not F.passes(e, "balanced")  # no statistical family
    trivial = F.build_signals(model_probability=0.96, form_probability=0.95, reliability=90)
    assert not F.passes(F.evaluate("OU0.5", "over", "x", trivial, reliability=90), "probability")
    unpriced = F.build_signals(model_probability=0.62, form_probability=0.61, reliability=90)
    assert not F.passes(F.evaluate("1X2", "home", "x", unpriced, reliability=90, mode="value"), "value")


def test_strongest_keeps_one_selection_per_fixture_and_does_not_pad():
    def row(group, p, price):
        signals = F.build_signals(market_probability=p, market_kind="sharp", market_quality=80,
                                  model_probability=p + 0.01, form_probability=p, reliability=80)
        return {"group": group, "evaluation": F.evaluate("1X2", "home", "x", signals, reliability=80, price=price,
                                                         bookmaker="B", market_quality=80, mode="value")}
    rows = [row(1, 0.55, 2.0), row(1, 0.56, 1.95), row(2, 0.50, 2.2), row(3, 0.40, 2.0)]
    picks = F.strongest(rows, mode="value", limit=10)
    assert {p["group"] for p in picks} == {1, 2}  # group 3 has negative EV and is dropped, not padded
    assert len({p["group"] for p in picks}) == len(picks)
    evs = [p["evaluation"].conservative_ev for p in picks]
    assert evs == sorted(evs, reverse=True) and all(ev >= 0.02 for ev in evs)


def test_strength_requires_edge_not_just_agreeing_evidence():
    # Perfectly agreeing, reliable sources for a near-impossible outcome must not earn a tier.
    junk = F.build_signals(model_probability=0.04, form_probability=0.04, reliability=95)
    e = F.evaluate("OU0.5", "under", "x", junk, reliability=95, base_rate=0.07, market_quality=90)
    assert e.tier is None and e.score < 30
    # The same evidence quality with a real lift over the base rate is strong.
    strong = F.build_signals(market_probability=0.68, market_kind="sharp", market_quality=90,
                             model_probability=0.69, form_probability=0.68, reliability=90)
    s = F.evaluate("OU2.5", "over", "x", strong, reliability=90, base_rate=0.50, market_quality=90,
                   interval_half_width=0.06)
    assert s.tier is not None and s.score >= 65
