from fastapi.testclient import TestClient

from football_hunter.bridge import app


def test_mobile_app_shell_and_pwa_assets_are_served():
    client = TestClient(app)

    page = client.get("/app")
    assert page.status_code == 200
    assert "MO FOOTBALL ANALYZER" in page.text
    assert "BRIDGE_API_TOKEN" in page.text
    assert "Authorization" in page.text
    assert page.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in page.headers["content-security-policy"]

    manifest = client.get("/app/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.json()["display"] == "standalone"
    assert manifest.json()["start_url"] == "/app"

    worker = client.get("/app/sw.js")
    assert worker.status_code == 200
    assert "Service-Worker-Allowed" in worker.headers
    assert "bridge/" in worker.text


def test_mobile_app_does_not_expose_bridge_data_without_token(monkeypatch):
    monkeypatch.delenv("BRIDGE_API_TOKEN", raising=False)
    client = TestClient(app)
    assert client.get("/bridge/v1/status").status_code == 503


def test_health_probe_needs_no_token_and_exposes_nothing(monkeypatch):
    monkeypatch.delenv("BRIDGE_API_TOKEN", raising=False)
    r = TestClient(app).get("/bridge/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
