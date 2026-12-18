import asyncio
import socket
import ssl
import ipaddress
import aiohttp
from urllib.parse import urlparse
from datetime import datetime, timezone
from core.config import HEADERS

GEOLOCATION_TIMEOUT_SECONDS = 5


def get_domain(url):
    try:
        parsed_url = urlparse(url)
        domain = parsed_url.netloc
        return domain
    except ValueError:
        return None


def get_ip(url):
    try:
        host = urlparse(url).hostname
        if not host:
            return None
        ip = socket.gethostbyname(host)
        return ip
    except (socket.gaierror, ValueError, UnicodeError):
        return None


def _resolve_all_ips(hostname):

    try:
        infos = socket.getaddrinfo(hostname, None)
        return {info[4][0] for info in infos}
    except socket.gaierror:
        return set()


def _is_public_ip(ip_str):
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    return ip_obj.is_global and not (ip_obj.is_multicast or ip_obj.is_unspecified)


def is_safe_host(url):
    host = urlparse(url).hostname
    if not host:
        return False

    ips = _resolve_all_ips(host)
    if not ips:
        return False

    return all(_is_public_ip(ip) for ip in ips)


class HostSafetyCache:
    """Per-scan cache of is_safe_host results, keyed by hostname.

    One scan checks up to 200 links that mostly share a few hosts; without the cache every
    link (and every redirect hop) does its own DNS lookup in the thread pool. Concurrent
    lookups for the same host share one in-flight task. Create a new cache for each scan so
    results never outlive it (DNS answers can change between scans).
    """

    def __init__(self):
        self._tasks = {}

    async def is_safe(self, url):
        host = urlparse(url).hostname
        if not host:
            return False
        task = self._tasks.get(host)
        if task is None:
            task = asyncio.ensure_future(asyncio.to_thread(is_safe_host, url))
            self._tasks[host] = task
        return await task


def check_host(url):
    host = urlparse(url).hostname
    if not host:
        return "invalid"
    ips = _resolve_all_ips(host)
    if not ips:
        return "unresolved"

    return "ok" if all(_is_public_ip(ip) for ip in ips) else "private"

def get_normalized_url(url):
    access = {
        "url": None,
        "error": None
    }

    max_url_length = 255
    allowed_schemes = {"http", "https"}

    if not isinstance(url, str):
        access["error"] = "invalid_url"
        return access

    url = url.strip()

    if not url:
        access["error"] = "empty_url"
        return access

    if len(url) > max_url_length:
        access["error"] = "url_too_long"
        return access

    try:
        parsed = urlparse(url)

        if not parsed.scheme:
            parsed = urlparse("https://" + url)

        if parsed.scheme not in allowed_schemes:
            access["error"] = "invalid_scheme"
            return access

        if not parsed.netloc or "." not in parsed.netloc:
            access["error"] = "invalid_url"
            return access

        if not is_safe_host(parsed.geturl()):
            access["error"] = "unsafe_url"
            return access

        access["url"] = parsed.geturl()
        return access

    except ValueError:
        access["error"] = "invalid_url"
        return access


async def get_geolocation(ip):
    access = {
        "country": None,
        "city": None,
        "org": None,
        "error": None
    }

    if ip is None:
        access["error"] = "invalid_ip"
        return access

    try:
        url = f"https://ipinfo.io/{ip}/json"
        timeout = aiohttp.ClientTimeout(total=GEOLOCATION_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(headers=HEADERS, timeout=timeout) as session:
            async with session.get(url) as response:
                # ipinfo answers errors (e.g. 429 "Rate limit hit") with JSON too, so check the status first
                if response.status == 429:
                    access["error"] = "geolocation_rate_limited"
                    return access
                if response.status != 200:
                    access["error"] = "failed_to_fetch_geolocation"
                    return access
                data = await response.json()
                if "error" in data:
                    access["error"] = "failed_to_fetch_geolocation"
                    return access
                access["country"] = data.get("country", None)
                access["city"] = data.get("city", None)
                access["org"] = data.get("org", None)
                return access

    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        access["error"] = "failed_to_fetch_geolocation"
        return access


def certificate(url):
    access = {
        "ssl_days_left": None,
        "error": None,
        "valid": None
    }
    host = urlparse(url).hostname
    if not host:
        access["error"] = "invalid_url"
        return access
    try:
        context = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=10) as sock:
            with context.wrap_socket(sock, server_hostname=host) as sSock:
                cert = sSock.getpeercert()
                if not cert:
                    access["error"] = "certificate_not_found"
                    return access
                not_after = cert.get('notAfter')
                if not isinstance(not_after, str):
                    access["error"] = "certificate_not_found"
                    return access
                date = datetime.strptime(not_after, '%b %d %H:%M:%S %Y %Z')
                date = date.replace(tzinfo=timezone.utc)
                current_date = datetime.now(timezone.utc)
                expires = date - current_date
                access["ssl_days_left"] = expires.days
                if expires.days < 0:
                    access["valid"] = False
                else:
                    access["valid"] = True
                return access
    except ssl.SSLError:
        access["error"] = "ssl_error"
        return access
    except (OSError, socket.timeout, UnicodeError):
        access["error"] = "connection_error"
        return access
    except (KeyError, ValueError):
        access["error"] = "certificate_not_found"
        return access