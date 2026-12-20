import asyncio
from core.network import fetch_page, status_from_page
from core.security import get_ip, certificate, get_geolocation, HostSafetyCache
from core.links import broken_links


async def _ip_and_geo(url, known_geo=None):
    # Geolocation needs only the IP, so it starts right after DNS instead of waiting for all checks.
    ip = await asyncio.to_thread(get_ip, url)
    if known_geo is not None and ip is not None and known_geo["ip"] == ip:
        # Same IP as in an earlier scan: reuse its location instead of asking ipinfo.io again
        return ip, {"country": known_geo["country"], "city": known_geo["city"], "org": known_geo["org"],
                    "error": None}
    return ip, await get_geolocation(ip)


async def _status_and_links(url, host_cache, progress=None):
    # The page is downloaded and parsed once and shared by the status and broken-links checks.
    page = await fetch_page(url, host_cache)
    if progress is None:
        links = await broken_links(url, page=page, host_cache=host_cache)
    else:
        progress.step_done("page")
        links = await broken_links(url, page=page, host_cache=host_cache, on_progress=progress.links_checked)
        progress.step_done("links")
    return status_from_page(page), links


async def _reported(coro, progress, step):
    result = await coro
    progress.step_done(step)
    return result


async def analyze(url, known_geo=None, progress=None):
    """Run all checks for url. known_geo: an earlier {"ip", "country", "city", "org"} of this site.

    progress: an optional core.scan_status.ScanProgress that is told about each finished check.
    """
    host_cache = HostSafetyCache()
    ip_and_geo = _ip_and_geo(url, known_geo)
    cert_check = asyncio.to_thread(certificate, url)
    if progress is not None:
        ip_and_geo = _reported(ip_and_geo, progress, "geo")
        cert_check = _reported(cert_check, progress, "ssl")

    (status, links), (ip, geo), cert = await asyncio.gather(
        _status_and_links(url, host_cache, progress),
        ip_and_geo,
        cert_check,
    )

    return {
        "status": status,
        "ip": ip,
        "geo": geo,
        "cert": cert,
        "links": links,
        "number_of_links": links["total_links"]
    }
