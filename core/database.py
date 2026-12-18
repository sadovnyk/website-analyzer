from dotenv import load_dotenv
import os
import threading
import pymysql
import pymongo
from dbutils.pooled_db import PooledDB
from core.logger import get_logger
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from urllib.parse import urlparse

load_dotenv()
logger = get_logger(__name__)

@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    retry=retry_if_exception_type(pymysql.err.OperationalError),
    reraise=True
)
def _new_connection():
    return pymysql.connect(
        port=int(os.environ.get("DB_PORT")),
        host=os.environ.get("DB_HOST"),
        user=os.environ.get("DB_USER"),
        password=os.environ.get("DB_PASSWORD"),
        database=os.environ.get("DB_NAME"),
        charset="utf8mb4",connect_timeout=5
    )

_new_connection.dbapi = pymysql   # lets DBUtils check the driver's thread safety

MYSQL_POOL_MAX_IDLE = 5
_mysql_pool = None
_mongo_client = None
_clients_lock = threading.Lock()


def get_connection():
    """A MySQL connection from a shared pool instead of a new TCP connection per call.

    Use it as before: connection.close() returns it to the pool (rolling back any open
    transaction), and a dropped connection is re-opened when it is taken from the pool.
    """
    global _mysql_pool
    if _mysql_pool is None:
        with _clients_lock:
            if _mysql_pool is None:
                _mysql_pool = PooledDB(_new_connection, maxcached=MYSQL_POOL_MAX_IDLE, ping=1)
    return _mysql_pool.connection()


def get_mongo_client():
    """One MongoClient per process: it keeps its own connection pool and is thread-safe."""
    global _mongo_client
    if _mongo_client is None:
        with _clients_lock:
            if _mongo_client is None:
                _mongo_client = pymongo.MongoClient(os.environ.get("MONGO_URI"),
                                                    serverSelectionTimeoutMS=MONGO_TIMEOUT_MS)
    return _mongo_client

max_active_scan_links = 5
MONGO_TIMEOUT_MS = 5000
# The site page shows only the latest scans: the scheduler adds ~100 scans a day per site,
# and loading the whole history (plus its broken links from Mongo) slows the page down over time.
SITE_DETAILS_MAX_SCANS = 200

def _cut(value, limit):
    return value[:limit] if isinstance(value, str) else value

def save_scan(url,data,site_id, domain=None):
    access = {
        "success": False,
        "error": None,
        "scan_id": None
    }
    connection = None
    try:
        connection = get_connection()
        with connection.cursor() as cursor:
            query = (
                "INSERT INTO scans (url, status_code, title, description, duration_ms, "
                "status_error, ip, country, city, org, geo_error, ssl_days_left, valid, cert_error, total_links, links_error,site_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,%s)"
            )
            values = (
                url,
                data["status"]["status_code"],
                _cut(data["status"]["title"], 500),
                _cut(data["status"]["description"], 500),
                data["status"]["duration_ms"],
                data["status"]["error"],
                data["ip"],
                _cut(data["geo"]["country"], 250),
                _cut(data["geo"]["city"], 250),
                _cut(data["geo"]["org"], 250),
                data["geo"]["error"],
                data["cert"]["ssl_days_left"],
                data["cert"]["valid"],
                data["cert"]["error"],
                data["number_of_links"],
                data["links"]["error"],
                site_id
            )
            cursor.execute(query, values)
            access["scan_id"] = cursor.lastrowid
        connection.commit()
        access["success"] = True

    except Exception as e:
        access["error"] = str(e)
        if connection:
            connection.rollback()

    finally:
        if connection:
            connection.close()

    return access

def save_links(scan_id,links_data):
    access = {
        "success": False,
        "error": None,
        "scan_id": scan_id
    }

    my_document = {
        "my_sql_scan_id": scan_id,
        "broken_links": links_data["broken_links"]
    }

    try:
        client = get_mongo_client()
        db = os.environ.get("MONGO_DB")
        collection = os.environ.get("MONGO_CL")
        client[db][collection].insert_one(my_document)
        access["success"] = True
    except Exception as e:
        logger.error(f"Mongo insert failed for scan_id={scan_id}: {e}")
        access["error"] = "db_insert_failed"

    return access


def get_sites(only_active = False):
    access = {
        "success": False,
        "error": None,
        "result": []
    }

    connection = None

    try:
        connection = get_connection()
        with connection.cursor() as cursor:

            base_query = """
                         SELECT sts.id, sts.url, sts.is_active,sts.is_pinned, scs.status_code, scs.title, sts.added_at
                         FROM sites sts
                                  LEFT JOIN scans scs ON sts.id = scs.site_id
                             AND scs.id = (SELECT MAX(id) \
                                           FROM scans sub_scs \
                                           WHERE sub_scs.site_id = sts.id) \
                         """

            if only_active:
                query = base_query + " WHERE sts.is_active = TRUE"
            else:
                query = base_query
            cursor.execute(query)
            rows = cursor.fetchall()
            for row in rows:
                parsed_url = row[1] if row[1] else ""
                clean_domain = urlparse(parsed_url).netloc if parsed_url else ""
                site_dict = {
                    "id": row[0],
                    "url": row[1],
                    "is_active": row[2],
                    "is_pinned": row[3],
                    "status_code": row[4],
                    "title": row[5],
                    "added_at": row[6],
                    "domain": clean_domain
                }
                access["result"].append(site_dict)

        access["success"] = True
    except Exception as e:
        access["error"] = "db_select_failed"
        logger.error(f"get_sites failed: {e!r}")
    finally:
        if connection:
            connection.close()

    return access

