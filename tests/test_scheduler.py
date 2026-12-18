import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from scheduler import run_schedule, cleanup_old_scans, get_retention_days, DEFAULT_SCAN_RETENTION_DAYS

NOTHING_DELETED = {"success": True, "error": None, "deleted": 0}


@pytest.fixture(autouse=True)
def no_cleanup():
    """Old-scan cleanup runs after every schedule; keep it away from the database in these tests."""
    with patch("scheduler.delete_old_scans", return_value=NOTHING_DELETED) as mock:
        yield mock


async def test_run_schedule_scans_all_active_sites():
    active_sites = {
        "success": True,
        "error": None,
        "result": [
            {"id": 1, "url": "https://a.com"},
            {"id": 2, "url": "https://b.com"},
        ],
    }

    with patch("scheduler.get_sites", return_value=active_sites) as mock_get_sites, \
         patch("scheduler.scan_one_site", new=AsyncMock()) as mock_scan_one_site:

        await run_schedule()

        # run_schedule calls asyncio.to_thread(get_sites, True) -> positional argument
        mock_get_sites.assert_called_once_with(True)
        assert mock_scan_one_site.await_count == 2
        mock_scan_one_site.assert_any_await("https://a.com", 1)
        mock_scan_one_site.assert_any_await("https://b.com", 2)


async def test_run_schedule_starts_scans_in_order():
    active_sites = {
        "success": True, "error": None,
        "result": [{"id": 1, "url": "https://a.com"}, {"id": 2, "url": "https://b.com"}],
    }

    with patch("scheduler.get_sites", return_value=active_sites), \
         patch("scheduler.scan_one_site", new=AsyncMock()) as mock_scan_one_site:

        await run_schedule()

    assert [c.args for c in mock_scan_one_site.await_args_list] == [
        ("https://a.com", 1), ("https://b.com", 2),
    ]


async def test_run_schedule_no_active_sites_logs_warning_and_skips_scan():
    active_sites = {"success": True, "error": None, "result": []}

    with patch("scheduler.get_sites", return_value=active_sites), \
         patch("scheduler.scan_one_site", new=AsyncMock()) as mock_scan_one_site, \
         patch("scheduler.logger") as mock_logger:

        await run_schedule()

        mock_scan_one_site.assert_not_awaited()
        mock_logger.warning.assert_called_once_with("There are no active sites to scan.")


async def test_run_schedule_get_sites_fails_logs_error_and_skips_scan():
    active_sites = {"success": False, "error": "db_select_failed", "result": []}

    with patch("scheduler.get_sites", return_value=active_sites), \
         patch("scheduler.scan_one_site", new=AsyncMock()) as mock_scan_one_site, \
         patch("scheduler.logger") as mock_logger:

        await run_schedule()

        mock_scan_one_site.assert_not_awaited()
        mock_logger.error.assert_called_once_with("Database error: db_select_failed")


async def test_run_schedule_logs_launch_message():
    active_sites = {"success": True, "error": None, "result": []}

    with patch("scheduler.get_sites", return_value=active_sites), \
         patch("scheduler.scan_one_site", new=AsyncMock()), \
         patch("scheduler.logger") as mock_logger:

        await run_schedule()

        mock_logger.info.assert_any_call("Launching the scheduler...")


async def test_run_schedule_logs_info_per_site_before_scanning():
    active_sites = {
        "success": True,
        "error": None,
        "result": [{"id": 5, "url": "https://example.com"}],
    }

    with patch("scheduler.get_sites", return_value=active_sites), \
         patch("scheduler.scan_one_site", new=AsyncMock()) as mock_scan_one_site, \
         patch("scheduler.logger") as mock_logger:

        await run_schedule()

        mock_logger.info.assert_any_call("Website scan: https://example.com")
        mock_scan_one_site.assert_awaited_once_with("https://example.com", 5)


