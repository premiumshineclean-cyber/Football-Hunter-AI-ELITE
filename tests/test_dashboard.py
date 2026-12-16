from fastapi.testclient import TestClient

from football_hunter.dashboard import app


def test_dashboard_requires_token(monkeypatch):
    monkeypatch.setenv("DASHBOARD_TOKEN", "secret")
    c = TestClient(app)
    assert c.get("/health").status_code == 200
    assert c.get("/api/summary").status_code == 401
    assert c.get("/api/summary?token=bad").status_code == 401
    r = c.get("/api/summary?token=secret")
    assert r.status_code == 200 and r.json()["upcoming"] == []
    assert "Football Hunter" in c.get("/?token=secret").text
