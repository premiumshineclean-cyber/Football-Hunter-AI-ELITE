"""Signal fusion: combine independent evidence and keep only the strongest selections.

Signals come from different *families* so that agreement means something:

* ``market``  – sharp no-vig line (or the weighted bookmaker consensus);
* ``model``   – Poisson/Dixon-Coles score model fitted on stored results;
* ``form``    – shrunk team rates from recent results (opportunity scorer);
* ``elo``     – an external rating model (ClubElo) when available.

Probabilities are pooled in log-odds space with weights scaled by each family's
reliability. Disagreement between families widens the uncertainty, so a selection
only reaches the elite tier when several independent sources point the same way,
the data is fresh and — for value picks — a real price still beats the conservative
probability. Missing evidence is never filled in.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import pstdev

# Weights measured on 7,372 real matches (walk-forward, 17 leagues, 2025-26 onwards; see
# scripts/evaluate_models.py): the betting market is the most accurate source, results-only models
# add no information beyond it, and bets placed where the models disagreed with the market lost
# about 14%. The market therefore dominates whenever it exists; the models mainly matter when it
# does not (internal Elo was the best single model, and Elo + score model pooled was better still).
BASE_WEIGHTS = {"market_sharp": 0.85, "market": 0.75, "model": 0.05, "form": 0.03, "elo": 0.07}
FAMILY_LABELS = {"market": "السوق", "model": "نموذج الأهداف", "form": "الشكل والإحصاءات", "elo": "تصنيف Elo"}
TIERS = ((80, "💎 نخبة"), (65, "🥇 قوي"), (50, "🥈 مراقبة"))
# Above this probability a selection is priced too short to matter (fair odds < ~1.11).
TRIVIAL_PROBABILITY = 0.90
# Mean absolute calibration error of the de-vigged market line, measured across every
# probability band on 29,448 real priced selections (scripts/evaluate_models.py).
MARKET_LINE_ERROR = 0.01
MODES = ("balanced", "value", "probability")


@dataclass(frozen=True)
class Signal:
    family: str
    probability: float
    weight: float
    detail: str = ""


@dataclass
class Evaluation:
    market: str
    selection: str
    label: str
    probability: float
    conservative: float
    uncertainty: float
    spread: float
    families: list[str]
    signals: list[Signal]
    score: int
    tier: str | None
    price: float | None = None
    bookmaker: str | None = None
    ev: float | None = None
    conservative_ev: float | None = None
    market_probability: float | None = None
    movement: str | None = None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def fair_odds(self) -> float:
        return 1 / self.probability if self.probability > 0 else float("inf")


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _expit(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def pool(signals: list[Signal]) -> float | None:
    usable = [s for s in signals if s.weight > 0 and 0 < s.probability < 1]
    total = sum(s.weight for s in usable)
    if not total:
        return None
    return _expit(sum(_logit(s.probability) * s.weight for s in usable) / total)


def tier_for(score: int) -> str | None:
    for threshold, label in TIERS:
        if score >= threshold:
            return label
    return None


def build_signals(*, market_probability: float | None = None, market_kind: str | None = None,
                  market_quality: int = 0, model_probability: float | None = None,
                  form_probability: float | None = None, elo_probability: float | None = None,
                  reliability: float = 0.0) -> list[Signal]:
    """Turn the available evidence into weighted signals; absent evidence adds nothing."""
    out: list[Signal] = []
    rel = max(0.0, min(1.0, reliability / 100))
    if market_probability is not None and 0 < market_probability < 1:
        base = BASE_WEIGHTS["market_sharp"] if market_kind == "sharp" else BASE_WEIGHTS["market"]
        out.append(Signal("market", market_probability, base * (0.5 + 0.5 * market_quality / 100),
                          "خط Pinnacle/البورصة" if market_kind == "sharp" else "إجماع شركات المراهنات"))
    if model_probability is not None and 0 < model_probability < 1:
        out.append(Signal("model", model_probability, BASE_WEIGHTS["model"] * max(0.4, rel), "بواسون/ديكسون-كولز"))
    if form_probability is not None and 0 < form_probability < 1:
        out.append(Signal("form", form_probability, BASE_WEIGHTS["form"] * max(0.3, rel), "معدلات الفريقين المنكمشة"))
    if elo_probability is not None and 0 < elo_probability < 1:
        out.append(Signal("elo", elo_probability, BASE_WEIGHTS["elo"], "تصنيف Elo"))
    return out


def evaluate(market: str, selection: str, label: str, signals: list[Signal], *, reliability: float = 0.0,
             interval_half_width: float = 0.0, data_age_hours: float = 0.0, price: float | None = None,
             bookmaker: str | None = None, market_quality: int = 0, movement: dict | None = None,
             mode: str = "balanced", base_rate: float | None = None) -> Evaluation | None:
    """Fuse signals for one selection and score its strength (0-100)."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode}")
    fused = pool(signals)
    if fused is None:
        return None
    probabilities = [s.probability for s in signals]
    families = sorted({s.family for s in signals})
    spread = max(probabilities) - min(probabilities) if len(probabilities) > 1 else 0.0
    stdev = pstdev(probabilities) if len(probabilities) > 1 else 0.06
    age_penalty = min(0.04, max(0.0, data_age_hours - 6) * 0.001)
    # The small-sample width of historical rates matters only for the share of the estimate
    # that does not come from the (well-calibrated) betting market.
    total_weight = sum(s.weight for s in signals) or 1.0
    market_share = sum(s.weight for s in signals if s.family == "market") / total_weight
    uncertainty = min(0.20, 0.015 + 0.6 * stdev + 0.35 * interval_half_width * (1 - market_share) + age_penalty
                      + (0.02 if len(families) == 1 else 0.0))
    conservative = max(0.0, fused - uncertainty)
    market_signal = next((s for s in signals if s.family == "market"), None)
    # What makes a price worth taking is how it compares with the market's own fair line, not
    # with our estimate of it. Replayed on real results with only what is known when the bet is
    # placed (scripts/evaluate_models.py, section 5), selecting on the fused probability's
    # deviation from the market lost 17.4% per unit staked, 95% interval [-29.9%, -4.8%], and
    # claimed 24.1% while hitting 21.2%. Judging the same prices against the de-vigged market
    # line instead was break-even at -0.9% [-23.5%, +21.7%] and almost exactly calibrated:
    # 28.7% claimed against 28.5% actual. The deviation is noise, so it is kept out of the
    # value decision; it still shapes the probability shown to the reader, which is calibrated.
    value_probability = market_signal.probability if market_signal else fused
    # The haircut must match the error of whatever the value is measured against. On real
    # results the market line is calibrated to within 0.69 percentage points across every
    # probability band, so applying the fused estimate's uncertainty to it is not caution but
    # a veto: at a typical 0.05 only 15 of 29,448 priced selections survived, against 676 at
    # 0.01. A thin market or a stale price still earns a wider margin.
    value_uncertainty = (min(0.05, MARKET_LINE_ERROR + age_penalty + (0.02 if market_quality < 50 else 0.0))
                         if market_signal else uncertainty)
    conservative_value = max(0.0, value_probability - value_uncertainty)
    ev = value_probability * price - 1 if price else None
    conservative_ev = conservative_value * price - 1 if price else None

    agreement = max(0.0, 1 - spread / 0.15)
    coverage = min(1.0, (len(families) - 1) / 2) if families else 0.0
    rel = max(0.0, min(1.0, reliability / 100))
    ev_part = 0.0 if conservative_ev is None else max(0.0, min(1.0, conservative_ev / 0.08))
    # Probability strength = lift over the competition base rate plus absolute level.
    lift = max(0.0, min(1.0, (conservative - base_rate) / 0.15)) if base_rate is not None else 0.5
    level = max(0.0, min(1.0, (conservative - 0.45) / 0.35))
    probability_part = (0.6 * lift + 0.4 * level) * (0.3 if fused > TRIVIAL_PROBABILITY else 1.0)
    if mode == "value":
        edge_part = ev_part
    elif mode == "probability" or price is None:
        edge_part = probability_part
    else:
        edge_part = 0.6 * ev_part + 0.4 * probability_part
    direction = (movement or {}).get("direction")
    movement_part = 1.0 if direction == "steam" else 0.0 if direction == "drift" else 0.5
    # Evidence quality alone never makes a pick strong: strength = quality x edge.
    quality = 0.35 * agreement + 0.30 * rel + 0.20 * coverage + 0.15 * market_quality / 100
    score = 100 * quality * (0.25 + 0.75 * edge_part) + 6 * (movement_part - 0.5)
    if price is None and mode == "value":
        score = 0.0
    score_int = round(max(0.0, min(100.0, score)))

    reasons, warnings = [], []
    if len(families) >= 3 and spread <= 0.06:
        reasons.append(f"{len(families)} مصادر مستقلة متفقة (فارق {spread:.0%})")
    elif len(families) >= 2 and spread <= 0.10:
        reasons.append(f"اتفاق مقبول بين {len(families)} مصادر (فارق {spread:.0%})")
    if spread > 0.12:
        warnings.append(f"تعارض بين المصادر (فارق {spread:.0%})")
    if conservative_ev is not None and conservative_ev > 0:
        reference = "الخط العادل للسوق" if market_signal else "تقديرنا"
        reasons.append(f"السعر {price:.2f} أعلى من {reference} {1 / max(value_probability, 1e-9):.2f}"
                       " حتى بعد خصم عدم اليقين")
    if market_signal and fused - market_signal.probability >= 0.03:
        # Not a reason to bet: on real results this gap was anti-predictive, so it is a caution.
        warnings.append(f"تقديرنا أعلى من السوق بـ {fused - market_signal.probability:.1%}؛"
                        " هذا الفارق تاريخياً لم يكن في صالحنا")
    if direction == "steam":
        reasons.append("حركة سعر داعمة (المال الذكي يدخل على هذا الخيار)")
    elif direction == "drift":
        warnings.append("السعر يبتعد عن هذا الخيار (السوق ضده)")
    if rel < 0.5:
        warnings.append("موثوقية البيانات التاريخية محدودة")
    if data_age_hours > 12:
        warnings.append(f"عمر البيانات {data_age_hours:.0f} ساعة")
    if market_signal is None:
        warnings.append("لا يوجد سعر سوق للمقارنة")
    if base_rate is not None and conservative - base_rate >= 0.05:
        reasons.append(f"أعلى من متوسط المنافسة ({base_rate:.0%}) حتى بالحد التحفظي")

    return Evaluation(market=market, selection=selection, label=label, probability=fused,
                      conservative=conservative, uncertainty=uncertainty, spread=spread, families=families,
                      signals=list(signals), score=score_int, tier=tier_for(score_int), price=price,
                      bookmaker=bookmaker, ev=ev, conservative_ev=conservative_ev,
                      market_probability=market_signal.probability if market_signal else None,
                      movement=direction, reasons=reasons, warnings=warnings)