def count_sites():
    """Number of all and of active sites, for the limits checked before adding a site."""
    access = {
        "success": False,
        "error": None,
        "total": 0,
        "active": 0
    }
    connection = None
    try:
        connection = get_connection()
        with connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*), COALESCE(SUM(is_active), 0) FROM sites")
            total, active = cursor.fetchone()
            access["total"] = int(total)
            access["active"] = int(active)
            access["success"] = True
    except Exception as e:
        access["error"] = "db_select_failed"
        logger.error(f"count_sites failed: {e!r}")
    finally:
        if connection:
            connection.close()

    return access

def add_site_db(url):
    access = {
        "success": False,
        "error": None,
        "last_id": None
    }
    connection = None
    try:
        connection = get_connection()
        with connection.cursor() as cursor:
            query = ("INSERT INTO sites (url) values (%s)")
            values = (url,)
            cursor.execute(query, values)
            last_id = cursor.lastrowid
            connection.commit()
            access["success"] = True
            access["last_id"] = last_id
    except pymysql.err.IntegrityError:
            access["error"] = "site_already_exists"
    except Exception as e:
            access["error"] = "db_insert_failed"
    finally:
        if connection:
            connection.close()

    return access

SCAN_COLUMNS = """
    id AS scan_id, status_code, title, description, duration_ms, status_error,
    ip, country, city, org, geo_error, ssl_days_left, valid, cert_error,
    total_links, links_error, scanned_at
"""


def get_site(site_id):
    access = {
        "success": False,
        "error": None,
        "site": None
    }
    connection = None
    try:
        connection = get_connection()
        with connection.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute("SELECT id, url, is_active, added_at FROM sites WHERE id = %s", (site_id,))
            site = cursor.fetchone()
        if site is None:
            access["error"] = "site_not_found"
        else:
            access["site"] = site
            access["success"] = True
    except Exception as e:
        access["error"] = "db_select_failed"
        logger.error(f"get_site failed: {e!r}")
    finally:
        if connection:
            connection.close()

    return access


def get_last_geolocation(site_id):
    """The latest successful geolocation of a site: {"ip", "country", "city", "org"}, or None.

    A site's IP rarely changes, so a scan can reuse this instead of asking ipinfo.io again
    (its free tier is rate limited). Rows without country and city are skipped: they come from
    rate-limited lookups that were saved without an error before this was checked.
    """
    connection = None
    try:
        connection = get_connection()
        with connection.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(
                "SELECT ip, country, city, org FROM scans "
                "WHERE site_id = %s AND ip IS NOT NULL AND geo_error IS NULL "
                "AND (country IS NOT NULL OR city IS NOT NULL) "
                "ORDER BY id DESC LIMIT 1",
                (site_id,)
            )
            return cursor.fetchone()
    except Exception as e:
        logger.error(f"get_last_geolocation failed: {e!r}")
        return None
    finally:
        if connection:
            connection.close()


def get_chart_series(site_id, limit=SITE_DETAILS_MAX_SCANS):
    """The latest scans of a site, newest first, with only the fields the charts need."""
    access = {
        "success": False,
        "error": None,
        "scans": []
    }
    connection = None
    try:
        connection = get_connection()
        with connection.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(
                "SELECT id AS scan_id, status_code, duration_ms, scanned_at FROM scans "
                "WHERE site_id = %s ORDER BY id DESC LIMIT %s",
                (site_id, limit)
            )
            access["scans"] = list(cursor.fetchall())
        access["success"] = True
    except Exception as e:
        access["error"] = "db_select_failed"
        logger.error(f"get_chart_series failed: {e!r}")
    finally:
        if connection:
            connection.close()

    return access


def get_scan_history(site_id, offset, limit):
    """One page of a site's scans, newest first, with all fields and their broken links from Mongo."""
    access = {
        "success": False,
        "error": None,
        "links_unavailable": False,
        "scans": []
    }
    connection = None
    try:
        connection = get_connection()
        with connection.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(
                f"SELECT {SCAN_COLUMNS} FROM scans WHERE site_id = %s ORDER BY id DESC LIMIT %s OFFSET %s",
                (site_id, limit, offset)
            )
            access["scans"] = [dict(row, broken_links=[]) for row in cursor.fetchall()]
        access["success"] = True
    except Exception as e:
        access["error"] = "db_select_failed"
        logger.error(f"get_scan_history failed: {e!r}")
        return access
    finally:
        if connection:
            connection.close()

    if access["scans"]:
        access["links_unavailable"] = not _attach_broken_links(access["scans"])

    return access


