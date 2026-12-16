"""Transparent statistical opportunity scoring.

Everything here is local statistics. No external AI is involved, and nothing is
invented: with too little data a market gets no probability at all.

Scores (0-100) are relative to the competition average, and a high score can never
override poor data quality: the overall score is scaled by data reliability and the
confidence label is capped by it.
"""
from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, NamedTuple

from football_hunter.data.teams import canonical_key

MIN_TEAM_MATCHES = 8
MIN_VENUE_MATCHES = 5
MIN_LEAGUE_MATCHES = 30
SEASON_WINDOW = 30
RECENT_WINDOW = 6
PRIOR_STRENGTH = 8
H2H_MIN = 5
DIVERGENCE = 0.30


class Result(NamedTuple):
    kickoff: datetime  # timezone-aware UTC
    league: str | None
    home: str
    away: str
    hg: int
    ag: int
    # When the result first became available to the system; None keeps
    # compatibility with offline fixtures and older unit-test data.
    fetched_at: datetime | None = None


@dataclass(frozen=True)
class MarketSpec:
    key: str
    market: str
    selection: str
    label: str
    test: Callable[[int, int], bool]


MARKETS = {m.key: m for m in (
    # Scoreline-derived markets; bookmaker value is only reported when a real quote exists.
    MarketSpec("home_win", "1X2", "home", "فوز صاحب الأرض", lambda h, a: h > a),
    MarketSpec("draw", "1X2", "draw", "تعادل", lambda h, a: h == a),
    MarketSpec("away_win", "1X2", "away", "فوز الضيف", lambda h, a: h < a),
    MarketSpec("over05", "OU0.5", "over", "أكثر من 0.5 هدف", lambda h, a: h + a > 0),
    MarketSpec("under05", "OU0.5", "under", "أقل من 0.5 هدف", lambda h, a: h + a < 1),
    MarketSpec("over15", "OU1.5", "over", "أكثر من 1.5 هدف", lambda h, a: h + a > 1),
    MarketSpec("under15", "OU1.5", "under", "أقل من 1.5 هدف", lambda h, a: h + a < 2),
    MarketSpec("over25", "OU2.5", "over", "أكثر من 2.5 هدف", lambda h, a: h + a > 2),
    MarketSpec("under25", "OU2.5", "under", "أقل من 2.5 هدف", lambda h, a: h + a < 3),
    MarketSpec("over35", "OU3.5", "over", "أكثر من 3.5 هدف", lambda h, a: h + a > 3),
    MarketSpec("under35", "OU3.5", "under", "أقل من 3.5 هدف", lambda h, a: h + a < 4),
    MarketSpec("btts", "BTTS", "yes", "الفريقان يسجلان", lambda h, a: h > 0 and a > 0),
    MarketSpec("btts_no", "BTTS", "no", "أحد الفريقين لا يسجل", lambda h, a: h == 0 or a == 0),
)}
LABEL_ORDER = ["ضعيف", "متوسط", "جيد", "قوي"]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a proportion."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (c - m) / d), min(1.0, (c + m) / d)


def shrink(k: float, n: int, base: float, strength: float = PRIOR_STRENGTH) -> float:
    """Pull a small-sample rate towards the competition base rate."""
    return (k + base * strength) / (n + strength)


def _available_by(result: Result, as_of: datetime) -> bool:
    """Whether a result was known by the prediction timestamp (prevents look-ahead)."""
    fetched = result.fetched_at
    if fetched is None:
        return True
    if fetched.tzinfo is None and as_of.tzinfo is not None:
        fetched = fetched.replace(tzinfo=as_of.tzinfo)
    elif fetched.tzinfo is not None and as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=fetched.tzinfo)
    return fetched <= as_of


