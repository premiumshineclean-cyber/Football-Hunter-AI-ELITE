"""Odds intelligence: margin removal, fair odds, EV, movement detection."""
import importlib
_devig = importlib.import_module("football_hunter.core.devig")


def implied(odds: float) -> float:
    if odds <= 1.0:
        raise ValueError("decimal odds must be > 1")
    return 1 / odds


def remove_margin(odds: list[float], method: str = "proportional") -> list[float]:
    """Return fair probabilities summing to 1 (delegates to football_hunter.core.devig)."""
    for o in odds:
        implied(o)  # same validation as before: decimal odds must be > 1
    try:
        return _devig.devig(list(odds), method)
    except ValueError:
        raise ValueError(method) from None


def margin(odds: list[float]) -> float:
    return sum(implied(o) for o in odds) - 1


def fair_probabilities_by_bookmaker(quotes: dict[str, dict[str, dict[str, float]]]) -> dict[tuple[str, str], float]:
    """Average no-vig probabilities across bookmakers with complete outcome sets.

    Shape: bookmaker -> market -> selection -> decimal odds. Incomplete markets
    are ignored rather than normalised as if missing outcomes did not exist.
    """
    collected: dict[tuple[str, str], list[float]] = {}
    for markets in quotes.values():
        for market, selections in markets.items():
            if market == "1X2":
                required = ("home", "draw", "away")
            elif market == "BTTS":
                required = ("yes", "no")
            elif market.startswith("OU"):
                required = ("over", "under")
            else:
                continue
            if any(sel not in selections for sel in required):
                continue
            try:
                prices = [float(selections[sel]) for sel in required]
                if any(price <= 1.0 for price in prices):
                    continue
                fair = remove_margin(prices)
            except (TypeError, ValueError):
                continue
            for selection, probability in zip(required, fair):
                collected.setdefault((market, selection), []).append(probability)
    return {key: sum(values) / len(values) for key, values in collected.items() if values}


def fair_odds(prob: float) -> float:
    return 1 / prob if prob > 0 else float("inf")


def expected_value(prob: float, odds: float) -> float:
    """EV per unit staked."""
    return prob * odds - 1


def is_value(prob: float, odds: float, min_edge: float = 0.03, uncertainty: float = 0.0) -> bool:
    """Value only if EV stays above min_edge after penalising model uncertainty."""
    return expected_value(max(prob - uncertainty, 0.0), odds) >= min_edge


def movement(opening: float, current: float) -> dict:
    change = (current - opening) / opening
    return {"change_pct": change * 100, "direction": "shortening" if change < 0 else "drifting" if change > 0 else "flat"}


def unusual_movement(opening: float, current: float, threshold: float = 0.10) -> bool:
    return abs((current - opening) / opening) >= threshold


def kelly_fraction(prob: float, odds: float, cap: float = 0.25) -> float:
    b = odds - 1
    f = (prob * b - (1 - prob)) / b if b > 0 else 0.0
    return max(0.0, min(f, 1.0)) * cap  # fractional Kelly
