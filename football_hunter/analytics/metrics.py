"""Model evaluation metrics and walk-forward validation."""
import math


def brier(probs: list[float], outcomes: list[bool]) -> float:
    return sum((p - float(o)) ** 2 for p, o in zip(probs, outcomes)) / len(probs)


def log_loss(probs: list[float], outcomes: list[bool], eps: float = 1e-12) -> float:
    s = 0.0
    for p, o in zip(probs, outcomes):
        p = min(max(p, eps), 1 - eps)
        s += -math.log(p if o else 1 - p)
    return s / len(probs)


def accuracy(probs: list[float], outcomes: list[bool]) -> float:
    return sum((p >= 0.5) == o for p, o in zip(probs, outcomes)) / len(probs)


def calibration(probs: list[float], outcomes: list[bool], bins: int = 10):
    out = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, p in enumerate(probs) if lo <= p < hi or (b == bins - 1 and p == 1.0)]
        if idx:
            out.append({"bin": f"{lo:.1f}-{hi:.1f}", "n": len(idx),
                        "mean_pred": sum(probs[i] for i in idx) / len(idx),
                        "observed": sum(outcomes[i] for i in idx) / len(idx)})
    return out


def roi(stakes: list[float], returns: list[float]) -> float:
    total = sum(stakes)
    return (sum(returns) - total) / total if total else 0.0


def closing_line_value(taken_odds: float, closing_odds: float) -> float:
    return taken_odds / closing_odds - 1


def walk_forward(results, fit, predict, min_train: int = 50):
    """Walk-forward validation over chronologically sorted results.

    results: list of (date, home, away, hg, ag). For each match the model is fit
    ONLY on earlier matches, which prevents data leakage.
    Returns list of (probs_1x2 dict, actual) for evaluable matches.
    """
    results = sorted(results, key=lambda r: r[0])
    out = []
    for k in range(min_train, len(results)):
        train = [(h, a, x, y) for _, h, a, x, y in results[:k]]
        _, h, a, x, y = results[k]
        try:
            pred = predict(fit(train), h, a)
        except Exception:
            continue
        actual = "home" if x > y else "draw" if x == y else "away"
        out.append((pred, actual))
    return out