class _Series:
    """Sorted results with date-aware availability filtering for leakage-safe rates."""

    def __init__(self, rows: list[Result]):
        self.rows = rows
        self.times = [r.kickoff for r in rows]

    def counts(self, as_of: datetime) -> tuple[int, dict[str, int]]:
        i = bisect_left(self.times, as_of)  # strictly before as_of
        eligible = [r for r in self.rows[:i] if _available_by(r, as_of)]
        return len(eligible), {
            key: sum(1 for row in eligible if spec.test(row.hg, row.ag))
            for key, spec in MARKETS.items()
        }


def _team_key(name: str) -> str:
    """Cross-source team identity (aliases + accent/legal-form folding) for history matching."""
    return canonical_key(name)


class ResultIndex:
    def __init__(self, results: list[Result]):
        self.results = sorted(results, key=lambda r: r.kickoff)
        self.by_team: dict[str, list[Result]] = {}
        by_league: dict[str | None, list[Result]] = {}
        for r in self.results:
            self.by_team.setdefault(_team_key(r.home), []).append(r)
            self.by_team.setdefault(_team_key(r.away), []).append(r)
            by_league.setdefault(r.league, []).append(r)
        self._all = _Series(self.results)
        self._league = {k: _Series(v) for k, v in by_league.items()}

    def games(self, team: str, as_of: datetime, venue: str | None = None) -> list[Result]:
        team_key = _team_key(team)
        rows = [r for r in self.by_team.get(team_key, ())
                if r.kickoff < as_of and _available_by(r, as_of)]
        if venue == "home":
            rows = [r for r in rows if _team_key(r.home) == team_key]
        elif venue == "away":
            rows = [r for r in rows if _team_key(r.away) == team_key]
        return rows

    def head_to_head(self, home: str, away: str, as_of: datetime) -> list[Result]:
        home_key, away_key = _team_key(home), _team_key(away)
        return [r for r in self.by_team.get(home_key, ())
                if r.kickoff < as_of and _available_by(r, as_of)
                and {_team_key(r.home), _team_key(r.away)} == {home_key, away_key}]

    def base_rates(self, league: str | None, as_of: datetime) -> dict | None:
        scope = "league"
        n, cnt = self._league[league].counts(as_of) if league in self._league else (0, {})
        if n < MIN_LEAGUE_MATCHES:
            scope = "global"
            n, cnt = self._all.counts(as_of)
        if n < MIN_LEAGUE_MATCHES:
            return None
        return {"n": n, "scope": scope, **{k: cnt[k] / n for k in MARKETS}}


def _count(rows: list[Result], key: str, team: str | None = None, fixture_side: str | None = None) -> int:
    # For 1X2 team form, measure the target team's win/loss rate in the
    # upcoming fixture's perspective, regardless of whether it played home
    # or away in the historical match.
    if team is not None and fixture_side in ("home", "away") and key in ("home_win", "away_win"):
        wins = 0
        team_key = _team_key(team)
        for r in rows:
            home_key, away_key = _team_key(r.home), _team_key(r.away)
            if home_key == team_key:
                gf, ga = r.hg, r.ag
            elif away_key == team_key:
                gf, ga = r.ag, r.hg
            else:
                # A caller may supply a broader row set; unrelated fixtures
                # must never be counted as wins or losses for this team.
                continue
            if key == "home_win":
                wins += (gf > ga) if fixture_side == "home" else (gf < ga)
            else:
                wins += (gf < ga) if fixture_side == "home" else (gf > ga)
        return int(wins)
    test = MARKETS[key].test
    return sum(1 for r in rows if test(r.hg, r.ag))


def form_stats(team: str, rows: list[Result]) -> dict | None:
    if not rows:
        return None
    team_key = _team_key(team)
    gf = [r.hg if _team_key(r.home) == team_key else r.ag for r in rows]
    ga = [r.ag if _team_key(r.home) == team_key else r.hg for r in rows]
    n = len(rows)
    pts = sum(3 if f > a else 1 if f == a else 0 for f, a in zip(gf, ga))
    return {"n": n, "ppg": pts / n, "gf": sum(gf) / n, "ga": sum(ga) / n,
            "clean_sheets": sum(a == 0 for a in ga) / n, "failed_to_score": sum(f == 0 for f in gf) / n}


