import asyncio
import os
import base64
import secrets
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi import Request, BackgroundTasks, FastAPI, Form, Response, status
from fastapi.middleware.gzip import GZipMiddleware
from core.database import get_sites,count_sites,add_site_db,get_site,get_chart_series,get_scan_history,SITE_DETAILS_MAX_SCANS,delete_site,toggle_site_active,check_mysql_connection,check_mongo_connection, toggle_site_pin, max_active_scan_links
from core.scan_runner import scan_one_site
from core.scan_status import start_scan, get_scan_status
from starlette.responses import RedirectResponse, JSONResponse
from urllib.parse import quote, urlparse
from web.errors import get_user_message, get_scan_message
from core.security import get_normalized_url

max_total_scan_links = 50
HISTORY_PAGE_SIZE = 30
app = FastAPI()
app.add_middleware(GZipMiddleware, minimum_size=1000)

@app.middleware("http")
async def block_cross_site_posts(request: Request, call_next):
    if request.method == "POST":
        origin = request.headers.get("origin")
        if origin and urlparse(origin).netloc != request.headers.get("host"):
            return Response("Cross-site request blocked", status_code=403)
    return await call_next(request)
# Password for the whole site. Enabled when BASIC_AUTH_PASSWORD is set (in .env);
# without it (tests, local development) the site stays open.
BASIC_AUTH_USER = os.getenv("BASIC_AUTH_USER", "admin")
BASIC_AUTH_PASSWORD = os.getenv("BASIC_AUTH_PASSWORD")

if os.getenv("AUTH_REQUIRED") == "1" and not BASIC_AUTH_PASSWORD:
    raise RuntimeError("Set BASIC_AUTH_PASSWORD in .env")

PUBLIC_PATHS = {"/healthz"}


def _credentials_ok(header: str) -> bool:
    if not header.startswith("Basic "):
        return False
    try:
        user, _, password = base64.b64decode(header[6:]).decode().partition(":")
    except Exception:
        return False
    user_ok = secrets.compare_digest(user.encode(), BASIC_AUTH_USER.encode())
    password_ok = secrets.compare_digest(password.encode(), BASIC_AUTH_PASSWORD.encode())
    return user_ok and password_ok


