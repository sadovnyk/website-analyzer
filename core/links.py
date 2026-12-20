import aiohttp
import asyncio
from urllib.parse import urljoin, urlparse
from core.config import HEADERS
from core.network import fetch_page
from core.security import HostSafetyCache

MAX_LINKS_TO_CHECK = 200
MAX_CONCURRENT_LINK_CHECKS = 20


def links_from_page(page):
    access = {
        "links": None,
        "error": page["error"],
        "status": None
    }
    if page["error"] is not None:
        return access

    access["status"] = page["status"]
    if page["status"] != 200:
        return access

    if not page["is_html"]:
        access["links"] = set()
        return access

    access["links"] = {str(tag['href']).strip() for tag in page["soup"].find_all('a', href=True)}
    return access


async def extract_links(base_url, host_cache=None):
    return links_from_page(await fetch_page(base_url, host_cache))


async def check_link(session, url, semaphore, host_cache=None):
    access = {
        "url": url,
        "status": None,
        "error": None
    }
    host_cache = host_cache or HostSafetyCache()
    async with semaphore:
        try:
            current_url = url
            for _ in range(3):
                if not await host_cache.is_safe(current_url):
                    access["error"] = "unsafe_url"
                    return access
                async with session.head(current_url, timeout=aiohttp.ClientTimeout(total=3), allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        current_url = urljoin(current_url, response.headers.get('Location', ''))
                        continue

                    if response.status in (403, 405, 501):  # server may not support HEAD
                        async with session.get(current_url, timeout=aiohttp.ClientTimeout(total=5), allow_redirects=False) as get_response:
                            access["status"] = get_response.status
                            return access

                    access["status"] = response.status
                    return access

            access["error"] = "too_many_redirects"
            return access
        except aiohttp.ClientConnectorError:
            access["error"] = "connection_failed"
            return access
        except asyncio.TimeoutError:
            access["error"] = "timeout"
            return access
        except aiohttp.ClientError:
            access["error"] = "client_error"
            return access


async def check_links(urls, host_cache=None, on_progress=None):
    """Check urls concurrently. on_progress(checked, total) is called after each finished check."""
    host_cache = host_cache or HostSafetyCache()
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_LINK_CHECKS)
    checked = 0

    async def check_and_count(session, link):
        nonlocal checked
        try:
            return await check_link(session, link, semaphore, host_cache)
        finally:
            checked += 1
            on_progress(checked, len(urls))

    async with aiohttp.ClientSession(headers=HEADERS) as session:
        if on_progress is None:
            links = [check_link(session, link, semaphore, host_cache) for link in urls]
        else:
            on_progress(0, len(urls))
            links = [check_and_count(session, link) for link in urls]
        results = await asyncio.gather(*links, return_exceptions=True)
        cleaned_results = []
        for url, result in zip(urls, results):
            if isinstance(result, Exception):
                result = {"url": url, "status": None, "error": str(result)}
            cleaned_results.append(result)

        return cleaned_results


async def broken_links(url, page=None, host_cache=None, on_progress=None):
    """Find broken links on the page at url.

    Pass page (from fetch_page) to reuse an already downloaded page instead of fetching it again.
    on_progress(checked, total) reports how many links have been checked so far.
    """
    access = {
        "url": url,
        "broken_links": [],
        "error": None,
        "total_links": None
    }
    host_cache = host_cache or HostSafetyCache()
    if page is None:
        result = await extract_links(url, host_cache)
    else:
        result = links_from_page(page)

    if result["error"] is not None:
        access["error"] = result["error"]
        return access

    if result["status"] != 200:
        access["error"] = f"Unable to check links — the page returned status code {result['status']}"
        return access

    absolute_links = set()
    for link in result["links"]:
        try:
            absolute = urljoin(url, link)
            if urlparse(absolute).scheme in ("http", "https"):
                absolute_links.add(absolute)
        except ValueError:
            continue
    absolute_links = sorted(absolute_links)[:MAX_LINKS_TO_CHECK]

    access["total_links"] = len(absolute_links)
    if on_progress is None:
        checked_links = await check_links(absolute_links, host_cache=host_cache)
    else:
        checked_links = await check_links(absolute_links, host_cache=host_cache, on_progress=on_progress)
    for link in checked_links:
        if link["error"] is not None or link["status"] is None or (link["status"] >= 400 and link["status"] != 429):
            access["broken_links"].append(link)
    return access
