"""One-press full analysis: every engine on the same upcoming fixtures, merged into ranked advice.

Each section is independent. A section without data stays empty; nothing is filled with a guess.

  strongest      fused model + form + market + Elo selections (the existing strict engine, priced)
  draws          teams whose draw rate beats their own league's base rate (exact binomial test)
  repeat_scores  teams that keep producing the same scoreline, tested against the league's share
  correct_score  top exact scores from the score matrix, with fair odds
  cards          expected total cards and over/under probabilities
  shots          players' shots on target per team match (Poisson P(>=1), P(>=2))
  longshots      exact scores with fair odds >= 20 that the model still rates most likely, plus any
                 stored price >= 20 where the model shows value

``advise`` ranks the results in three tiers, in this order: selections that passed the strict
multi-source engine; priced selections with positive expected value; model-backed selections
without a stored price (compare with your bookmaker: bet only above the fair odds). Every item says
why. Football is random: probabilities are estimates, never guarantees.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from football_hunter.patterns import TeamMatch, _significant

HISTORY_DAYS = 3 * 365  # three seasons of stored results
MIN_TEAM_MATCHES = 12  # below this a team rate is noise
ALPHA = 0.05  # one-sided exact binomial test per team
MIN_LIFT = 1.2  # and at least 20 % above the league's own rate
MIN_REPEAT_HITS = 4  # a "repeated" score must have happened at least this often
LONGSHOT_ODDS = 20.0
MAX_FIXTURES = 500  # bounds one press; a league is fitted once, so ~500 fixtures take seconds
ORIGIN = "app"

CATEGORIES = {
    "strongest": "🏆 أقوى الاختيارات",
    "draws": "🤝 صائد التعادلات",
    "repeat_scores": "🔁 النتائج المتكررة",
    "correct_score": "🔢 النتيجة الدقيقة",
    "cards": "🟨 البطاقات",
    "shots": "🎯 التسديد على المرمى",
    "longshots": "💎 أودز فوق 20",
}
# TrackedPick.mode is 16 characters at most.
RECORD_MODES = {
    "strongest": "app-strongest",
    "draws": "app-draws",
    "repeat_scores": "app-repeat",
    "longshots": "app-longshot",
    "correct_score": "app-cs",
}


# --------------------------------------------------------------------------- team tendencies
@dataclass(frozen=True)
class ScoreProfile:
    team: str
    league: str
    matches: int
    draws: int
    league_draw_rate: float
    draw_p: float | None
    top_score: str  # from the team's side: goals for - goals against
    top_hits: int
    league_top_share: float
    top_p: float | None

    @property
    def draw_rate(self) -> float:
        return self.draws / self.matches

    @property
    def top_share(self) -> float:
        return self.top_hits / self.matches

    @property
    def draw_lift(self) -> float:
        return self.draw_rate / self.league_draw_rate if self.league_draw_rate else 0.0

    @property
    def top_lift(self) -> float:
        return self.top_share / self.league_top_share if self.league_top_share else 0.0

    @property
    def draw_prone(self) -> bool:
        return (
            self.draw_p is not None
            and self.draw_p < ALPHA
            and self.draw_lift >= MIN_LIFT
        )

    @property
    def repeats_score(self) -> bool:
        return (
            self.top_p is not None
            and self.top_p < ALPHA
            and self.top_lift >= MIN_LIFT
            and self.top_hits >= MIN_REPEAT_HITS
        )


def _score(gf: int, ga: int) -> str:
    return f"{gf}-{ga}"


def score_profiles(
    matches: list[TeamMatch], min_matches: int = MIN_TEAM_MATCHES
) -> dict[tuple[str, str], ScoreProfile]:
    """Draw rate and most frequent scoreline per (league, team), each tested against the league."""
    by_league: dict[str, list[TeamMatch]] = {}
    for m in matches:
        by_league.setdefault(m.league, []).append(m)
    out: dict[tuple[str, str], ScoreProfile] = {}
    for league, rows in by_league.items():
        if len(rows) < min_matches * 2:
            continue
        base_draw = sum(m.goals_for == m.goals_against for m in rows) / len(rows)
        league_scores = Counter(_score(m.goals_for, m.goals_against) for m in rows)
        by_team: dict[str, list[TeamMatch]] = {}
        for m in rows:
            by_team.setdefault(m.team, []).append(m)
        for team, games in by_team.items():
            n = len(games)
            if n < min_matches:
                continue
            draws = sum(m.goals_for == m.goals_against for m in games)
            counts = Counter(_score(m.goals_for, m.goals_against) for m in games)
            # Most frequent; a tie goes to the score that is rarer in the league (more telling).
            top, hits = max(
                counts.items(), key=lambda kv: (kv[1], -league_scores[kv[0]], kv[0])
            )
            share = league_scores[top] / len(rows)
            out[(league, team)] = ScoreProfile(
                team=team,
                league=league,
                matches=n,
                draws=draws,
                league_draw_rate=base_draw,
                draw_p=_significant(draws, n, base_draw) if 0 < base_draw < 1 else None,
                top_score=top,
                top_hits=hits,
                league_top_share=share,
                top_p=_significant(hits, n, share) if 0 < share < 1 else None,
            )
    return out


# --------------------------------------------------------------------------- score matrix helpers
def score_probability(matrix: np.ndarray | None, score: str) -> float | None:
    if matrix is None:
        return None
    h, a = (int(x) for x in score.split("-"))
    if h >= matrix.shape[0] or a >= matrix.shape[1]:
        return None
    return float(matrix[h, a])


def fair_odds(p: float | None) -> float | None:
    return round(1.0 / p, 2) if p and p > 0 else None


def top_scores(matrix: np.ndarray, n: int = 3) -> list[dict]:
    flat = [
        (float(matrix[h, a]), h, a)
        for h in range(matrix.shape[0])
        for a in range(matrix.shape[1])
    ]
    flat.sort(reverse=True)
    return [
        {"score": _score(h, a), "probability": round(p, 4), "fair_odds": fair_odds(p)}
        for p, h, a in flat[:n]
    ]


def longshot_scores(
    matrix: np.ndarray, min_odds: float = LONGSHOT_ODDS, n: int = 3
) -> list[dict]:
    """The most likely exact scores whose fair odds are still at least ``min_odds``."""
    cap = 1.0 / min_odds
    flat = [
        (float(matrix[h, a]), h, a)
        for h in range(matrix.shape[0])
        for a in range(matrix.shape[1])
        if 0 < matrix[h, a] <= cap
    ]
    flat.sort(reverse=True)
    return [
        {"score": _score(h, a), "probability": round(p, 4), "fair_odds": fair_odds(p)}
        for p, h, a in flat[:n]
    ]


def poisson_at_least(rate: float, k: int) -> float:
    """P(X >= k) for X ~ Poisson(rate)."""
    if rate <= 0:
        return 0.0
    below = sum(math.exp(-rate) * rate**i / math.factorial(i) for i in range(k))
    return max(0.0, 1.0 - below)


# --------------------------------------------------------------------------- per-fixture context
@dataclass
class FixtureContext:
    fixture_id: int
    match: str
    league: str
    home: str
    away: str
    kickoff: datetime
    matrix: np.ndarray | None = None
    markets: dict | None = None
    prices: dict[tuple[str, str], tuple[float, str]] | None = (
        None  # (market, selection) -> (odds, bookmaker)
    )
    cards: dict | None = None
    shots: dict | None = None  # {"home": [...], "away": [...]}
    fixture: Any = None  # the ORM row, for recording picks

    def model(self, market: str, selection: str) -> float | None:
        if not self.markets:
            return None
        value = self.markets.get(market, {}).get(selection)
        return float(value) if value is not None else None

    def price(self, market: str, selection: str) -> tuple[float, str] | None:
        return (self.prices or {}).get((market, selection))

    def head(self) -> dict:
        return {
            "fixture_id": self.fixture_id,
            "match": self.match,
            "league": self.league,
            "kickoff_utc": self.kickoff.astimezone(timezone.utc).isoformat(),
        }


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _ev(p: float | None, price: float | None) -> float | None:
    return round(p * price - 1.0, 4) if p is not None and price else None


# --------------------------------------------------------------------------- sections
def draw_section(
    contexts: list[FixtureContext], profiles: dict[tuple[str, str], ScoreProfile]
) -> list[dict]:
    """Fixtures where one side draws significantly often and the other at least at the league rate."""
    out = []
    for c in contexts:
        hp, ap = profiles.get((c.league, c.home)), profiles.get((c.league, c.away))
        if hp is None or ap is None:
            continue
        if not (hp.draw_prone or ap.draw_prone):
            continue
        if min(hp.draw_lift, ap.draw_lift) < 1.0:
            continue
        p = c.model("1X2", "draw")
        quote = c.price("1X2", "draw")
        reasons = [
            f"{x.team}: تعادل في {x.draws} من {x.matches} مباراة ({_pct(x.draw_rate)}) مقابل "
            f"{_pct(x.league_draw_rate)} في الدوري"
            + (
                f" — اختبار ذو دلالة p={x.draw_p:.3f}"
                if x.draw_prone and x.draw_p is not None
                else ""
            )
            for x in (hp, ap)
        ]
        if p is not None:
            reasons.append(
                f"احتمال التعادل في النموذج {_pct(p)} (السعر العادل {fair_odds(p)})"
            )
        out.append(
            {
                **c.head(),
                "category": "draws",
                "market": "1X2",
                "selection": "draw",
                "label": "تعادل",
                "probability": round(p, 4) if p is not None else None,
                "fair_odds": fair_odds(p),
                "price": quote[0] if quote else None,
                "bookmaker": quote[1] if quote else None,
                "ev": _ev(p, quote[0] if quote else None),
                "both_prone": hp.draw_prone and ap.draw_prone,
                "tendency": round((hp.draw_rate + ap.draw_rate) / 2, 4),
                "reasons": reasons,
            }
        )
    out.sort(
        key=lambda x: (
            x["both_prone"],
            x["ev"] if x["ev"] is not None else -1,
            x["tendency"],
        ),
        reverse=True,
    )
    return out


def repeat_section(
    contexts: list[FixtureContext], profiles: dict[tuple[str, str], ScoreProfile]
) -> list[dict]:
    """Scorelines a team keeps producing; strongest when both teams point at the same final score."""
    out = []
    for c in contexts:
        claims: dict[str, list[str]] = {}
        for side, team in (("home", c.home), ("away", c.away)):
            prof = profiles.get((c.league, team))
            if prof is None or not prof.repeats_score:
                continue
            gf, ga = prof.top_score.split("-")
            final = f"{gf}-{ga}" if side == "home" else f"{ga}-{gf}"  # as home-away
            claims.setdefault(final, []).append(
                f"{team}: انتهت مبارياته {prof.top_score} في {prof.top_hits} من {prof.matches} "
                f"({_pct(prof.top_share)}) مقابل {_pct(prof.league_top_share)} في الدوري، p={prof.top_p:.3f}"
            )
        for final, team_reasons in claims.items():
            p = score_probability(c.matrix, final)
            reasons = list(team_reasons)
            if p is not None:
                reasons.append(f"احتمال هذه النتيجة في النموذج {_pct(p)} (السعر العادل {fair_odds(p)})")
            out.append(
                {
                    **c.head(),
                    "category": "repeat_scores",
                    "market": "CS",
                    "selection": final,
                    "label": f"نتيجة {final}",
                    "probability": round(p, 4) if p is not None else None,
                    "fair_odds": fair_odds(p),
                    "price": None,
                    "bookmaker": None,
                    "ev": None,
                    "agreement": len(team_reasons) >= 2,
                    "reasons": reasons,
                }
            )
    out.sort(key=lambda x: (x["agreement"], x["probability"] or 0.0), reverse=True)
    return out


def correct_score_section(
    contexts: list[FixtureContext], limit: int = 15
) -> list[dict]:
    out = []
    for c in contexts:
        if c.matrix is None:
            continue
        top = top_scores(c.matrix, 3)
        out.append(
            {
                **c.head(),
                "category": "correct_score",
                "market": "CS",
                "selection": top[0]["score"],
                "label": f"نتيجة {top[0]['score']}",
                "probability": top[0]["probability"],
                "fair_odds": top[0]["fair_odds"],
                "price": None,
                "bookmaker": None,
                "ev": None,
                "scores": top,
                "reasons": [
                    "أعلى 3 نتائج: "
                    + "، ".join(f"{s['score']} ({_pct(s['probability'])})" for s in top)
                ],
            }
        )
    out.sort(key=lambda x: x["probability"], reverse=True)
    return out[:limit]


def cards_section(contexts: list[FixtureContext], lean: float = 0.65) -> list[dict]:
    out = []
    for c in contexts:
        if not c.cards:
            continue
        lines = {
            float(k): float(v) for k, v in (c.cards.get("over_under") or {}).items()
        }
        leans = [
            f"أكثر من {k:g} بطاقة: {_pct(v)}"
            for k, v in sorted(lines.items())
            if v >= lean
        ]
        leans += [
            f"أقل من {k:g} بطاقة: {_pct(1 - v)}"
            for k, v in sorted(lines.items())
            if 1 - v >= lean
        ]
        out.append(
            {
                **c.head(),
                "category": "cards",
                "expected_total": round(float(c.cards["expected_total"]), 2),
                "expected_home": round(float(c.cards["expected_home"]), 2),
                "expected_away": round(float(c.cards["expected_away"]), 2),
                "league_average": round(float(c.cards["league_average"]), 2),
                "over_under": {f"{k:g}": round(v, 4) for k, v in sorted(lines.items())},
                "reasons": leans or ["لا ميل واضح لأي خط"],
            }
        )
    out.sort(key=lambda x: x["expected_total"], reverse=True)
    return out


def shots_section(contexts: list[FixtureContext], limit: int = 20) -> list[dict]:
    out = []
    for c in contexts:
        for side, team in (("home", c.home), ("away", c.away)):
            for player in (c.shots or {}).get(side, []):
                rate = float(player["per_match"])
                out.append(
                    {
                        **c.head(),
                        "category": "shots",
                        "team": team,
                        "player": player["player"],
                        "per_match": round(rate, 2),
                        "matches": player["matches"],
                        "p_1plus": round(poisson_at_least(rate, 1), 4),
                        "p_2plus": round(poisson_at_least(rate, 2), 4),
                    }
                )
    out.sort(key=lambda x: x["p_1plus"], reverse=True)
    return out[:limit]


def longshot_section(contexts: list[FixtureContext], limit: int = 12) -> list[dict]:
    out = []
    for c in contexts:
        for (market, selection), (odds, bookmaker) in (c.prices or {}).items():
            p = c.model(market, selection)
            if odds >= LONGSHOT_ODDS and p is not None and p * odds > 1.05:
                out.append(
                    {
                        **c.head(),
                        "category": "longshots",
                        "market": market,
                        "selection": selection,
                        "label": f"{market} {selection}",
                        "probability": round(p, 4),
                        "fair_odds": fair_odds(p),
                        "price": odds,
                        "bookmaker": bookmaker,
                        "ev": _ev(p, odds),
                        "priced": True,
                        "reasons": [
                            f"السعر {odds} أعلى من السعر العادل {fair_odds(p)}"
                        ],
                    }
                )
        if c.matrix is not None:
            best = longshot_scores(c.matrix, LONGSHOT_ODDS, 1)
            if best:
                s = best[0]
                out.append(
                    {
                        **c.head(),
                        "category": "longshots",
                        "market": "CS",
                        "selection": s["score"],
                        "label": f"نتيجة {s['score']}",
                        "probability": s["probability"],
                        "fair_odds": s["fair_odds"],
                        "price": None,
                        "bookmaker": None,
                        "ev": None,
                        "priced": False,
                        "reasons": [
                            f"أرجح نتيجة بسعر عادل فوق {LONGSHOT_ODDS:g}: {_pct(s['probability'])}",
                            f"راهن فقط إذا كان سعر شركتك أعلى من {s['fair_odds']}",
                        ],
                    }
                )
    out.sort(
        key=lambda x: (
            x["priced"],
            x["ev"] if x["ev"] is not None else -1,
            x["probability"],
        ),
        reverse=True,
    )
    return out[:limit]


# --------------------------------------------------------------------------- advice
def _confidence(p: float | None) -> str:
    if p is None:
        return "منخفضة"
    return "عالية" if p >= 0.6 else "متوسطة" if p >= 0.35 else "منخفضة"


def advise(sections: dict[str, list[dict]], limit: int = 5) -> list[dict]:
    """Rank across sections: strict engine > priced positive EV > model-backed without a price."""
    ranked: list[tuple[float, dict]] = []
    for item in sections.get("strongest", []):
        ranked.append(
            (
                100 + (item.get("strength_score") or 0) / 10,
                {
                    **item,
                    "why": [
                        "اجتاز كل شروط المحرك الصارمة (النموذج + الشكل + السوق + Elo)",
                        *item.get("reasons", []),
                    ],
                },
            )
        )
    for key in ("draws", "longshots"):
        for item in sections.get(key, []):
            if item.get("ev") is not None and item["ev"] > 0:
                ranked.append(
                    (
                        80 + min(19.0, item["ev"] * 100),
                        {
                            **item,
                            "why": [
                                f"قيمة متوقعة +{item['ev'] * 100:.1f}% بالسعر {item['price']}",
                                *item["reasons"],
                            ],
                        },
                    )
                )
    for key in ("repeat_scores", "draws"):
        for item in sections.get(key, []):
            p = item.get("probability")
            if p is None or item.get("price"):
                continue
            if key == "repeat_scores" and not item.get("agreement"):
                continue
            if key == "draws" and not item.get("both_prone"):
                continue
            ranked.append(
                (
                    40 + min(39.0, p * 100),
                    {
                        **item,
                        "why": [
                            f"لا يوجد سعر مخزّن: راهن فقط فوق السعر العادل {item['fair_odds']}",
                            *item["reasons"],
                        ],
                    },
                )
            )
    ranked.sort(key=lambda t: t[0], reverse=True)
    seen: set[tuple] = set()
    out = []
    for score, item in ranked:
        ident = (item["fixture_id"], item.get("market"), item.get("selection"))
        if ident in seen:
            continue
        seen.add(ident)
        out.append(
            {
                **item,
                "rank_score": round(score, 1),
                "confidence": _confidence(item.get("probability")),
                "category_label": CATEGORIES.get(item["category"], item["category"]),
            }
        )
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------- database runner
def _best_prices(quotes) -> dict[tuple[str, str], tuple[float, str]]:
    latest: dict[tuple[str, str, str], Any] = {}
    for q in quotes:
        if q.bookmaker.startswith("Market "):  # aggregates (max/avg), not purchasable
            continue
        latest[(q.market, q.selection, q.bookmaker)] = q
    best: dict[tuple[str, str], tuple[float, str]] = {}
    for (market, selection, bookmaker), q in latest.items():
        if (market, selection) not in best or q.odds > best[(market, selection)][0]:
            best[(market, selection)] = (float(q.odds), bookmaker)
    return best


def _context(s: Session, group: list) -> FixtureContext:
    from football_hunter import service as S
    from football_hunter.data.statsbomb_import import team_player_sot_rates

    fx = group[0]
    pred = S.predict_fixture(s, fx)
    return FixtureContext(
        fixture_id=fx.id,
        match=f"{fx.home_team.name} - {fx.away_team.name}",
        league=fx.league.name if fx.league else "",
        home=fx.home_team.name,
        away=fx.away_team.name,
        kickoff=S._utc(fx.kickoff),
        matrix=pred["matrix"] if pred else None,
        markets=pred["markets"] if pred else None,
        prices=_best_prices(S.odds_quotes(s, [x.id for x in group])),
        cards=S.predict_match_stats(s, fx, "cards"),
        shots={
            "home": team_player_sot_rates(s, fx.home_team_id),
            "away": team_player_sot_rates(s, fx.away_team_id),
        },
        fixture=fx,
    )


def _strongest_item(row: dict) -> dict:
    from football_hunter import service as S

    fx, e = row["fixture"], row["evaluation"]
    return {
        "fixture_id": fx.id,
        "match": f"{fx.home_team.name} - {fx.away_team.name}",
        "league": fx.league.name if fx.league else "",
        "kickoff_utc": S._utc(fx.kickoff).isoformat(),
        "category": "strongest",
        "market": e.market,
        "selection": e.selection,
        "label": e.label,
        "probability": round(e.conservative, 4),
        "fair_odds": round(e.fair_odds, 2),
        "price": e.price,
        "bookmaker": e.bookmaker,
        "ev": round(e.conservative_ev, 4) if e.conservative_ev is not None else None,
        "strength_score": e.score,
        "tier": e.tier,
        "reasons": list(e.reasons[:3]),
        "warnings": list(e.warnings[:3]),
    }


def record_advice(
    s: Session,
    advice: list[dict],
    strongest_rows: list[dict],
    fixtures: dict[int, Any],
    now: datetime | None = None,
) -> int:
    """Freeze the recommendations so the record shows later whether they won or lost."""
    from football_hunter import track_record as TR

    by_key = {
        (r["fixture"].id, r["evaluation"].market, r["evaluation"].selection): r
        for r in strongest_rows
    }
    added = 0
    for item in advice:
        mode = RECORD_MODES.get(item["category"])
        fx = fixtures.get(item["fixture_id"])
        if mode is None or item.get("market") is None:
            continue
        row = by_key.get((item["fixture_id"], item["market"], item["selection"]))
        if row is None:
            if fx is None or item.get("probability") is None:
                continue
            p = float(item["probability"])
            row = {
                "fixture": fx,
                "evaluation": SimpleNamespace(
                    market=item["market"],
                    selection=item["selection"],
                    label=item["label"][:64],
                    tier=item["category_label"][:32],
                    score=int(item["rank_score"]),
                    probability=p,
                    conservative=p,
                    price=item.get("price"),
                    bookmaker=item.get("bookmaker"),
                    conservative_ev=item.get("ev"),
                    market_probability=None,
                ),
            }
        added += TR.record_picks(s, [row], ORIGIN, mode, now=now)
    return added


def run(
    s: Session,
    days: int = 2,
    mode: str = "balanced",
    record: bool = True,
    now: datetime | None = None,
) -> dict:
    """Every engine on the next ``days`` of fixtures, merged into sections and ranked advice."""
    from football_hunter import patterns as P
    from football_hunter import service as S
    from football_hunter.config import get_settings

    settings = get_settings()
    now = now or datetime.now(timezone.utc)
    groups = [
        g
        for g in S.group_fixtures(
            S.fixtures_between(s, now, now + timedelta(days=days))
        )
        if g[0].status in ("SCHEDULED", "TIMED")
    ][:MAX_FIXTURES]
    profiles = score_profiles(P.team_matches(s, now - timedelta(days=HISTORY_DAYS)))
    contexts = [_context(s, g) for g in groups]

    scan_rows = S.intelligence_scan(
        s, days=days, max_age_hours=settings.max_data_age_hours, mode=mode
    )
    picks = S.strongest_picks(
        scan_rows,
        mode,
        10,
        min_reliability_score=settings.strongest_min_score,
        min_conservative_ev=settings.strongest_min_conservative_ev,
        min_conservative_probability=settings.strongest_min_probability,
    )
    sections = {
        "strongest": [_strongest_item(r) for r in picks],
        "draws": draw_section(contexts, profiles),
        "repeat_scores": repeat_section(contexts, profiles),
        "correct_score": correct_score_section(contexts),
        "cards": cards_section(contexts),
        "shots": shots_section(contexts),
        "longshots": longshot_section(contexts),
    }
    advice = advise(sections)
    recorded = (
        record_advice(
            s, advice, picks, {c.fixture_id: c.fixture for c in contexts}, now=now
        )
        if record
        else 0
    )
    best = advice[0] if advice else None
    return {
        "generated_utc": now.astimezone(timezone.utc).isoformat(),
        "days_ahead": days,
        "mode": mode,
        "fixtures_analysed": len(contexts),
        "teams_profiled": len(profiles),
        "history_days": HISTORY_DAYS,
        "categories": CATEGORIES,
        "best": best,
        "advice": advice,
        "sections": sections,
        "recorded": recorded,
        "summary": (
            f"الأفضل الآن: {best['label']} في {best['match']} — {best['why'][0]}"
            if best
            else "لا يوجد رهان يستحق اليوم: لا شيء اجتاز الشروط. عدم الرهان قرار صحيح أحياناً."
        ),
        "method": (
            "each section is tested against its own league base rate or priced against the model; "
            "probabilities are estimates, not guarantees"
        ),
    }
