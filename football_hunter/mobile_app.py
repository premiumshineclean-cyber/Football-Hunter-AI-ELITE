"""Mobile-first Arabic PWA for Football Hunter, served by the authenticated bridge.

The page itself is static (football_hunter/static/mobile_app.html) and holds no data: every number is
fetched from /bridge/v1/* and /football/v1/* with the BRIDGE_API_TOKEN bearer token.
"""

from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, JSONResponse, Response

router = APIRouter()

STATIC = Path(__file__).resolve().parent / "static"
SHELL_VERSION = "mo-football-shell-v3"
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "connect-src 'self'; worker-src 'self'; manifest-src 'self'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
}
ICON = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Cdefs%3E"
    "%3ClinearGradient id='g' x1='0' y1='0' x2='1' y2='1'%3E%3Cstop offset='0' stop-color='%233ee0c8'/%3E"
    "%3Cstop offset='1' stop-color='%232b8fd6'/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width='100' height='100' "
    "rx='22' fill='url(%23g)'/%3E%3Ctext x='50' y='68' text-anchor='middle' font-size='60' font-family='Arial' "
    "font-weight='bold' fill='%23060d18'%3EM%3C/text%3E%3C/svg%3E"
)


@lru_cache(maxsize=1)
def app_html() -> str:
    return (STATIC / "mobile_app.html").read_text(encoding="utf-8")


@router.get("/app", response_class=HTMLResponse, include_in_schema=False)
def app_page():
    return HTMLResponse(app_html(), headers=PAGE_HEADERS)


@router.get("/app/manifest.webmanifest", include_in_schema=False)
def manifest():
    return JSONResponse(
        {
            "name": "MO Football Analyzer",
            "short_name": "MO Football",
            "description": "لوحة تحليل Football Hunter AI ELITE",
            "start_url": "/app",
            "scope": "/",
            "display": "standalone",
            "background_color": "#060d18",
            "theme_color": "#060d18",
            "lang": "ar",
            "dir": "rtl",
            "icons": [
                {"src": ICON, "sizes": "any", "type": "image/svg+xml", "purpose": "any"}
            ],
        }
    )


@router.get("/app/sw.js", include_in_schema=False)
def service_worker():
    # Only the app shell is cached; authenticated data (/bridge/, /football/) always goes to the network.
    js = (
        f"const CACHE='{SHELL_VERSION}';"
        "self.addEventListener('install',e=>{self.skipWaiting();e.waitUntil(caches.open(CACHE).then(c=>c.addAll(['/app','/app/manifest.webmanifest'])));});"
        "self.addEventListener('activate',e=>e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));"
        "self.addEventListener('fetch',e=>{const u=new URL(e.request.url);"
        "if(u.origin!==location.origin||e.request.method!=='GET'||u.pathname.startsWith('/bridge/')||u.pathname.startsWith('/football/'))return;"
        "if(!u.pathname.startsWith('/app'))return;"
        "e.respondWith(fetch(e.request).then(r=>{if(r.ok){const copy=r.clone();caches.open(CACHE).then(c=>c.put(e.request,copy));}return r;})"
        ".catch(()=>caches.match(e.request)));});"
    )
    return Response(
        js,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )
