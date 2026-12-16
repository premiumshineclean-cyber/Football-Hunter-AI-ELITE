"""The fusion engine's value decision, measured against real results.

scripts/evaluate_models.py (section 5) replays pick selection on stored matches using only
what is known when the bet is placed. Selecting on the fused probability's deviation from the
market lost 17.4% per unit staked, 95% interval [-29.9%, -4.8%], claiming 24.1% while hitting
21.2%. Judging the same prices against the de-vigged market line was break-even at -0.9% and
almost exactly calibrated, 28.7% claimed against 28.5% actual. These tests pin that in place.
"""
from football_hunter.analytics import fusion as F


# ---------------------------------------------------------------- value is measured against the market
def _signals(market_p=None, model_p=None, elo_p=None, quality=80):
    return F.build_signals(market_probability=market_p, market_kind="sharp", market_quality=quality,
                           model_probability=model_p, form_probability=None, elo_probability=elo_p,
                           reliability=70)


def test_value_is_measured_against_the_market_line_not_our_own_estimate():
    """Our deviation from the market was loss-making on real results, so it must not create EV."""
    price = 2.50
    market_p = 0.40                      # the market's fair line: this price is exactly fair
    optimistic = _signals(market_p=market_p, model_p=0.70, elo_p=0.70)  # we think far better
    e = F.evaluate("1X2", "home", "فوز", optimistic, reliability=70, price=price, market_quality=80)
    assert e is not None
    assert e.probability > market_p      # the fused estimate still reflects our models
    # ...but the value is judged on the market's line, so an exactly-fair price is not value.
    assert e.conservative_ev is not None and e.conservative_ev < 0


def test_a_genuinely_better_price_than_the_market_still_shows_value():
    market_p = 0.40
    fair_price = 1 / market_p            # 2.50
    signals = _signals(market_p=market_p, model_p=0.40, elo_p=0.40)
    cheap = F.evaluate("1X2", "home", "فوز", signals, reliability=70, price=fair_price * 0.9,
                       market_quality=80)
    rich = F.evaluate("1X2", "home", "فوز", signals, reliability=70, price=fair_price * 1.25,
                      market_quality=80)
    assert cheap.conservative_ev < 0 < rich.ev   # only a price above the fair line is value
    assert rich.conservative_ev > cheap.conservative_ev


def test_disagreeing_with_the_market_is_a_warning_not_a_reason():
    signals = _signals(market_p=0.35, model_p=0.75, elo_p=0.75)
    e = F.evaluate("1X2", "home", "فوز", signals, reliability=70, price=2.90, market_quality=80)
    text = " ".join(e.reasons + e.warnings)
    assert "أعلى من السوق" in text
    assert not any("أعلى من السوق" in r for r in e.reasons)   # never sold as a reason to bet
    assert any("لم يكن في صالحنا" in w for w in e.warnings)


def test_without_a_market_the_estimate_is_still_used_for_value():
    """With no price context at all, our own estimate is the only reference available."""
    signals = _signals(model_p=0.60, elo_p=0.60)
    e = F.evaluate("1X2", "home", "فوز", signals, reliability=70, price=2.20, market_quality=0)
    assert e is not None and e.conservative_ev is not None
    assert e.ev > 0   # 0.60 * 2.20 - 1


def test_the_haircut_on_a_market_price_matches_the_market_line_s_own_error():
    """The fused estimate's uncertainty applied to the market line is a veto, not caution.

    On 29,448 real priced selections the de-vigged market line was calibrated to within 0.69
    percentage points in every probability band. At a typical fused uncertainty of 0.05 only
    15 selections cleared conservative_ev >= 0; at 0.01 it was 676.
    """
    market_p, price = 0.40, 2.70          # a price about 8% above the fair line of 2.50
    signals = _signals(market_p=market_p, model_p=0.40, elo_p=0.40, quality=85)
    e = F.evaluate("1X2", "home", "فوز", signals, reliability=70, price=price, market_quality=85)
    assert e.conservative_ev is not None and e.conservative_ev > 0, "a clearly good price must survive"
    # The haircut is of the order of the measured error, not of the fused uncertainty.
    implied = market_p - (e.conservative_ev + 1) / price
    assert implied <= F.MARKET_LINE_ERROR + 1e-9
    assert F.MARKET_LINE_ERROR <= 0.02


def test_a_thin_or_stale_market_earns_a_wider_margin():
    market_p, price = 0.40, 2.62
    strong = F.evaluate("1X2", "home", "فوز", _signals(market_p=market_p, model_p=0.40, quality=90),
                        reliability=70, price=price, market_quality=90)
    thin = F.evaluate("1X2", "home", "فوز", _signals(market_p=market_p, model_p=0.40, quality=20),
                      reliability=70, price=price, market_quality=20)
    stale = F.evaluate("1X2", "home", "فوز", _signals(market_p=market_p, model_p=0.40, quality=90),
                       reliability=70, price=price, market_quality=90, data_age_hours=48)
    assert thin.conservative_ev < strong.conservative_ev    # few books -> more caution
    assert stale.conservative_ev < strong.conservative_ev   # old price -> more caution
