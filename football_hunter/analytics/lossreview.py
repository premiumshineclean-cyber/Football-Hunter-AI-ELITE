"""Link confirmed bets to real finished fixtures and describe recurring patterns.

Descriptive only: a pattern needs a minimum sample before it is reported, and a loss is never
attributed to a cause that match data does not show (e.g. injuries from a ticket image).
"""
from __future__ import annotations

import re
from collections import defaultdict

from football_hunter.analytics.personal import odds_band
from football_hunter.data.teams import canonical_key, team_similarity

MIN_PATTERN = 5


def _norm(name: str | None) -> str:
    return re.sub(r"[^\w]+", " ", (name or "").lower()).strip()


def grade(market: str | None, selection: str | None, hg: int, ag: int) -> bool | None:
    """True/False if the selection can be graded from the final score, None if unsupported."""
    m, sel = (market or "").lower().replace(" ", ""), (selection or "").lower().replace(" ", "")
    total = hg + ag
    if m in ("1x2", "result", "matchwinner"):
        out = "1" if hg > ag else "x" if hg == ag else "2"
        alias = {"home": "1", "draw": "x", "away": "2", "1": "1", "x": "x", "2": "2"}
        return alias.get(sel) == out if sel in alias else None
    if m == "btts":
        return {"yes": hg > 0 and ag > 0, "no": hg == 0 or ag == 0}.get(sel)
    mt = re.fullmatch(r"ou(\d+(?:\.\d+)?)", m)
    if mt and sel in ("over", "under"):
        line = float(mt.group(1))
        return total > line if sel == "over" else total < line
    return None


MIN_SIMILARITY = 0.82


def link_bet(bet: dict, fixtures: list[dict]) -> dict | None:
    """Match a ticket's teams to one stored fixture; ambiguous matches are never linked.

    OCR rarely reproduces a stored name exactly ("Man Utd" against "Man United"), so the
    project's canonical team identity is tried first and a similarity match second. A tie
    between two fixtures is left unlinked rather than guessed.
    """
    home, away = bet.get("home_team"), bet.get("away_team")
    if not home or not away:
        return None
    hk, ak = canonical_key(home), canonical_key(away)
    exact = [f for f in fixtures if canonical_key(f["home"]) == hk and canonical_key(f["away"]) == ak]
    if len(exact) == 1:
        return exact[0]
    if exact:
        return None  # several stored fixtures share these teams: the date is unknown, so do not guess
    scored = []
    for f in fixtures:
        score = min(team_similarity(home, f["home"]), team_similarity(away, f["away"]))
        if score >= MIN_SIMILARITY:
            scored.append((score, f))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    if len(scored) > 1 and scored[1][0] >= scored[0][0] - 1e-9:
        return None  # a tie is ambiguous
    return scored[0][1]


def review(bets: list[dict], fixtures: list[dict]) -> dict:
    """bets: dict rows; fixtures: finished {home, away, hg, ag, league}."""
    linked, unlinked, ungradable = [], 0, 0
    for b in bets:
        f = link_bet(b, fixtures)
        if not f:
            unlinked += 1
            continue
        won = grade(b.get("market"), b.get("selection"), f["hg"], f["ag"])
        if won is None:
            ungradable += 1
            continue
        linked.append({**b, "won": won, "league": b.get("league") or f.get("league"), "score": (f["hg"], f["ag"])})

    def group(key):
        g = defaultdict(list)
        for r in linked:
            g[key(r) or "غير معروف"].append(r)
        out = {}
        for k, rows in g.items():
            n = len(rows)
            out[k] = {"n": n, "wins": sum(r["won"] for r in rows), "reliable": n >= MIN_PATTERN}
        return out

    weak = []
    overall = (sum(r["won"] for r in linked) / len(linked)) if linked else None
    for dim, groups in (("السوق", group(lambda r: r["market"])), ("نطاق السعر", group(odds_band)),
                        ("المنافسة", group(lambda r: r["league"])),
                        ("النوع", group(lambda r: "تراكمي" if r.get("is_accumulator") else "فردي"))):
        for k, v in groups.items():
            if v["reliable"] and overall is not None and v["wins"] / v["n"] < overall - 0.15:
                weak.append(f"{dim} «{k}»: {v['wins']}/{v['n']} نجاح مقابل {overall:.0%} إجمالاً")
    return {"total": len(bets), "linked": len(linked), "unlinked": unlinked, "ungradable": ungradable,
            "overall_hit_rate": overall, "weak_patterns": weak,
            "by_market": group(lambda r: r["market"]), "by_band": group(odds_band)}
