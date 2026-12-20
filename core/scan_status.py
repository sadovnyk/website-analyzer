"""Progress of scans started from the web app, kept in memory for the scan overlay.

Only scans that run in this process are tracked (the "Add site" scan runs as a background task of
the web app). With several web workers a status request may reach a worker that does not know the
scan; the page then treats the status as unknown and simply reloads.
"""
import time

STEPS = ("page", "ssl", "geo", "links")
# A finished scan is kept this long so the page can still read its result.
KEEP_SECONDS = 600

_scans = {}


def _drop_old(now):
    for site_id in [k for k, v in _scans.items() if now - v["updated"] > KEEP_SECONDS]:
        del _scans[site_id]


class ScanProgress:
    """Reports the steps of one scan. Safe to call from any coroutine of the event loop."""

    def __init__(self, site_id):
        self.site_id = site_id

    def _entry(self):
        entry = _scans.get(self.site_id)
        if entry is not None:
            entry["updated"] = time.monotonic()
        return entry

    def step_done(self, step):
        entry = self._entry()
        if entry is not None and step in entry["steps"]:
            entry["steps"][step] = True

    def links_checked(self, checked, total):
        entry = self._entry()
        if entry is not None:
            entry["links"] = {"checked": checked, "total": total}

    def finish(self, error=None):
        entry = self._entry()
        if entry is not None:
            entry["state"] = "failed" if error else "done"
            entry["error"] = error


def start_scan(site_id):
    now = time.monotonic()
    _drop_old(now)
    _scans[site_id] = {"state": "running", "error": None, "updated": now,
                       "steps": dict.fromkeys(STEPS, False), "links": None}
    return ScanProgress(site_id)


def get_scan_status(site_id):
    entry = _scans.get(site_id)
    if entry is None:
        return {"state": "unknown"}
    return {"state": entry["state"], "error": entry["error"], "steps": dict(entry["steps"]),
            "links": entry["links"]}
