"""Web performance page: the bot's audited record, steam alerts and model accuracy on one page.

Served by the bridge web app at ``/performance`` (HTML) and ``/performance/data.json``.
Access is off unless ``PERFORMANCE_PAGE_TOKEN`` (open with ``?key=...``) or
``PERFORMANCE_PAGE_PUBLIC=true`` is set. The page is read-only, rendered on the server
(no external scripts, fonts or images) and refreshes itself every ten minutes.
"""
from __future__ import annotations

import hmac
import json
import re
from pathlib import Path
import math
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from football_hunter import MODEL_VERSION
from football_hunter import service as S
from football_hunter import patterns as PAT
from football_hunter import steam as STEAM
from football_hunter import track_record as TR
from football_hunter.config import get_settings
from football_hunter.db import models as D

PERIODS = ((7, "7 أيام"), (30, "30 يوماً"), (90, "90 يوماً"), (0, "كل السجل"))
STATUS_TEXT = {"won": "✅ فاز", "lost": "❌ خسر", "pending": "⏳ بانتظار", "void": "➖ ملغى"}
MIN_TOKEN_LENGTH = 16


# ---------------------------------------------------------------------------- access
def page_access(request: Request) -> str:
    """Returns the key to carry in links; raises 404 when the page is off, 401 on a wrong key."""
    cfg = get_settings()
    token = (cfg.performance_page_token or "").strip()
    if cfg.performance_page_public:
        return ""
    if len(token) < MIN_TOKEN_LENGTH:
        raise HTTPException(status_code=404, detail="Performance page is not enabled.")
    supplied = request.query_params.get("key", "")
    if not supplied or not hmac.compare_digest(supplied, token):
        raise HTTPException(status_code=401, detail="Invalid or missing key.")
    return supplied


def page_enabled() -> bool:
    cfg = get_settings()
    return bool(cfg.performance_page_public or len((cfg.performance_page_token or "").strip()) >= MIN_TOKEN_LENGTH)


# ---------------------------------------------------------------------------- data
def _iso(value: datetime | None) -> str | None:
    return S._utc(value).isoformat() if value else None


