"""Automatic probability calibration of the scoring model, learned from stored results.

If the model says 60 %, the selection should win about 60 % of the time. On real data the
raw goals model is too extreme on over/under lines (a fitted slope near 0.5) and slightly
too timid on clear 1X2 favourites, so its probabilities are corrected before they reach the
fusion engine:

* binary markets (over/under lines, both teams to score): Platt scaling,
  ``p' = sigmoid(a + b * logit(p))``;
* 1X2: temperature plus outcome biases, ``p'_k ∝ exp(t * log p_k + c_k)``; double chance
  and draw-no-bet are rebuilt from the corrected 1X2 so every market stays coherent.

Parameters are fitted by maximum likelihood on walk-forward predictions (each made only
from matches played before it). With too little data a market keeps the identity mapping,
and slopes are bounded so a small sample can never flip or explode a prediction.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
from scipy.optimize import minimize

BINARY_MARKETS = {"OU0.5": "over", "OU1.5": "over", "OU2.5": "over", "OU3.5": "over", "BTTS": "yes"}
OUTCOMES = ("home", "draw", "away")
MIN_SAMPLES = 300
SLOPE_BOUNDS = (0.25, 1.6)
_EPS = 1e-6


def _logit(p: float) -> float:
    p = min(max(p, _EPS), 1 - _EPS)
    return math.log(p / (1 - p))


@dataclass
class BinaryCalibration:
    a: float = 0.0
    b: float = 1.0
    n: int = 0

    def apply(self, p: float) -> float:
        return 1 / (1 + math.exp(-(self.a + self.b * _logit(p))))


@dataclass
class OutcomeCalibration:
    t: float = 1.0
    bias: tuple[float, float, float] = (0.0, 0.0, 0.0)
    n: int = 0

    def apply(self, probs: tuple[float, float, float]) -> tuple[float, float, float]:
        logits = [self.t * math.log(max(p, _EPS)) + c for p, c in zip(probs, self.bias)]
        top = max(logits)
        raw = [math.exp(x - top) for x in logits]
        total = sum(raw)
        h, d, a = (x / total for x in raw)
        return h, d, a


def fit_binary(probs: list[float], outcomes: list[bool], min_samples: int | None = None) -> BinaryCalibration:
    if len(probs) < (MIN_SAMPLES if min_samples is None else min_samples):
        return BinaryCalibration(n=len(probs))
    x = np.array([_logit(p) for p in probs])
    y = np.array(outcomes, dtype=float)

    def nll(theta):
        z = theta[0] + theta[1] * x
        return float(np.sum(np.logaddexp(0, z) - y * z))

    lo, hi = SLOPE_BOUNDS
    res = minimize(nll, x0=[0.0, 1.0], method="L-BFGS-B", bounds=[(-1.5, 1.5), (lo, hi)])
    return BinaryCalibration(float(res.x[0]), float(res.x[1]), len(probs))


def fit_outcomes(probs: list[tuple[float, float, float]], outcomes: list[str],
                 min_samples: int | None = None) -> OutcomeCalibration:
    if len(probs) < (MIN_SAMPLES if min_samples is None else min_samples):
        return OutcomeCalibration(n=len(probs))
    logp = np.log(np.clip(np.array(probs, dtype=float), _EPS, 1))
    y = np.array([OUTCOMES.index(o) for o in outcomes])
    rows = np.arange(len(y))

    def nll(theta):
        t, cd, ca = theta
        z = t * logp + np.array([0.0, cd, ca])
        z = z - z.max(axis=1, keepdims=True)
        return float(-np.sum(z[rows, y] - np.log(np.exp(z).sum(axis=1))))

    lo, hi = SLOPE_BOUNDS
    res = minimize(nll, x0=[1.0, 0.0, 0.0], method="L-BFGS-B", bounds=[(lo, hi), (-0.5, 0.5), (-0.5, 0.5)])
    t, cd, ca = (float(v) for v in res.x)
    return OutcomeCalibration(t, (0.0, cd, ca), len(probs))


@dataclass
class Calibrator:
    outcome: OutcomeCalibration = field(default_factory=OutcomeCalibration)
    binary: dict[str, BinaryCalibration] = field(default_factory=dict)
    fitted_until: datetime | None = None  # last kick-off used; earlier fixtures stay uncorrected
    disabled: set[str] = field(default_factory=set)  # markets where the correction did not help out of sample

    def enabled(self, market: str) -> bool:
        if market in self.disabled:
            return False
        if market == "1X2":
            return self.outcome.n >= MIN_SAMPLES
        cal = self.binary.get(market)
        return cal is not None and cal.n >= MIN_SAMPLES

    @property
    def active(self) -> bool:
        return any(self.enabled(m) for m in ("1X2", *BINARY_MARKETS))

    def applies_to(self, kickoff: datetime) -> bool:
        """Only fixtures after the calibration data, so backtests never see the future."""
        return self.active and (self.fitted_until is None or kickoff > self.fitted_until)

    def apply(self, markets: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
        out = {market: dict(sels) for market, sels in markets.items()}
        if "1X2" in out and self.enabled("1X2"):
            h, d, a = self.outcome.apply(tuple(out["1X2"][k] for k in OUTCOMES))  # type: ignore[arg-type]
            out["1X2"] = {"home": h, "draw": d, "away": a}
            if "DC" in out:
                out["DC"] = {"1X": h + d, "X2": d + a, "12": h + a}
            if "DNB" in out and h + a > 0:
                out["DNB"] = {"home": h / (h + a), "away": a / (h + a)}
        for market, positive in BINARY_MARKETS.items():
            if market in out and self.enabled(market):
                negative = next((k for k in out[market] if k != positive), None)
                p = self.binary[market].apply(out[market][positive])
                out[market][positive] = p
                if negative:
                    out[market][negative] = 1 - p
        return out


def fit_calibrator(samples: list[dict], min_samples: int | None = None) -> Calibrator:
    """``samples``: ``{"markets": raw model markets, "hg": int, "ag": int, "kickoff": datetime}``."""
    if not samples:
        return Calibrator()
    probs = [tuple(s["markets"]["1X2"][k] for k in OUTCOMES) for s in samples]
    results = ["home" if s["hg"] > s["ag"] else "draw" if s["hg"] == s["ag"] else "away" for s in samples]
    binary = {}
    for market, positive in BINARY_MARKETS.items():
        pairs = [(s["markets"][market][positive], settle_binary(market, s["hg"], s["ag"]))
                 for s in samples if market in s["markets"]]
        binary[market] = fit_binary([p for p, _ in pairs], [y for _, y in pairs], min_samples)
    return Calibrator(fit_outcomes(probs, results, min_samples), binary,  # type: ignore[arg-type]
                      max(s["kickoff"] for s in samples))


def proven_calibrator(samples: list[dict], report: dict) -> Calibrator:
    """Calibrator fitted on every sample, switched on only where it helped out of sample."""
    calibrator = fit_calibrator(samples)
    gains = report.get("gains", {})
    calibrator.disabled = {m for m in ("1X2", *BINARY_MARKETS) if gains.get(m, 0.0) <= 0}
    return calibrator


def settle_binary(market: str, hg: int, ag: int) -> bool:
    if market == "BTTS":
        return hg > 0 and ag > 0
    return hg + ag > float(market[2:])


def log_loss_1x2(probs: tuple[float, float, float] | list[float], hg: int, ag: int) -> float:
    k = 0 if hg > ag else 1 if hg == ag else 2
    return -math.log(max(probs[k], 1e-9))


def log_loss_binary(p: float, won: bool) -> float:
    return -math.log(max(p if won else 1 - p, 1e-9))


# ---------------------------------------------------------------------------
# Walk-forward predictions on stored results, and an honest accuracy report
# ---------------------------------------------------------------------------

def walk_forward_samples(rows_by_league: dict, lookback_days: int = 400, step_days: int = 7,
                         min_history: int = 150) -> list[dict]:
    """Walk-forward predictions using only scores and features available at each cutoff."""
    from datetime import timedelta
    from football_hunter.analytics import models as M

    def utc(value):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    samples: list[dict] = []
    for league, rows in rows_by_league.items():
        rows = sorted((r for r in rows if r.kickoff is not None), key=lambda r: utc(r.kickoff))
        if len(rows) <= min_history:
            continue

        last_kickoff = utc(rows[-1].kickoff)
        history_kickoff = utc(rows[min_history].kickoff)
        cutoff = max(last_kickoff - timedelta(days=lookback_days), history_kickoff)
        step = timedelta(days=step_days)
        i = 0

        while cutoff <= last_kickoff:
            while i < len(rows) and utc(rows[i].kickoff) < cutoff:
                i += 1

            window = [r for r in rows[i:] if utc(r.kickoff) < cutoff + step]
            training = []
            for r in rows[:i]:
                if r.score_available_at is not None and utc(r.score_available_at) > cutoff:
                    continue
                if r.shots_available_at is not None and utc(r.shots_available_at) > cutoff:
                    r = r._replace(hst=None, ast=None)
                training.append(r)

            ratings: M.TeamRatings | None = None
            if window:
                try:
                    ratings = M.fit_ratings(training, now=cutoff)
                except M.InsufficientData:
                    ratings = None

            if ratings is not None:
                for r in window:
                    try:
                        markets = M.predict_match(ratings, r.home, r.away)["markets"]
                    except M.InsufficientData:
                        continue
                    samples.append({
                        "league": league, "kickoff": r.kickoff,
                        "home": r.home, "away": r.away,
                        "hg": r.hg, "ag": r.ag, "markets": markets,
                    })
            cutoff += step

    return sorted(samples, key=lambda sample: sample["kickoff"])


def accuracy_report(samples: list[dict], closing: dict | None = None, train_share: float = 0.6) -> dict:
    """Out-of-sample check: calibrate on the older part, score raw vs corrected vs market on the rest.

    ``closing`` optionally maps a sample index to ``{"1X2": (h, d, a), "OU2.5": p_over}`` fair
    closing-market probabilities for the same matches.
    """
    closing = closing or {}
    cut = int(len(samples) * train_share)
    calibrator = fit_calibrator(samples[:cut])
    test = list(enumerate(samples))[cut:]
    out: dict = {"train": cut, "test": len(test), "calibrator": calibrator}
    if not test:
        return out
    for market in ("1X2", "OU2.5"):
        raw, cal, mkt, both_raw, both_cal = [], [], [], [], []
        for idx, s in test:
            corrected = calibrator.apply(s["markets"])
            if market == "1X2":
                r = log_loss_1x2([s["markets"]["1X2"][k] for k in OUTCOMES], s["hg"], s["ag"])
                c = log_loss_1x2([corrected["1X2"][k] for k in OUTCOMES], s["hg"], s["ag"])
            else:
                won = s["hg"] + s["ag"] > 2.5
                r = log_loss_binary(s["markets"]["OU2.5"]["over"], won)
                c = log_loss_binary(corrected["OU2.5"]["over"], won)
            raw.append(r)
            cal.append(c)
            market_probs = closing.get(idx, {}).get(market)
            if market_probs is not None:
                if market == "1X2":
                    mkt.append(log_loss_1x2(market_probs, s["hg"], s["ag"]))
                else:
                    mkt.append(log_loss_binary(market_probs, s["hg"] + s["ag"] > 2.5))
                both_raw.append(r)
                both_cal.append(c)
        out[market] = {"n": len(raw), "raw": float(np.mean(raw)), "calibrated": float(np.mean(cal)),
                       "market_n": len(mkt), "market": float(np.mean(mkt)) if mkt else None,
                       "model_on_market_subset": float(np.mean(both_cal)) if both_cal else None}
    gains = {}
    for market, positive in {"1X2": None, **BINARY_MARKETS}.items():
        pairs = [(s, calibrator.apply(s["markets"])) for _, s in test if market in s["markets"]]
        if not pairs:
            continue
        if positive is None:
            raw_loss = np.mean([log_loss_1x2([s["markets"]["1X2"][k] for k in OUTCOMES], s["hg"], s["ag"]) for s, _ in pairs])
            new_loss = np.mean([log_loss_1x2([c["1X2"][k] for k in OUTCOMES], s["hg"], s["ag"]) for s, c in pairs])
        else:
            raw_loss = np.mean([log_loss_binary(s["markets"][market][positive], settle_binary(market, s["hg"], s["ag"]))
                                for s, _ in pairs])
            new_loss = np.mean([log_loss_binary(c[market][positive], settle_binary(market, s["hg"], s["ag"]))
                                for s, c in pairs])
        gains[market] = float(raw_loss - new_loss)
    out["gains"] = gains  # positive = the correction reduced the out-of-sample error
    bins = []
    probs = [(calibrator.apply(s["markets"])["1X2"]["home"], s["markets"]["1X2"]["home"], s["hg"] > s["ag"])
             for _, s in test]
    probs.sort(key=lambda x: x[0])
    for k in range(5):
        chunk = probs[k * len(probs) // 5:(k + 1) * len(probs) // 5]
        if chunk:
            bins.append((float(np.mean([c for c, _, _ in chunk])), float(np.mean([r for _, r, _ in chunk])),
                         float(np.mean([w for _, _, w in chunk])), len(chunk)))
    out["home_bins"] = bins  # (calibrated, raw, actual win rate, n) per probability quintile
    return out
