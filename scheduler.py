import asyncio
import os
from core.scan_runner import scan_one_site
from core.database import get_sites, delete_old_scans
from core.logger import get_logger

logger = get_logger(__name__)

# Active sites are capped at 5 (core.database.max_active_scan_links), so they are all scanned
# at once; the semaphore is a safety net in case that limit is raised.
MAX_CONCURRENT_SCANS = 5
# Scans older than this are deleted after each run (SCAN_RETENTION_DAYS in .env; 0 keeps everything).
DEFAULT_SCAN_RETENTION_DAYS = 90


async def _scan_site(site, semaphore):
    async with semaphore:
        logger.info(f"Website scan: {site['url']}")
        try:
            await scan_one_site(site["url"], site["id"])
        except Exception as e:
            logger.error(f"Failed to scan {site['url']}. Error: {e}")


def get_retention_days():
    value = os.environ.get("SCAN_RETENTION_DAYS", "")
    try:
        return int(value) if value.strip() else DEFAULT_SCAN_RETENTION_DAYS
    except ValueError:
        logger.warning(f"Invalid SCAN_RETENTION_DAYS={value!r}, using {DEFAULT_SCAN_RETENTION_DAYS}.")
        return DEFAULT_SCAN_RETENTION_DAYS


async def cleanup_old_scans():
    days = get_retention_days()
    if days <= 0:
        return

    result = await asyncio.to_thread(delete_old_scans, days)
    if result["success"] is not True:
        logger.error(f"Failed to delete old scans: {result['error']}")
    elif result["deleted"]:
        logger.info(f"Deleted {result['deleted']} scans older than {days} days.")


async def run_schedule():
    logger.info("Launching the scheduler...")
    active_sites = await asyncio.to_thread(get_sites, True)

    if active_sites["success"] is True:
        if not active_sites["result"]:
            logger.warning("There are no active sites to scan.")
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_SCANS)
        await asyncio.gather(*(_scan_site(site, semaphore) for site in active_sites["result"]))
        await cleanup_old_scans()

    else:
        logger.error(f"Database error: {active_sites['error']}")


if __name__ == "__main__":
    asyncio.run(run_schedule())