@app.middleware("http")
async def require_password(request: Request, call_next):
    if not BASIC_AUTH_PASSWORD or request.url.path in PUBLIC_PATHS:
        return await call_next(request)
    if _credentials_ok(request.headers.get("Authorization", "")):
        return await call_next(request)
    return Response("Authentication required", status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Website Analyzer"'})

STATIC_DIR = "web/static"
STATIC_MAX_AGE_SECONDS = 365 * 24 * 3600


def static_url(path):
    """URL of a static file with a version taken from its modification time and size.

    The version changes whenever the file changes, so browsers can cache it for a long time
    and still pick up a new version right away.
    """
    try:
        st = os.stat(os.path.join(STATIC_DIR, path))
        return f"/static/{path}?v={st.st_mtime_ns:x}{st.st_size:x}"
    except OSError:
        return f"/static/{path}"


class CachedStaticFiles(StaticFiles):
    """Versioned requests (?v=...) are cached by the browser; the rest are revalidated as before."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304) and b"v=" in scope.get("query_string", b""):
            response.headers["Cache-Control"] = f"public, max-age={STATIC_MAX_AGE_SECONDS}, immutable"
        return response


templates = Jinja2Templates(directory="web/templates")
templates.env.globals["static_url"] = static_url
templates.env.globals["scan_message"] = get_scan_message
app.mount("/static", CachedStaticFiles(directory=STATIC_DIR), name="static")
@app.get("/")
async def root(request: Request):
    result = await asyncio.to_thread(get_sites)
    if result["success"] is True:
        return templates.TemplateResponse(request=request,context={"request": request, "sites": result["result"], "error": None}
                                          ,name="index.html")
    else:
        return templates.TemplateResponse(request=request,context={"request": request, "sites": [],"error": get_user_message(result["error"])},
                                          name="index.html")

@app.get("/add-site")
async def add_site(request: Request):
    return templates.TemplateResponse(request=request, name="add_site.html",
                                      context={"request": request, "error": None})


@app.post("/add-site")
async def add_site_post(request: Request,background_tasks: BackgroundTasks,url: str = Form()):
    dict_url = await asyncio.to_thread(get_normalized_url, url)
    if dict_url["error"] is not None:
        error_message = dict_url["error"]
        return templates.TemplateResponse(request=request, name="add_site.html",
                                          context={"request": request, "error": get_user_message(error_message)})
    # get_normalized_url has already checked the host with is_safe_host
    checked_url = dict_url["url"]

    counts = await asyncio.to_thread(count_sites)
    if counts["total"] >= max_total_scan_links:
        return templates.TemplateResponse(request=request, name="add_site.html",
                                          context={"request": request, "error": get_user_message("total_links_reached")})
    if counts["active"] >= max_active_scan_links:
        return templates.TemplateResponse(request=request, name="add_site.html",
                                          context={"request": request, "error": get_user_message("total_active_links_reached")})
    result = await asyncio.to_thread(add_site_db, checked_url)
    if result["success"] is True:
        site_id = result["last_id"]
        background_tasks.add_task(scan_one_site, checked_url, site_id, start_scan(site_id))
        return RedirectResponse(url=f"/?scanning={site_id}&url={quote(checked_url)}", status_code=303)
    else:

        return templates.TemplateResponse(request=request, name="add_site.html",
                                          context={"request": request, "error": get_user_message(result["error"])})

@app.get("/site/{site_id}")
async def site_detail(request: Request, site_id: int):
    site_result, chart_result, history_result = await asyncio.gather(
        asyncio.to_thread(get_site, site_id),
        asyncio.to_thread(get_chart_series, site_id),
        asyncio.to_thread(get_scan_history, site_id, 0, HISTORY_PAGE_SIZE),
    )
    error = next((r["error"] for r in (site_result, chart_result, history_result) if r["success"] is not True), None)
    if error is not None:
        return templates.TemplateResponse(request=request, name="site_detail.html",
                                          context={"request": request, "site": None, "error": get_user_message(error),
                                                   "scans": [], "chart_scans": [], "total_scans": 0})

    chart_scans = chart_result["scans"]   # up to SITE_DETAILS_MAX_SCANS, newest first
    return templates.TemplateResponse(request=request, name="site_detail.html",
                                      context={"request": request, "site": site_result["site"], "error": None,
                                               "scans": history_result["scans"],   # first page of the history
                                               "total_scans": len(chart_scans),
                                               "chart_scans": list(reversed(chart_scans)),
                                               "links_unavailable": history_result["links_unavailable"]})

@app.get("/site/{site_id}/history")
async def site_history(request: Request, site_id: int):
    """Scans after the first HISTORY_PAGE_SIZE, for the "Show older scans" frame on the site page."""
    result = await asyncio.to_thread(get_scan_history, site_id, HISTORY_PAGE_SIZE,
                                     SITE_DETAILS_MAX_SCANS - HISTORY_PAGE_SIZE)
    scans = result["scans"] if result["success"] is True else []
    return templates.TemplateResponse(request=request, name="site_history.html",
                                      context={"request": request, "scans": scans})

@app.get("/site/{site_id}/scan-status")
async def scan_status(site_id: int):
    """Progress of a scan started by "Add site", polled by the scan overlay. Small and never cached."""
    result = get_scan_status(site_id)
    if result.get("error"):
        result["message"] = get_user_message(result["error"])
    return JSONResponse(result, headers={"Cache-Control": "no-store"})

@app.post("/site/{site_id}/delete")
async def delete_site_route(request: Request, site_id: int):
    result = await asyncio.to_thread(delete_site, site_id)
    if result["success"] is True:
        return RedirectResponse(url="/", status_code=303)
    else:
        old_result = await asyncio.to_thread(get_sites)
        return templates.TemplateResponse(request=request,name="index.html",context={"request": request,"sites": old_result["result"], "error": get_user_message(result["error"])})

@app.post("/site/{site_id}/toggle")
async def toggle_site(request: Request, site_id: int):
    result = await asyncio.to_thread(toggle_site_active, site_id)
    if result["success"] is True:
        return RedirectResponse(url="/", status_code=303)
    else:
        old_result = await asyncio.to_thread(get_sites)
        return templates.TemplateResponse(request=request,name="index.html",context={"request": request,"sites": old_result["result"], "error": get_user_message(result["error"])})

@app.get("/healthz")
async def health(response: Response):
    mysql_ok, mongo_ok = await asyncio.gather(
        asyncio.to_thread(check_mysql_connection),
        asyncio.to_thread(check_mongo_connection)
    )
    result = {
        "status": "up",
        "components": {
            "mysql": "ok" if mysql_ok else "down",
            "mongo": "ok" if mongo_ok else "down",
        }
    }


    if not mysql_ok or not mongo_ok:
        result["status"] = "down"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return result

@app.post("/site/{site_id}/pin")
async def pin_site(request: Request, site_id: int):
    result = await asyncio.to_thread(toggle_site_pin, site_id)
    if result["success"] is True:
        return RedirectResponse(url="/", status_code=303)
    else:
        old_result = await asyncio.to_thread(get_sites)
        return templates.TemplateResponse(
            request=request, name="index.html",
            context={"request": request, "sites": old_result["result"], "error": get_user_message(result["error"])}
        )