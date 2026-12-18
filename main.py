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


async def _status_and_links(url, host_cache):
    # The page is downloaded and parsed once and shared by the status and broken-links checks.
    page = await fetch_page(url, host_cache)
    links = await broken_links(url, page=page, host_cache=host_cache)
    return status_from_page(page), links


async def analyze(url, known_geo=None):
    """Run all checks for url. known_geo: an earlier {"ip", "country", "city", "org"} of this site."""
    host_cache = HostSafetyCache()

    (status, links), (ip, geo), cert = await asyncio.gather(
        _status_and_links(url, host_cache),
        _ip_and_geo(url, known_geo),
        asyncio.to_thread(certificate, url),
    )

    return {
        "status": status,
        "ip": ip,
        "geo": geo,
        "cert": cert,
        "links": links,
        "number_of_links": links["total_links"]
    }