def confidence_label(overall: float, reliability: float) -> str:
    """Overall quality label, capped by data reliability so weak data can never read as strong."""
    base = 3 if overall >= 70 else 2 if overall >= 55 else 1 if overall >= 40 else 0
    cap = 0 if reliability < 40 else 1 if reliability < 60 else 2 if reliability < 75 else 3
    return LABEL_ORDER[min(base, cap)]


def _reliability(sample: int, base_n: int, age_hours: float, flags: int, sources: int) -> float:
    fresh = 1.0 if age_hours <= 6 else 0.7 if age_hours <= 24 else 0.3 if age_hours <= 72 else 0.0
    score = 100 * (0.45 * min(1, sample / 20) + 0.20 * min(1, base_n / 100)
                   + 0.25 * fresh + 0.10 * min(1, sources / 2))
    return max(0.0, round(score - 10 * flags))


def _venue_view(index: ResultIndex, team: str, as_of: datetime, venue: str) -> dict:
    allg = index.games(team, as_of)[-SEASON_WINDOW:]
    ven = index.games(team, as_of, venue)[-15:]
    use_venue = len(ven) >= MIN_VENUE_MATCHES
    return {"all": allg, "used": ven if use_venue else allg, "venue_used": use_venue,
            "recent": allg[-RECENT_WINDOW:]}


