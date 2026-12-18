import aiohttp
import asyncio
import time
from bs4 import BeautifulSoup
from core.config import HEADERS
from core.security import HostSafetyCache
from urllib.parse import urljoin
from core.http_utils import read_limited

MAX_REDIRECTS = 5
PAGE_TIMEOUT_SECONDS = 10
REDIRECT_STATUSES = (301, 302, 303, 307, 308)


async def fetch_page(url, host_cache=None):
    """Download a page once, following redirects manually (every hop is checked for SSRF).

    The result is shared by check_status and the links check, so the site's page is
    requested and parsed only once per scan.
    """
    page = {
        "url": url,             # final URL after redirects
        "status": None,         # HTTP status of the final response
        "duration_ms": None,    # time until the final response headers arrived
        "is_html": False,
        "soup": None,           # parsed HTML (only for text/html)
        "error": None,
    }
    host_cache = host_cache or HostSafetyCache()
    try:
        timeout = aiohttp.ClientTimeout(total=PAGE_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout, headers=HEADERS) as session:
            start = time.time()

            current_url = url
            for _ in range(MAX_REDIRECTS):
                if not await host_cache.is_safe(current_url):
                    page["error"] = "unsafe_url"
                    return page

                async with session.get(current_url, allow_redirects=False) as response:
                    if response.status in REDIRECT_STATUSES:
                        current_url = urljoin(current_url, response.headers.get('Location', ''))
                        continue

                    page["url"] = current_url
                    page["status"] = response.status
                    page["duration_ms"] = round((time.time() - start) * 1000)

                    content_type = response.headers.get('Content-Type', '')
                    if 'text/html' not in content_type:
                        return page

                    content_bytes = await read_limited(response)
                    html_content = content_bytes.decode('utf-8', errors='ignore')
                    page["is_html"] = True
                    # lxml is several times faster than html.parser; parsing a large page (up to 5 MB)
                    # still takes a while, so it runs in a thread to keep the web server responsive.
                    page["soup"] = await asyncio.to_thread(BeautifulSoup, html_content, 'lxml')
                    return page

            page["error"] = "too_many_redirects"
            return page

    except (aiohttp.InvalidURL, ValueError):
        page["error"] = "invalid_url"
    except aiohttp.ClientConnectorError:
        page["error"] = "connection_failed"
    except asyncio.TimeoutError:
        page["error"] = "timeout"
    except aiohttp.ClientError:
        page["error"] = "client_error"
    return page


def status_from_page(page):
    access = {
        "title": None,
        "description": None,
        "duration_ms": None,
        "status_code": None,
        "error": page["error"]
    }
    if page["error"] is not None:
        return access

    access["status_code"] = page["status"]
    access["duration_ms"] = page["duration_ms"]

    if not page["is_html"]:
        access["title"] = "Not HTML"
        return access

    soup = page["soup"]
    meta_data = soup.find('meta', attrs={'name': 'description'})
    access["title"] = soup.title.text.strip() if soup.title else None
    access["description"] = meta_data.get('content') if meta_data else None
    return access


async def check_status(url, host_cache=None):
    return status_from_page(await fetch_page(url, host_cache))