def _attach_broken_links(scans):
    """Fill scan["broken_links"] from Mongo. Returns False if Mongo could not be read."""
    try:
        collection = get_mongo_client()[os.environ.get("MONGO_DB")][os.environ.get("MONGO_CL")]
        scan_ids = [scan["scan_id"] for scan in scans]
        docs = collection.find({"my_sql_scan_id": {"$in": scan_ids}})
        broken_links_map = {doc["my_sql_scan_id"]: doc.get("broken_links", []) for doc in docs}
    except Exception as e:
        logger.error(f"Reading broken links from Mongo failed: {e!r}")
        return False

    for scan in scans:
        scan["broken_links"] = broken_links_map.get(scan["scan_id"], [])
    return True


def delete_old_scans(retention_days, batch_size=1000):
    """Delete scans older than retention_days from MySQL and their broken links from Mongo.

    Works in batches so the first run on a large database does not hold long locks. Mongo documents
    are deleted first: if that fails, the scans stay and are retried on the next run.
    Returns the number of deleted scans.
    """
    access = {
        "success": False,
        "error": None,
        "deleted": 0
    }
    connection = None
    try:
        connection = get_connection()
        collection = get_mongo_client()[os.environ.get("MONGO_DB")][os.environ.get("MONGO_CL")]
        while True:
            with connection.cursor() as cursor:
                # ids grow with time, so the oldest scans are at the start of the primary key
                cursor.execute(
                    "SELECT id FROM scans WHERE scanned_at < NOW() - INTERVAL %s DAY ORDER BY id LIMIT %s",
                    (retention_days, batch_size)
                )
                ids = [row[0] for row in cursor.fetchall()]
                if not ids:
                    break

                collection.delete_many({"my_sql_scan_id": {"$in": ids}})
                placeholders = ", ".join(["%s"] * len(ids))
                cursor.execute(f"DELETE FROM scans WHERE id IN ({placeholders})", ids)
            connection.commit()
            access["deleted"] += len(ids)
            if len(ids) < batch_size:
                break
        access["success"] = True
    except Exception as e:
        access["error"] = "db_delete_failed"
        logger.error(f"delete_old_scans failed: {e!r}")
    finally:
        if connection:
            connection.close()

    return access

def delete_site(site_id):
    access = {
        "success": False,
        "error": None,
    }
    connection = None
    try:
        connection = get_connection()
        with connection.cursor() as cursor:
            query = ("DELETE FROM sites WHERE sites.id = %s")
            values = (site_id,)
            cursor.execute(query, values)
            connection.commit()
            if cursor.rowcount == 0:
                access["error"] = "site_not_found"
                return access
            access["success"] = True
    except Exception:
        access["error"] = "db_delete_failed"
    finally:
        if connection:
            connection.close()

    return access

def toggle_site_active(site_id):
    access = {
        "success": False,
        "error": None,
    }
    connection = None
    try:
        connection = get_connection()
        with connection.cursor() as cursor:
            query = ("SELECT is_active FROM sites WHERE id = %s")
            values = (site_id,)
            cursor.execute(query, values)
            row = cursor.fetchone()

            if row is None:
                access["error"] = "site_not_found"
                return access

            is_currently_active = row[0]
            if not is_currently_active:
                cursor.execute("SELECT COUNT(*) FROM sites WHERE is_active = TRUE")
                if cursor.fetchone()[0] >= max_active_scan_links:
                    access["error"] = "total_active_links_reached"
                    return access

            query = ("UPDATE sites SET is_active = NOT is_active WHERE sites.id = %s")
            values = (site_id,)
            cursor.execute(query, values)
            connection.commit()
            access["success"] = True
    except Exception:
        access["error"] = "db_update_failed"
    finally:
        if connection:
            connection.close()

    return access

def check_mysql_connection():
    connection = None
    try:
        connection = get_connection()
        connection.ping(reconnect=True)
    except Exception:
        logger.warning("MySQL health check: connection failed")
        return False
    finally:
        if connection:
            connection.close()
    return True


MONGO_HEALTH_TIMEOUT_S = 2


def check_mongo_connection():
    try:
        with pymongo.timeout(MONGO_HEALTH_TIMEOUT_S):   # don't wait the full MONGO_TIMEOUT_MS
            get_mongo_client().admin.command('ping')
    except Exception:
        logger.warning("Mongo health check: connection failed")
        return False
    return True

def toggle_site_pin(site_id):
    access = {
        "success": False,
        "error": None,
    }
    connection = None
    try:
        connection = get_connection()
        with connection.cursor() as cursor:
            query = ("SELECT is_pinned FROM sites WHERE id = %s")
            values = (site_id,)
            cursor.execute(query, values)
            row = cursor.fetchone()

            if row is None:
                access["error"] = "site_not_found"
                return access

            query = ("UPDATE sites SET is_pinned = NOT is_pinned WHERE sites.id = %s")
            values = (site_id,)
            cursor.execute(query, values)
            connection.commit()
            access["success"] = True
    except Exception:
        access["error"] = "db_update_failed"
    finally:
        if connection:
            connection.close()

    return access