def analyze_fixture(index: ResultIndex, home: str, away: str, league: str | None, as_of: datetime,
                    data_age_hours: float = 0.0, model: dict | None = None,
                    odds: dict | None = None, source_count: int = 1) -> dict:
    """Score one fixture using only results played strictly before `as_of`.

    model: optional {(market, selection): probability} from the Poisson model.
    odds:  optional {(market, selection): decimal odds}; value is only flagged with real odds.
    """
    base = index.base_rates(league, as_of)
    if base is None:
        return {"insufficient": f"عينة المنافسة أقل من {MIN_LEAGUE_MATCHES} مباراة منتهية."}
    hv, av = _venue_view(index, home, as_of, "home"), _venue_view(index, away, as_of, "away")
    short = [f"{t}: {len(v['all'])}" for t, v in ((home, hv), (away, av)) if len(v["all"]) < MIN_TEAM_MATCHES]
    if short:
        return {"insufficient": f"مباريات سابقة أقل من {MIN_TEAM_MATCHES} (" + "، ".join(short) + ")."}

    h2h = index.head_to_head(home, away, as_of)
    sample = min(len(hv["used"]), len(av["used"]))
    flags, risks, missing = 0, [], []
    markets = {}
    for key, spec in MARKETS.items():
        kh, nh = _count(hv["used"], key, home, "home"), len(hv["used"])
        ka, na = _count(av["used"], key, away, "away"), len(av["used"])
        rh, ra = shrink(kh, nh, base[key]), shrink(ka, na, base[key])
        p, basis = (rh + ra) / 2, ["إحصاءات الفريقين"]
        mp = (model or {}).get((spec.market, spec.selection))
        if mp is not None:
            p, basis = 0.5 * p + 0.5 * mp, basis + ["نموذج بواسون/ديكسون-كولز"]
        lo, hi = wilson(kh + ka, nh + na)
        half = (hi - lo) / 2
        recent = {
            home: (_count(hv["recent"], key, home, "home") / len(hv["recent"]) if hv["recent"] else None),
            away: (_count(av["recent"], key, away, "away") / len(av["recent"]) if av["recent"] else None),
        }
        season = {
            home: _count(hv["all"], key, home, "home") / len(hv["all"]),
            away: _count(av["all"], key, away, "away") / len(av["all"]),
        }
        diverge = [t for t in (home, away)
                   if recent[t] is not None and len(hv["recent"] if t == home else av["recent"]) >= 5
                   and abs(recent[t] - season[t]) >= DIVERGENCE]
        potential = round(max(0.0, min(100.0, 50 + 250 * (p - base[key]))))
        markets[key] = {
            "label": spec.label, "probability": p, "interval": (max(0.0, p - half), min(1.0, p + half)),
            "sample": nh + na, "team_rates": {home: rh, away: ra}, "raw_rates": {home: kh / nh, away: ka / na},
            "base_rate": base[key], "recent": recent, "season": season, "diverging": diverge,
            "potential": potential, "basis": basis, "reasons_for": [], "reasons_against": [], "value": None,
        }
        m = markets[key]
        edge = p - base[key]
        (m["reasons_for"] if edge >= 0.03 else m["reasons_against"]).append(
            f"معدل {spec.label}: {home} {kh / nh:.0%} ({nh} مباراة) و{away} {ka / na:.0%} ({na} مباراة) "
            f"مقابل {base[key]:.0%} متوسط المنافسة" + (" (الفارق ضعيف)" if abs(edge) < 0.03 else ""))
        if edge < -0.03:
            m["reasons_against"].append(f"الاحتمال التقديري {p:.0%} أقل من متوسط المنافسة.")
        if diverge:
            m["reasons_against"].append("تباين بين الشكل الأخير والموسم لدى " + "، ".join(diverge) + ".")
        if key == "draw":
            if len(h2h) >= H2H_MIN:
                d = _count(h2h, "draw")
                m["reasons_for" if d / len(h2h) > base["draw"] + 0.05 else "reasons_against"].append(
                    f"التعادل في {d} من {len(h2h)} مواجهات مباشرة سابقة.")
            else:
                m["reasons_against"].append(f"المواجهات المباشرة ({len(h2h)}) أقل من {H2H_MIN}؛ لا يعتمد عليها.")
        quotes = odds or {}
        quote = quotes.get((spec.market, spec.selection))
        if quote and quote > 1.0:
            ev = p * quote - 1
            m["value"] = {"odds": quote, "ev": ev, "is_value": ev >= 0.03 and (p - half) > 1 / quote}
        flags += len(diverge) > 0

    if not hv["venue_used"] or not av["venue_used"]:
        risks.append("عينة الملعب (بيت/خارج) قليلة؛ استُخدمت كل المباريات.")
    if len(h2h) < H2H_MIN:
        risks.append(f"مواجهات مباشرة قليلة ({len(h2h)}).")
    if sample < 15:
        risks.append(f"العينة صغيرة ({sample} مباراة في الجانب الأضعف).")
    if base["scope"] == "global":
        risks.append("بيانات المنافسة قليلة؛ استُخدم المتوسط العام كمرجع.")
    if data_age_hours > 24:
        risks.append(f"بيانات المباراة قديمة ({data_age_hours:.0f} ساعة).")
    if flags:
        risks.append("تباين واضح بين الشكل الأخير ومتوسط الموسم في بعض الأسواق.")
    missing += ["الإصابات والتشكيلات (غير مدمجة في هذه الدرجات)", "الدوافع والإرهاق والطقس"]
    if not odds:
        missing.append("أسعار المراهنات (لا يمكن تحديد القيمة)")
    if not model:
        missing.append("نموذج الأهداف (عينة غير كافية)")

    rel = _reliability(sample, base["n"], data_age_hours, flags, source_count + (1 if model else 0) - 1 or 1)
    for m in markets.values():
        m["overall"] = round(m["potential"] * rel / 100)
        m["confidence"] = confidence_label(m["overall"], rel)
    return {"markets": markets, "reliability": rel, "base": base, "risks": risks, "missing": missing,
            "h2h": {"n": len(h2h), "draws": _count(h2h, "draw")},
            "form": {home: form_stats(home, hv["all"]), away: form_stats(away, av["all"])},
            "form_recent": {home: form_stats(home, hv["recent"]), away: form_stats(away, av["recent"])},
            "home": home, "away": away, "venue_used": (hv["venue_used"], av["venue_used"])}


# ---- Local statistical "agents": plain Python functions over the analysis, not LLMs. ----
AGENT_KIND = "محرك إحصائي محلي"


