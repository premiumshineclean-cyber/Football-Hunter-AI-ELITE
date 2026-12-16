"""Read-only monitoring dashboard. Protected by DASHBOARD_TOKEN (bearer or ?token=)."""
import os
import secrets
from datetime import datetime, timedelta, timezone
from html import escape

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func

from football_hunter import MODEL_VERSION
from football_hunter import service as S
from football_hunter.analytics import metrics as X
from football_hunter.db import models as D
from football_hunter.db.session import session_scope

app = FastAPI(title="Football Hunter Dashboard", docs_url=None, redoc_url=None)


def auth(request: Request):
    token = os.getenv("DASHBOARD_TOKEN", "")
    given = request.query_params.get("token") or request.headers.get("authorization", "").removeprefix("Bearer ")
    if not token or not secrets.compare_digest(given, token):
        raise HTTPException(401, "unauthorized")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/summary", dependencies=[Depends(auth)])
def summary():
    now = datetime.now(timezone.utc)
    with session_scope() as s:
        fx = S.fixtures_between(s, now, now + timedelta(days=2))
        settled = s.query(D.Prediction.market, D.Prediction.probability, D.Prediction.outcome) \
            .filter(D.Prediction.outcome.is_not(None)).all()
        by_market: dict = {}
        for m, p, o in settled:
            by_market.setdefault(m, []).append((p, o))
        return {
            "model_version": MODEL_VERSION,
            "upcoming": [{"id": f.id, "kickoff": f.kickoff.isoformat(), "match": f"{f.home_team.name} - {f.away_team.name}",
                          "league": f.league.name if f.league else None} for f in fx],
            "accuracy_by_market": {m: {"n": len(v), "brier": X.brier(*zip(*v)), "log_loss": X.log_loss(*zip(*v)),
                                       "accuracy": X.accuracy(*zip(*v)),
                                       "calibration": X.calibration([a for a, _ in v], [b for _, b in v], 5)}
                                   for m, v in by_market.items()},
            "sources": [{"name": d.name, "reliability": d.reliability, "ok": d.successes, "fail": d.failures,
                         "last_success": d.last_success_at.isoformat() if d.last_success_at else None,
                         "last_error": d.last_error} for d in s.query(D.DataSource)],
            "tickets_generated": s.query(func.count(D.GeneratedTicket.id)).scalar(),
        }


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(auth)])
def index(request: Request):
    d = summary()
    rows = "".join(f"<tr><td>{f['id']}</td><td>{escape(f['kickoff'][:16])}</td><td>{escape(f['match'])}</td>"
                   f"<td>{escape(f['league'] or '')}</td></tr>" for f in d["upcoming"]) or "<tr><td colspan=4>No data</td></tr>"
    acc = "".join(f"<tr><td>{escape(m)}</td><td>{v['n']}</td><td>{v['brier']:.3f}</td><td>{v['log_loss']:.3f}</td>"
                  f"<td>{v['accuracy']:.0%}</td></tr>" for m, v in d["accuracy_by_market"].items()) or "<tr><td colspan=5>No settled predictions</td></tr>"
    src = "".join(f"<tr><td>{escape(x['name'])}</td><td>{x['reliability']:.0%}</td><td>{x['ok']}/{x['fail']}</td>"
                  f"<td>{escape(x['last_error'] or '')}</td></tr>" for x in d["sources"]) or "<tr><td colspan=4>No sources</td></tr>"
    return f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Football Hunter</title><style>body{{font-family:system-ui;margin:1rem;background:#0f172a;color:#e2e8f0}}
table{{border-collapse:collapse;width:100%;margin-bottom:1.5rem}}td,th{{padding:.4rem;border-bottom:1px solid #334155;text-align:left}}
h2{{color:#38bdf8}}</style><h1>⚽ Football Hunter — {escape(d['model_version'])}</h1>
<h2>Upcoming</h2><table><tr><th>ID<th>Kickoff (UTC)<th>Match<th>League</tr>{rows}</table>
<h2>Model accuracy by market</h2><table><tr><th>Market<th>N<th>Brier<th>LogLoss<th>Acc</tr>{acc}</table>
<h2>Data sources</h2><table><tr><th>Source<th>Reliability<th>OK/Fail<th>Last error</tr>{src}</table>
<p>Statistical estimates only. No guaranteed outcomes.</p>"""