def _quota_snapshot(now: datetime | None = None) -> list[dict]:
    """Read the local OddsPapi usage ledger without network access or writes."""
    now = now or datetime.now(timezone.utc)
    try:
        cfg = get_settings()
        raw_path = getattr(cfg, "oddspapi_usage_path", None)
        if not raw_path:
            return []
        path = Path(raw_path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("provider") != "OddsPapi":
            return []

        month = str(payload.get("month") or "")
        used = payload.get("used")
        limit = payload.get("limit")
        updated_at = payload.get("updated_at")

        if (not re.fullmatch(r"\d{4}-\d{2}", month)
                or not isinstance(used, int) or isinstance(used, bool) or used < 0
                or not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0):
            return []

        current = month == now.strftime("%Y-%m")
        return [{
            "provider": "OddsPapi",
            "month": month,
            "used": used,
            "limit": limit,
            "remaining": max(0, limit - used) if current else None,
            "updated_at": str(updated_at) if updated_at else None,
            "current_month": current,
            "source": "local_saved_counter",
        }]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def profit_curve(s: Session, days: int | None, now: datetime | None = None) -> list[dict]:
    """Cumulative flat-stake profit of settled, priced picks in kick-off order."""
    now = now or datetime.now(timezone.utc)
    q = select(D.TrackedPick).where(D.TrackedPick.status.in_(("won", "lost")), D.TrackedPick.price.is_not(None))
    if days:
        q = q.where(D.TrackedPick.created_at >= now - timedelta(days=days))
    total, points = 0.0, []
    for pick in s.scalars(q.order_by(D.TrackedPick.kickoff, D.TrackedPick.id)):
        total += pick.profit or 0.0
        fx = s.get(D.Fixture, pick.fixture_id)
        points.append({"at": _iso(pick.kickoff), "profit": round(total, 3), "label": pick.label,
                       "match": f"{fx.home_team.name} × {fx.away_team.name}" if fx else f"#{pick.fixture_id}",
                       "won": pick.status == "won"})
    return points


def collect(s: Session, days: int | None, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    record = TR.summary(s, days, now)  # read-only: the bot settles picks and alerts every 15 minutes
    steam = STEAM.summary(s, days, now)
    calibration = S.model_calibration(s)
    report = calibration.get("report") or {}
    calibrator = calibration.get("calibrator")
    steam_recent = []
    for alert in steam.pop("recent"):
        fx = s.get(D.Fixture, alert.fixture_id)
        steam_recent.append({
            "match": f"{fx.home_team.name} × {fx.away_team.name}" if fx else f"#{alert.fixture_id}",
            "market": alert.market, "selection": alert.selection, "level": alert.level, "book": alert.book,
            "price_before": alert.price_before, "price_now": alert.price_now,
            "prob_before": alert.prob_before, "prob_now": alert.prob_now,
            "best_price": alert.best_price, "best_book": alert.best_book, "status": alert.status,
            "closing_probability": alert.closing_probability, "created_at": _iso(alert.created_at)})
    sources = [{
        "name": d.name,
        "ok": not d.last_error,
        "successes": d.successes or 0,
        "failures": d.failures or 0,
        "has_error": bool(d.last_error),
        "last_success_at": _iso(d.last_success_at),
        "reliability": d.reliability,
    } for d in s.scalars(select(D.DataSource).order_by(D.DataSource.name))]
    return {
        "generated_at": now.isoformat(), "model_version": MODEL_VERSION, "days": days,
        "record": {**record, "hit_ci": list(record["hit_ci"])},
        "curve": profit_curve(s, days, now),
        "steam": {**steam, "hit_ci": list(steam["hit_ci"]), "recent": steam_recent},
        "accuracy": {
            "samples": calibration.get("samples", 0), "matches": calibration.get("matches", 0),
            "with_shots": calibration.get("with_shots", 0),
            "one_x_two": report.get("1X2"), "over_under": report.get("OU2.5"),
            "home_bins": [list(b) for b in report.get("home_bins", [])],
            "enabled": {m: calibrator.enabled(m) for m in ("1X2", "OU2.5")} if calibrator else {},
        },
        "sources": sources,
        "quotas": _quota_snapshot(now),
        "coverage": coverage(s),
        "patterns": [
            {"team": p.team, "league": p.league, "label": p.label, "detail": p.detail, "hits": p.hits,
             "matches": p.matches, "rate": p.rate, "base_rate": p.base_rate, "lift": p.lift,
             "p_value": p.p_value}
            for p in PAT.summarise(PAT.scan(s), 10)],
    }


def coverage(s: Session) -> dict:
    """How much real data the engines are standing on."""
    finished = (D.Fixture.status == "FINISHED", D.Fixture.home_goals.is_not(None))
    matches = s.scalar(select(func.count(D.Fixture.id)).where(*finished)) or 0
    return {
        "matches": matches,
        "leagues": s.scalar(select(func.count(D.League.id))) or 0,
        "teams": s.scalar(select(func.count(D.Team.id))) or 0,
        "with_corners": s.scalar(select(func.count(D.Fixture.id)).where(
            *finished, D.Fixture.home_corners.is_not(None))) or 0,
        "with_halves": s.scalar(select(func.count(D.Fixture.id)).where(
            *finished, D.Fixture.home_half_goals.is_not(None))) or 0,
        "prices": s.scalar(select(func.count(D.OddsHistory.id))) or 0,
    }


def json_safe(data: dict) -> dict:
    def clean(value):
        if isinstance(value, dict):
            return {str(k): clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [clean(v) for v in value]
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if isinstance(value, datetime):
            return value.isoformat()
        return value
    return clean(data)


# ---------------------------------------------------------------------------- formatting
def _pct(value: float | None, signed: bool = False) -> str:
    if value is None:
        return "—"
    return f"{value:+.1%}" if signed else f"{value:.0%}"


def _units(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f}"


def _p_value(p: float) -> str:
    """A p-value is never exactly zero, so a tiny one is shown as a bound, not as 0.0000."""
    return "< 0.0001" if p < 0.0001 else f"{p:.4f}"


def _tile(label: str, value: str, note: str = "", tone: str = "") -> str:
    return (f'<div class="tile"><div class="tile-label">{escape(label)}</div>'
            f'<div class="tile-value {tone}">{escape(value)}</div>'
            + (f'<div class="tile-note">{escape(note)}</div>' if note else "") + "</div>")


def _tone(value: float | None) -> str:
    if value is None or abs(value) < 1e-9:
        return ""
    return "up" if value > 0 else "down"


def _table(headers: list[str], rows: list[list[str]], empty: str) -> str:
    if not rows:
        return f'<p class="empty">{escape(empty)}</p>'
    head = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _nice_step(span: float, ticks: int = 4) -> float:
    raw = max(span, 1e-9) / ticks
    power = 10 ** math.floor(math.log10(raw))
    for mult in (1, 2, 2.5, 5, 10):
        if raw <= mult * power:
            return mult * power
    return 10 * power


def _script_json(value) -> str:
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


# ---------------------------------------------------------------------------- charts
def profit_chart(points: list[dict]) -> str:
    if len(points) < 2:
        return ('<p class="empty">يظهر منحنى الربح بعد حسم اختيارين على الأقل. '
                "كل اختيار يُحفظ بسعره لحظة نشره ويُحسم تلقائياً بعد المباراة.</p>")
    width, height, left, right, top, bottom = 720, 260, 56, 96, 16, 32
    values = [0.0] + [p["profit"] for p in points]
    lo, hi = min(values), max(values)
    step = _nice_step(hi - lo or 1.0)
    lo, hi = math.floor(lo / step) * step, math.ceil(hi / step) * step
    if hi == lo:
        hi = lo + step
    n = len(points)

    def x(i: int) -> float:
        return left + (width - left - right) * (i / max(1, n - 1))

    def y(v: float) -> float:
        return top + (height - top - bottom) * (1 - (v - lo) / (hi - lo))

    grid, ticks = [], []
    tick = lo
    while tick <= hi + 1e-9:
        yy = y(tick)
        grid.append(f'<line class="{"axis" if abs(tick) < 1e-9 else "grid"}" x1="{left}" x2="{width - right}" '
                    f'y1="{yy:.1f}" y2="{yy:.1f}"/>')
        text = "0" if abs(tick) < 1e-9 else f"{tick:+g}"
        ticks.append(f'<text class="tick" x="{left - 8}" y="{yy + 4:.1f}" text-anchor="end">{text}</text>')
        tick += step
    xticks = []
    for i in sorted({0, n // 2, n - 1}):
        label = escape((points[i]["at"] or "")[:10])
        anchor = "start" if i == 0 else "end" if i == n - 1 else "middle"
        xticks.append(f'<text class="tick" x="{x(i):.1f}" y="{height - 8}" text-anchor="{anchor}">{label}</text>')
    line = " ".join(f"{x(i):.1f},{y(p['profit']):.1f}" for i, p in enumerate(points))
    area = f"{x(0):.1f},{y(0):.1f} {line} {x(n - 1):.1f},{y(0):.1f}"
    end = points[-1]
    payload = [{"x": round(x(i), 1), "y": round(y(p["profit"]), 1), "v": p["profit"], "at": (p["at"] or "")[:10],
                "label": p["label"], "match": p["match"], "won": p["won"]} for i, p in enumerate(points)]
    return f'''<div class="chart" data-chart="profit">
<svg viewBox="0 0 {width} {height}" role="img" tabindex="0" aria-label="منحنى الربح التراكمي بوحدة رهان ثابتة، آخر قيمة {end["profit"]:+.2f}">
{"".join(grid)}{"".join(ticks)}{"".join(xticks)}
<polygon class="area" points="{area}"/>
<polyline class="line" points="{line}"/>
<circle class="end-dot" cx="{x(n - 1):.1f}" cy="{y(end["profit"]):.1f}" r="4"/>
<text class="end-label" x="{x(n - 1) + 8:.1f}" y="{y(end["profit"]) + 4:.1f}">{end["profit"]:+.2f}</text>
<line class="crosshair" x1="0" x2="0" y1="{top}" y2="{height - bottom}" visibility="hidden"/>
<circle class="focus-dot" r="5" visibility="hidden"/>
</svg>
<div class="tooltip" hidden></div>
<script type="application/json" class="chart-data">{_script_json(payload)}</script>
</div>'''


def calibration_chart(bins: list[list[float]]) -> str:
    if not bins:
        return '<p class="empty">لا توجد مباريات اختبار كافية بعد لرسم المعايرة.</p>'
    width, height, left, right, top, bottom = 720, 240, 44, 16, 16, 40
    plot_h = height - top - bottom
    band = (width - left - right) / len(bins)
    bar = min(24.0, band / 3)
    hi = max(0.8, max(max(b[0], b[2]) for b in bins))
    hi = math.ceil(hi * 10) / 10
    parts, ticks = [], []
    for k in range(0, int(round(hi * 10)) + 1, 2):
        value = k / 10
        yy = top + plot_h * (1 - value / hi)
        parts.append(f'<line class="{"axis" if k == 0 else "grid"}" x1="{left}" x2="{width - right}" '
                     f'y1="{yy:.1f}" y2="{yy:.1f}"/>')
        ticks.append(f'<text class="tick" x="{left - 6}" y="{yy + 4:.1f}" text-anchor="end">{value:.0%}</text>')
    bars = []
    for i, (calibrated, _raw, actual, count) in enumerate(bins):
        center = left + band * (i + 0.5)
        for j, (value, cls, name) in enumerate(((calibrated, "s1", "توقع النموذج"), (actual, "s2", "حصل فعلاً"))):
            h = plot_h * value / hi
            x0 = center - bar - 1 + j * (bar + 2)  # 2px surface gap between the pair
            y0 = top + plot_h - h
            r = min(4.0, h)
            path = (f"M{x0:.1f},{top + plot_h:.1f} V{y0 + r:.1f} Q{x0:.1f},{y0:.1f} {x0 + r:.1f},{y0:.1f} "
                    f"H{x0 + bar - r:.1f} Q{x0 + bar:.1f},{y0:.1f} {x0 + bar:.1f},{y0 + r:.1f} V{top + plot_h:.1f} Z")
            tip = f"المجموعة {i + 1} ({count} مباراة) · {name}: {value:.0%}"
            bars.append(f'<path class="bar {cls}" d="{path}" tabindex="0" data-tip="{escape(tip)}"/>'
                        f'<rect class="hit" x="{x0 - 2:.1f}" y="{top}" width="{bar + 4:.1f}" height="{plot_h:.1f}" '
                        f'data-tip="{escape(tip)}"/>')
        bars.append(f'<text class="tick" x="{center:.1f}" y="{height - 20}" text-anchor="middle">{i + 1}</text>')
    return f'''<div class="legend"><span><i class="key s1"></i>توقع النموذج (بعد التصحيح)</span>
<span><i class="key s2"></i>حصل فعلاً</span></div>
<div class="chart" data-chart="bars">
<svg viewBox="0 0 {width} {height}" role="img" aria-label="معايرة احتمال فوز صاحب الأرض: توقع النموذج مقابل الواقع في خمس مجموعات">
{"".join(parts)}{"".join(ticks)}{"".join(bars)}
<text class="tick" x="{(width + left) / 2:.0f}" y="{height - 4}" text-anchor="middle">مجموعات الاحتمال من الأقل إلى الأعلى</text>
</svg>
<div class="tooltip" hidden></div>
</div>'''


# ---------------------------------------------------------------------------- page
STYLE = """
:root{color-scheme:light;--page:#f9f9f9;--surface:#ffffff;--ink:#191919;--ink-2:#666666;--grid:#e7e7e7;
--axis:#c2c2c2;--ring:rgba(11,11,11,.10);--s1:#257de0;--s2:#f47230;--up:#006c10;--down:#c62f30;--accent:#257de0}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])){color-scheme:dark;--page:#0b0b0b;
--surface:#191919;--ink:#efefef;--ink-2:#9c9c9c;--grid:#303030;--axis:#474747;--ring:rgba(255,255,255,.10);
--s1:#338ced;--s2:#e76624;--up:#53c556;--down:#eb6263;--accent:#338ced}}
:root[data-theme="dark"]{color-scheme:dark;--page:#0b0b0b;--surface:#191919;--ink:#efefef;--ink-2:#9c9c9c;
--grid:#303030;--axis:#474747;--ring:rgba(255,255,255,.10);--s1:#338ced;--s2:#e76624;--up:#53c556;--down:#eb6263;
--accent:#338ced}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.6 system-ui,-apple-system,"Segoe UI",Tahoma,sans-serif}
main{max-width:1080px;margin:0 auto;padding:16px}
header h1{font-size:24px;margin:8px 0 2px}
.sub{color:var(--ink-2);margin:0 0 12px}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 16px}
.filters a{padding:6px 12px;border-radius:999px;border:1px solid var(--ring);color:var(--ink);text-decoration:none;
background:var(--surface)}
.filters a[aria-current="page"]{border-color:var(--accent);font-weight:600}
section{background:var(--surface);border:1px solid var(--ring);border-radius:12px;padding:16px;margin:0 0 16px}
section h2{font-size:18px;margin:0 0 4px}
.note{color:var(--ink-2);margin:0 0 12px;font-size:14px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:0 0 16px}
.tile{border:1px solid var(--ring);border-radius:10px;padding:10px 12px}
.tile-label{color:var(--ink-2);font-size:13px}
.tile-value{font-size:24px;font-weight:600}
.tile-value.up{color:var(--up)}.tile-value.down{color:var(--down)}
.tile-note{color:var(--ink-2);font-size:12px}
h3{font-size:15px;margin:16px 0 8px}
.table-wrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:14px}
th,td{padding:6px 8px;border-bottom:1px solid var(--grid);text-align:start;white-space:nowrap}
th{color:var(--ink-2);font-weight:500}
td{font-variant-numeric:tabular-nums}
.empty{color:var(--ink-2);margin:8px 0}
.chart{position:relative;direction:ltr}
.chart svg{width:100%;height:auto;display:block;outline:none}
.chart svg:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.grid{stroke:var(--grid);stroke-width:1}.axis{stroke:var(--axis);stroke-width:1}
.tick{fill:var(--ink-2);font-size:12px;font-variant-numeric:tabular-nums}
.line{fill:none;stroke:var(--s1);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.area{fill:var(--s1);opacity:.1}
.end-dot,.focus-dot{fill:var(--s1);stroke:var(--surface);stroke-width:2}
.end-label{fill:var(--ink);font-size:13px;font-weight:600}
.crosshair{stroke:var(--axis);stroke-width:1}
.bar.s1{fill:var(--s1)}.bar.s2{fill:var(--s2)}
.bar:hover,.bar:focus{opacity:.8;outline:none}
.hit{fill:transparent}
.legend{display:flex;gap:16px;flex-wrap:wrap;color:var(--ink-2);font-size:13px;margin:0 0 6px}
.key{display:inline-block;width:12px;height:12px;border-radius:3px;margin-inline-end:6px;vertical-align:-1px}
.key.s1{background:var(--s1)}.key.s2{background:var(--s2)}
.tooltip{position:absolute;pointer-events:none;background:var(--surface);color:var(--ink);border:1px solid var(--ring);
border-radius:8px;padding:6px 10px;font-size:13px;box-shadow:0 4px 16px rgba(0,0,0,.12);direction:rtl;max-width:260px}
.tooltip strong{display:block;font-size:15px}
details{margin-top:8px}summary{cursor:pointer;color:var(--ink-2)}
footer{color:var(--ink-2);font-size:13px;text-align:center;padding:8px 0 24px}
@media (max-width:600px){main{padding:12px}.tile-value{font-size:20px}
.tick{font-size:22px}.end-label{font-size:24px}}
"""

SCRIPT = """
(function(){
function place(tip, chart, x, y){
  var box = chart.getBoundingClientRect();
  var left = Math.min(Math.max(8, x - box.left + 12), box.width - tip.offsetWidth - 8);
  tip.style.left = left + 'px'; tip.style.top = Math.max(0, y - box.top - tip.offsetHeight - 12) + 'px';
}
document.querySelectorAll('[data-chart="profit"]').forEach(function(chart){
  var svg = chart.querySelector('svg'), tip = chart.querySelector('.tooltip');
  var data = JSON.parse(chart.querySelector('.chart-data').textContent);
  var cross = svg.querySelector('.crosshair'), dot = svg.querySelector('.focus-dot'), index = data.length - 1;
  function show(i, cx, cy){
    index = Math.max(0, Math.min(data.length - 1, i)); var d = data[index];
    cross.setAttribute('x1', d.x); cross.setAttribute('x2', d.x); cross.setAttribute('visibility', 'visible');
    dot.setAttribute('cx', d.x); dot.setAttribute('cy', d.y); dot.setAttribute('visibility', 'visible');
    tip.textContent = ''; var strong = document.createElement('strong');
    strong.textContent = (d.v >= 0 ? '+' : '') + d.v.toFixed(2) + ' وحدة';
    var line = document.createElement('div'); line.textContent = d.at + ' · ' + (d.won ? '✅ ' : '❌ ') + d.label;
    var match = document.createElement('div'); match.textContent = d.match;
    tip.append(strong, line, match); tip.hidden = false;
    var box = svg.getBoundingClientRect(), scale = box.width / svg.viewBox.baseVal.width;
    place(tip, chart, cx !== undefined ? cx : box.left + d.x * scale, cy !== undefined ? cy : box.top + d.y * scale);
  }
  function hide(){ tip.hidden = true; cross.setAttribute('visibility','hidden'); dot.setAttribute('visibility','hidden'); }
  svg.addEventListener('pointermove', function(e){
    var box = svg.getBoundingClientRect(), x = (e.clientX - box.left) * svg.viewBox.baseVal.width / box.width, best = 0;
    data.forEach(function(d, i){ if (Math.abs(d.x - x) < Math.abs(data[best].x - x)) best = i; });
    show(best, e.clientX, e.clientY);
  });
  svg.addEventListener('pointerleave', hide); svg.addEventListener('blur', hide);
  svg.addEventListener('focus', function(){ show(index); });
  svg.addEventListener('keydown', function(e){
    if (e.key === 'ArrowLeft') { show(index - 1); e.preventDefault(); }
    if (e.key === 'ArrowRight') { show(index + 1); e.preventDefault(); }
  });
});
document.querySelectorAll('[data-chart="bars"]').forEach(function(chart){
  var tip = chart.querySelector('.tooltip');
  chart.querySelectorAll('[data-tip]').forEach(function(mark){
    function show(x, y){ tip.textContent = mark.getAttribute('data-tip'); tip.hidden = false; place(tip, chart, x, y); }
    mark.addEventListener('pointermove', function(e){ show(e.clientX, e.clientY); });
    mark.addEventListener('focus', function(){ var b = mark.getBoundingClientRect(); show(b.left + b.width / 2, b.top); });
    mark.addEventListener('pointerleave', function(){ tip.hidden = true; });
    mark.addEventListener('blur', function(){ tip.hidden = true; });
  });
});
})();
"""


def _link(key: str, days: int) -> str:
    params = {"days": str(days)}
    if key:
        params["key"] = key
    return "?" + urlencode(params)


def _selection(market: str, selection: str) -> str:
    if market == "1X2":
        return {"home": "فوز صاحب الأرض", "draw": "تعادل", "away": "فوز الضيف"}.get(selection, selection)
    if market.startswith("OU"):
        return f"{'أكثر' if selection == 'over' else 'أقل'} من {market[2:]} هدف"
    if market == "BTTS":
        return "الفريقان يسجلان" if selection == "yes" else "لا يسجل الفريقان معاً"
    return f"{market} {selection}"


def render(data: dict, key: str = "") -> str:
    days = data["days"] or 0
    period = next((label for d, label in PERIODS if d == days), f"{days} يوماً")
    filters = "".join(f'<a href="{escape(_link(key, d))}"' + (' aria-current="page"' if d == days else "")
                      + f">{escape(label)}</a>" for d, label in PERIODS)
    rec = data["record"]
    lo, hi = rec["hit_ci"]
    tiles = "".join([
        _tile("الاختيارات المحسومة", str(rec["settled"]), f"من {rec['total']} · بانتظار {rec['pending']}"),
        _tile("نسبة الفوز", _pct(rec["hit_rate"]), f"نطاق الثقة {lo:.0%}–{hi:.0%}" if rec["settled"] else ""),
        _tile("الربح (وحدات)", _units(rec["profit"]), f"على {rec['priced']} رهان مسعّر", _tone(rec["profit"])),
        _tile("العائد ROI", _pct(rec["roi"], True), "", _tone(rec["roi"])),
        _tile("التفوق على الإغلاق CLV", _pct(rec["avg_clv"], True),
              f"موجب في {_pct(rec['clv_positive'])} من {rec['clv_n']}" if rec["clv_n"] else "", _tone(rec["avg_clv"])),
    ])
    warn = ("" if rec["reliable"] else
            f'<p class="note">⚠️ العينة ({rec["settled"]} محسوم) أصغر من {TR.MIN_RELIABLE_SAMPLE}؛ '
            "الأرقام تصبح ذات معنى بعد 100+ اختيار محسوم.</p>")

    def block_rows(blocks: dict) -> list[list[str]]:
        rows = []
        for name, b in sorted(blocks.items(), key=lambda kv: kv[1]["total"], reverse=True):
            rows.append([escape(name), str(b["total"]), str(b["settled"]), _pct(b["hit_rate"]), _units(b["profit"]),
                         _pct(b["roi"], True), _pct(b["avg_clv"], True)])
        return rows

    headers = ["", "الاختيارات", "محسوم", "فوز", "الربح", "ROI", "CLV"]
    recent_rows = []
    for row in rec["recent"]:
        score = f"{row['score'][0]}-{row['score'][1]}" if row["score"] else ""
        recent_rows.append([STATUS_TEXT.get(row["status"], escape(row["status"])), escape(row["match"]), escape(score),
                            escape(row["label"]), f"{row['price']:.2f}" if row["price"] else "—",
                            _pct(row["clv"], True)])
    st = data["steam"]
    slo, shi = st["hit_ci"]
    steam_tiles = "".join([
        _tile("التنبيهات", str(st["total"]), f"محسوم {st['settled']} · بانتظار {st['pending']}"),
        _tile("فاز الاختيار", _pct(st["hit_rate"]),
              f"السعر توقع {_pct(st['expected'])} · نطاق {slo:.0%}–{shi:.0%}" if st["settled"] else ""),
        _tile("استمر السعر بالنزول", _pct(st["continued"]),
              f"ثبت أو استمر {_pct(st['held'])}" if st["closing_n"] else ""),
        _tile("CLV السعر المتأخر", _pct(st["lag_clv"], True),
              f"على {st['lag_n']} تنبيه" if st["lag_n"] else "", _tone(st["lag_clv"])),
    ])
    steam_rows = []
    for a in st["recent"]:
        steam_rows.append([STATUS_TEXT.get(a["status"], escape(a["status"])), escape(a["match"]),
                           escape(_selection(a["market"], a["selection"])) + " " + "🔥" * a["level"],
                           f"{a['price_before']:.2f} ← {a['price_now']:.2f}",
                           f"{a['prob_before']:.0%} ← {a['prob_now']:.0%}",
                           f"{escape(a['best_book'] or '')} {a['best_price']:.2f}" if a["best_price"] else "—",
                           _pct(a["closing_probability"])])
    acc = data["accuracy"]

    def loss_row(name: str, block: dict | None, enabled: bool | None) -> list[str]:
        if not block or not block.get("n"):
            return [escape(name), "—", "—", "—", "—", "—"]
        market = block.get("market")
        return [escape(name), f"{block['raw']:.4f}", f"{block['calibrated']:.4f}",
                "✅ مفعّل" if enabled else "⏸️ غير مفعّل", f"{market:.4f}" if market is not None else "—",
                str(block["n"])]

    accuracy_rows = [loss_row("نتيجة المباراة 1X2", acc["one_x_two"], acc["enabled"].get("1X2")),
                     loss_row("أكثر/أقل 2.5", acc["over_under"], acc["enabled"].get("OU2.5"))]
    if not any(r[1] != "—" for r in accuracy_rows):
        accuracy_rows = []
    bin_rows = [[str(i + 1), f"{cal:.0%}", f"{raw:.0%}", f"{actual:.0%}", str(int(count))]
                for i, (cal, raw, actual, count) in enumerate(acc["home_bins"])]
    quota_rows = []
    for quota in data.get("quotas") or []:
        current = quota.get("current_month", False)
        quota_rows.append([
            escape(quota.get("provider", "—")),
            escape(quota.get("month", "—")),
            f'{quota["used"]:,} / {quota["limit"]:,}',
            f'{quota["remaining"]:,}' if current and quota.get("remaining") is not None else "غير متاح",
            escape((quota.get("updated_at") or "—")[:16].replace("T", " ")),
            "🟢 الشهر الحالي" if current else "⚠️ سجل شهر سابق",
        ])
    source_rows = [[
        escape(src["name"]),
        ("🔴 آخر تحديث فشل" if src.get("has_error") else
         "🟢 نجاح مسجل" if src.get("last_success_at") else "⚪ لا يوجد نجاح مسجل"),
        str(src.get("successes", 0)),
        str(src.get("failures", 0)),
        escape((src["last_success_at"] or "—")[:16].replace("T", " ")),
        _pct(src["reliability"]) if src["reliability"] is not None else "—",
    ] for src in data["sources"]]
    curve_rows = [[escape((p["at"] or "")[:10]), escape(p["match"]), escape(p["label"]),
                   "✅" if p["won"] else "❌", f"{p['profit']:+.2f}"] for p in data["curve"]]
    cov = data.get("coverage") or {}
    coverage_tiles = "".join([
        _tile("مباريات مخزنة", f"{cov.get('matches', 0):,}", f"{cov.get('leagues', 0)} دوري · "
              f"{cov.get('teams', 0)} فريق"),
        _tile("بإحصاء الركنيات", f"{cov.get('with_corners', 0):,}",
              f"{cov.get('with_corners', 0) / max(1, cov.get('matches', 1)):.0%} من المخزن"),
        _tile("بنتيجة الشوط الأول", f"{cov.get('with_halves', 0):,}",
              f"{cov.get('with_halves', 0) / max(1, cov.get('matches', 1)):.0%} من المخزن"),
        _tile("أسعار محفوظة", f"{cov.get('prices', 0):,}", "كل تغيّر سعر يُخزَّن"),
    ])
    pattern_rows = [[escape(p["team"]), escape(p["label"] + (f" ({p['detail']})" if p["detail"] else "")),
                     f"{p['hits']}/{p['matches']}", f"{p['rate']:.0%}", f"{p['base_rate']:.0%}",
                     f"{p['lift']:.1f}×", _p_value(p["p_value"]), escape(p["league"])]
                    for p in (data.get("patterns") or [])]
    generated = escape(data["generated_at"][:16].replace("T", " "))
    return f"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="600"><meta name="robots" content="noindex,nofollow">
<title>أداء Football Hunter</title><style>{STYLE}</style></head>
<body><main>
<header><h1>📊 أداء Football Hunter</h1>
<p class="sub">آخر تحديث {generated} UTC · النموذج {escape(data['model_version'])} · الفترة: {escape(period)} · تتحدث الصفحة كل 10 دقائق</p>
<nav class="filters" aria-label="الفترة">{filters}</nav></header>

<section><h2>📒 سجل الاختيارات</h2>
<p class="note">كل اختيار يُحفظ لحظة نشره بسعره ولا يُعدَّل، ثم يُحسم تلقائياً بعد المباراة. الحساب بوحدة رهان ثابتة.</p>
<div class="tiles">{tiles}</div>{warn}
<h3>الربح التراكمي (وحدات)</h3>{profit_chart(data["curve"])}
<details><summary>عرض الأرقام كجدول</summary>{_table(["التاريخ", "المباراة", "الاختيار", "النتيجة", "الربح التراكمي"], curve_rows, "لا توجد اختيارات محسومة بسعر بعد.")}</details>
<h3>حسب السوق</h3>{_table(headers, block_rows(rec["by_market"]), "لا توجد اختيارات بعد.")}
<h3>حسب المستوى</h3>{_table(headers, block_rows(rec["by_tier"]), "لا توجد اختيارات بعد.")}
<h3>آخر الاختيارات</h3>{_table(["الحالة", "المباراة", "النتيجة", "الاختيار", "السعر", "CLV"], recent_rows, "لا توجد اختيارات بعد.")}
</section>

<section><h2>🔥 تنبيهات حركة السعر المفاجئة</h2>
<p class="note">نزول مفاجئ في سعر شركة حادة مثل Pinnacle. يُقيَّم كل تنبيه بعد المباراة: هل استمر السعر بالنزول، وهل فاز الاختيار بقدر ما قال السعر الجديد.</p>
<div class="tiles">{steam_tiles}</div>
{_table(["الحالة", "المباراة", "الاختيار", "السعر", "الاحتمال", "شركة لم تلحق", "احتمال الإغلاق"], steam_rows, "لا توجد تنبيهات مسجلة في هذه الفترة.")}
</section>

<section><h2>🎯 دقة نموذج الأهداف</h2>
<p class="note">اختبار للأمام فقط على {acc['matches']} مباراة مخزنة ({acc['with_shots']} منها بإحصاء التسديدات على المرمى) و{acc['samples']} توقعاً مختبراً. الرقم = متوسط الخطأ اللوغاريتمي، الأقل أفضل.</p>
{_table(["السوق", "قبل التصحيح", "بعد التصحيح", "التصحيح", "سعر الإغلاق", "مباريات الاختبار"], accuracy_rows, "لا توجد بيانات كافية بعد.")}
<h3>المعايرة: عندما يقول النموذج إن صاحب الأرض سيفوز بنسبة…</h3>{calibration_chart(acc["home_bins"])}
<details><summary>عرض الأرقام كجدول</summary>{_table(["المجموعة", "توقع النموذج", "قبل التصحيح", "حصل فعلاً", "المباريات"], bin_rows, "لا توجد بيانات.")}</details>
</section>

<section><h2>🌍 أنماط مثبتة إحصائياً</h2>
<p class="note">ميول تجاوزت معدل دوريها نفسه باختبار ذي الحدين الدقيق (احتمال صدفة ≤ 1%) وعلى 12 مباراة على الأقل. نمط صمد في الماضي، وليس وعداً بالمباراة القادمة.</p>
{_table(["الفريق", "النمط", "الحالات", "معدله", "معدل الدوري", "الفارق", "احتمال الصدفة", "المنافسة"], pattern_rows, "لا توجد أنماط تتجاوز الصدفة حالياً — وهذه نتيجة صحيحة، لا عطل.")}
</section>

<section><h2>🗄️ تغطية البيانات</h2>
<p class="note">كل ما تقرؤه أعلاه مبني على هذه البيانات المخزنة. الدوريات الأوروبية تحمل إحصاءات كاملة؛ الدوريات العالمية الإضافية تحمل النتائج وأسعار الإغلاق.</p>
<div class="tiles">{coverage_tiles}</div>
</section>

<section><h2>📡 حصص واجهات API</h2>
<p class="note">الأرقام من عدّاد الاستخدام المحلي المحفوظ، وليست قراءة مباشرة من حساب المزوّد. قد تختلف عن الاستهلاك على أجهزة أخرى تستخدم المفتاح نفسه.</p>
{_table(["المزوّد", "الشهر", "المستخدم / الحد", "المتبقي", "آخر حفظ (UTC)", "الحالة"], quota_rows, "لا يوجد سجل حصة محلي متاح حالياً.")}
</section>

<section><h2>🩺 مصادر البيانات</h2>
{_table(["المصدر", "الحالة", "نجاحات", "إخفاقات", "آخر نجاح (UTC)", "الموثوقية"], source_rows, "لا توجد مصادر مسجلة بعد.")}
</section>
<footer>سجل شفاف للتقييم وليس وعداً بأرباح. البوت لا ينفذ رهانات، والقمار ينطوي على مخاطر خسارة المال.</footer>
</main><script>{SCRIPT}</script></body></html>"""