def _fmt_form(team: str, f: dict | None) -> str:
    return (f"{team}: {f['ppg']:.2f} نقطة/مباراة، يسجل {f['gf']:.2f} ويستقبل {f['ga']:.2f} ({f['n']} مباراة)"
            if f else f"{team}: لا توجد بيانات")


def agents_report(a: dict) -> list[dict]:
    """Eight specialist views. Each entry states it is a local statistical engine."""
    if "markets" not in a:
        return [{"name": "وكيل جودة البيانات", "kind": AGENT_KIND, "lines": [a.get("insufficient", "بيانات غير كافية")]}]
    h, w, mk = a["home"], a["away"], a["markets"]
    form, rec = a["form"], a["form_recent"]
    draw, o15, o25, u25, bt = (mk[k] for k in ("draw", "over15", "over25", "under25", "btts"))

    def goals(m): return f"{m['label']}: {m['probability']:.0%} (متوسط المنافسة {m['base_rate']:.0%})"

    defensive = []
    for t in (h, w):
        s, r = form[t], rec[t]
        if s and r and r["n"] >= 5 and r["ga"] - s["ga"] >= 0.5:
            defensive.append(f"{t}: تدهور دفاعي حديث ({r['ga']:.2f} هدف/مباراة مقابل {s['ga']:.2f} للموسم).")
        if s:
            defensive.append(f"{t}: شباك نظيفة {s['clean_sheets']:.0%}، بدون تسجيل {s['failed_to_score']:.0%}.")

    best = max(mk.values(), key=lambda m: m["overall"])
    disagreements = [f"{m['label']}: درجة {m['potential']} لكن الثقة {m['confidence']} بسبب موثوقية البيانات."
                     for m in mk.values() if m["potential"] >= 60 and LABEL_ORDER.index(m["confidence"]) < 2]
    value = []
    for m in mk.values():
        v = m["value"]
        if v:
            value.append(f"{m['label']}: سعر {v['odds']:.2f}، قيمة متوقعة {v['ev']:+.1%}"
                         + (" — قيمة محتملة" if v["is_value"] else " — لا قيمة موثوقة"))
    return [
        {"name": "وكيل ذكاء المباراة", "kind": AGENT_KIND,
         "lines": [f"المنافسة: عينة {a['base']['n']} مباراة ({'المنافسة' if a['base']['scope'] == 'league' else 'متوسط عام'})",
                   f"أفضل فرصة إحصائية: {best['label']} (الدرجة العامة {best['overall']}/100)"]},
        {"name": "وكيل صيد التعادل", "kind": AGENT_KIND,
         "lines": [goals(draw), f"مواجهات مباشرة: {a['h2h']['draws']} تعادل من {a['h2h']['n']}"]},
        {"name": "وكيل صيد الأهداف", "kind": AGENT_KIND,
         "lines": [goals(o15), goals(o25), goals(u25), goals(bt)]},
        {"name": "وكيل تحليل الشكل", "kind": AGENT_KIND,
         "lines": [_fmt_form(h, form[h]), _fmt_form(w, form[w]),
                   "الشكل الأخير: " + "؛ ".join(_fmt_form(t, rec[t]) for t in (h, w))]},
        {"name": "وكيل الضعف الدفاعي", "kind": AGENT_KIND, "lines": defensive or ["لا توجد بيانات كافية"]},
        {"name": "وكيل جودة البيانات", "kind": AGENT_KIND,
         "lines": [f"الموثوقية {a['reliability']}/100", *a["risks"], *["ناقص: " + x for x in a["missing"]]]},
        {"name": "وكيل القيمة", "kind": AGENT_KIND,
         "lines": value or ["لا توجد أسعار موثوقة؛ لا يمكن تحديد القيمة."]},
        {"name": "وكيل المراجعة النهائية", "kind": AGENT_KIND,
         "lines": disagreements or ["لا تعارض واضح بين الدرجات وجودة البيانات."]},
    ]