def passes(e: Evaluation, mode: str = "balanced", *, min_families: int = 2, max_spread: float = 0.12,
           min_reliability_score: int = 50, min_conservative_ev: float = 0.02,
           min_conservative_probability: float = 0.60) -> bool:
    """Strict filter: at least two independent families, one of them statistical, and agreement."""
    statistical = {"model", "form", "elo"} & set(e.families)
    if len(e.families) < min_families or not statistical:
        return False
    if e.spread > max_spread:
        return False
    if e.probability > TRIVIAL_PROBABILITY:
        return False  # near-certain selections carry no practical information or price
    if mode == "value":
        return e.price is not None and e.conservative_ev is not None and e.conservative_ev >= min_conservative_ev
    if mode == "probability":
        return e.conservative >= min_conservative_probability
    if e.price is not None and (e.conservative_ev is None or e.conservative_ev < 0):
        return False
    return e.score >= min_reliability_score


def strongest(rows: list[dict], mode: str = "balanced", limit: int = 10, **filters) -> list[dict]:
    """One best selection per fixture group, filtered strictly and ranked by strength.

    ``rows`` items: ``{"group": hashable, "evaluation": Evaluation, ...}``. Never pads.
    """
    best: dict = {}
    for row in rows:
        e: Evaluation = row["evaluation"]
        if not passes(e, mode, **filters):
            continue
        key = row["group"]
        rank = _rank(e, mode)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, row)
    ranked = sorted(best.values(), key=lambda item: item[0], reverse=True)
    return [row for _, row in ranked[: max(0, limit)]]


def _rank(e: Evaluation, mode: str) -> tuple:
    if mode == "value":
        return (e.conservative_ev or -1.0, e.score, e.conservative)
    if mode == "probability":
        return (e.conservative, e.score, -e.spread)
    return (e.score, e.conservative_ev or 0.0, e.conservative)
