from unittest.mock import AsyncMock, patch
import main

URL = "https://example.com"
CERT = {"ssl_days_left": 50, "valid": True, "error": None}
GEO = {"country": "UA", "city": "Kyiv", "org": "Org", "error": None}


async def test_analyze_combines_all_checks_into_one_result(fake_http):
    fake_http.get(URL, html='<html><head><title>T</title><meta name="description" content="D"></head>'
                            '<body><a href="/ok">a</a><a href="/gone">b</a></body></html>')
    fake_http.head(f"{URL}/ok", status=200)
    fake_http.head(f"{URL}/gone", status=404)

    with patch("main.get_ip", return_value="1.2.3.4") as mock_get_ip, \
         patch("main.certificate", return_value=CERT) as mock_certificate, \
         patch("main.get_geolocation", new=AsyncMock(return_value=GEO)) as mock_geo:

        result = await main.analyze(URL)

    assert result["status"]["status_code"] == 200
    assert result["status"]["title"] == "T"
    assert result["status"]["description"] == "D"
    assert result["ip"] == "1.2.3.4"
    assert result["geo"] == GEO
    assert result["cert"] == CERT
    assert result["number_of_links"] == 2
    assert [b["url"] for b in result["links"]["broken_links"]] == [f"{URL}/gone"]
    mock_get_ip.assert_called_once_with(URL)
    mock_certificate.assert_called_once_with(URL)
    mock_geo.assert_awaited_once_with("1.2.3.4")   # geolocation uses the resolved IP


async def test_analyze_downloads_the_page_only_once(fake_http):
    fake_http.get(URL, html='<html><head><title>T</title></head><body><a href="/x">x</a></body></html>')
    fake_http.head(f"{URL}/x", status=200)

    with patch("main.get_ip", return_value=None), \
         patch("main.certificate", return_value=CERT), \
         patch("main.get_geolocation", new=AsyncMock(return_value=GEO)):
        await main.analyze(URL)

    assert fake_http.requested("GET") == [URL]


async def test_analyze_number_of_links_is_none_when_links_check_failed(fake_http):
    # no route for the page -> client error for both the status and the links check
    with patch("main.get_ip", return_value=None), \
         patch("main.certificate", return_value={}), \
         patch("main.get_geolocation", new=AsyncMock(return_value={"error": "invalid_ip"})):

        result = await main.analyze(URL)

    assert result["number_of_links"] is None
    assert result["links"]["error"] == "client_error"
    assert result["status"]["error"] == "client_error"
    assert fake_http.requested("GET") == [URL]


async def test_analyze_reuses_known_geolocation_when_ip_is_unchanged(fake_http):
    known = {"ip": "1.2.3.4", "country": "UA", "city": "Kyiv", "org": "Org"}

    with patch("main.get_ip", return_value="1.2.3.4"), \
         patch("main.certificate", return_value=CERT), \
         patch("main.get_geolocation", new=AsyncMock()) as mock_geo:
        result = await main.analyze(URL, known_geo=known)

    mock_geo.assert_not_awaited()
    assert result["geo"] == {"country": "UA", "city": "Kyiv", "org": "Org", "error": None}


async def test_analyze_looks_up_geolocation_when_ip_changed(fake_http):
    known = {"ip": "1.2.3.4", "country": "UA", "city": "Kyiv", "org": "Org"}

    with patch("main.get_ip", return_value="5.6.7.8"), \
         patch("main.certificate", return_value=CERT), \
         patch("main.get_geolocation", new=AsyncMock(return_value=GEO)) as mock_geo:
        result = await main.analyze(URL, known_geo=known)

    mock_geo.assert_awaited_once_with("5.6.7.8")
    assert result["geo"] == GEO


async def test_analyze_reports_every_finished_check_to_progress(fake_http):
    from core.scan_status import start_scan, get_scan_status
    fake_http.get(URL, html='<html><body><a href="/ok">a</a></body></html>')
    fake_http.head(f"{URL}/ok", status=200)

    with patch("main.get_ip", return_value="1.2.3.4"), \
         patch("main.certificate", return_value=CERT), \
         patch("main.get_geolocation", new=AsyncMock(return_value=GEO)):
        await main.analyze(URL, progress=start_scan(601))

    status = get_scan_status(601)
    assert status["steps"] == {"page": True, "ssl": True, "geo": True, "links": True}
    assert status["links"] == {"checked": 1, "total": 1}