async def test_run_schedule_continues_scanning_remaining_sites_if_one_scan_raises():
    active_sites = {
        "success": True,
        "error": None,
        "result": [
            {"id": 1, "url": "https://a.com"},
            {"id": 2, "url": "https://b.com"},
        ],
    }
    mock_scan_one_site = AsyncMock(side_effect=[Exception("boom"), None])

    with patch("scheduler.get_sites", return_value=active_sites), \
         patch("scheduler.scan_one_site", new=mock_scan_one_site), \
         patch("scheduler.logger") as mock_logger:

        await run_schedule()          # the error is logged, it must not stop the loop

    assert mock_scan_one_site.await_count == 2
    mock_scan_one_site.assert_any_await("https://b.com", 2)
    mock_logger.error.assert_called_once()
    assert "https://a.com" in mock_logger.error.call_args.args[0]
    assert "boom" in mock_logger.error.call_args.args[0]


async def test_run_schedule_scans_sites_concurrently():
    active_sites = {
        "success": True, "error": None,
        "result": [{"id": i, "url": f"https://site{i}.com"} for i in range(3)],
    }
    running = 0
    max_running = 0

    async def slow_scan(url, site_id):
        nonlocal running, max_running
        running += 1
        max_running = max(max_running, running)
        await asyncio.sleep(0.01)
        running -= 1

    with patch("scheduler.get_sites", return_value=active_sites), \
         patch("scheduler.scan_one_site", side_effect=slow_scan):
        await run_schedule()

    assert max_running == 3


async def test_run_schedule_deletes_old_scans_after_scanning(no_cleanup, monkeypatch):
    monkeypatch.setenv("SCAN_RETENTION_DAYS", "30")
    active_sites = {"success": True, "error": None, "result": [{"id": 1, "url": "https://a.com"}]}

    with patch("scheduler.get_sites", return_value=active_sites), \
         patch("scheduler.scan_one_site", new=AsyncMock()):
        await run_schedule()

    no_cleanup.assert_called_once_with(30)


async def test_run_schedule_skips_cleanup_when_database_is_unavailable(no_cleanup):
    with patch("scheduler.get_sites", return_value={"success": False, "error": "db_select_failed", "result": []}), \
         patch("scheduler.logger"):
        await run_schedule()

    no_cleanup.assert_not_called()


async def test_cleanup_is_disabled_with_zero_retention(no_cleanup, monkeypatch):
    monkeypatch.setenv("SCAN_RETENTION_DAYS", "0")

    await cleanup_old_scans()

    no_cleanup.assert_not_called()


async def test_cleanup_logs_number_of_deleted_scans(no_cleanup, monkeypatch):
    monkeypatch.setenv("SCAN_RETENTION_DAYS", "90")
    no_cleanup.return_value = {"success": True, "error": None, "deleted": 12}

    with patch("scheduler.logger") as mock_logger:
        await cleanup_old_scans()

    mock_logger.info.assert_called_once_with("Deleted 12 scans older than 90 days.")


async def test_cleanup_logs_error(no_cleanup, monkeypatch):
    monkeypatch.setenv("SCAN_RETENTION_DAYS", "90")
    no_cleanup.return_value = {"success": False, "error": "db_delete_failed", "deleted": 0}

    with patch("scheduler.logger") as mock_logger:
        await cleanup_old_scans()

    mock_logger.error.assert_called_once_with("Failed to delete old scans: db_delete_failed")


@pytest.mark.parametrize("value, expected", [
    (None, DEFAULT_SCAN_RETENTION_DAYS), ("", DEFAULT_SCAN_RETENTION_DAYS), ("30", 30), ("0", 0),
    ("abc", DEFAULT_SCAN_RETENTION_DAYS),
])
def test_get_retention_days(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("SCAN_RETENTION_DAYS", raising=False)
    else:
        monkeypatch.setenv("SCAN_RETENTION_DAYS", value)

    assert get_retention_days() == expected
