import pymysql
import pytest
from unittest.mock import patch, MagicMock

from core import database


def test_new_connection_uses_env_vars(monkeypatch):
    monkeypatch.setenv("DB_PORT", "3306")
    monkeypatch.setenv("DB_HOST", "localhost")
    monkeypatch.setenv("DB_USER", "root")
    monkeypatch.setenv("DB_PASSWORD", "pass")
    monkeypatch.setenv("DB_NAME", "testdb")

    with patch("core.database.pymysql.connect") as mock_connect:
        database._new_connection()
        mock_connect.assert_called_once_with(
            port=3306,
            host="localhost",
            user="root",
            password="pass",
            database="testdb",
            charset="utf8mb4",
            connect_timeout=5,
        )

def _set_db_env(monkeypatch):
    for key, value in {"DB_PORT": "3306", "DB_HOST": "localhost", "DB_USER": "u",
                       "DB_PASSWORD": "p", "DB_NAME": "db"}.items():
        monkeypatch.setenv(key, value)


def test_new_connection_retries_on_operational_error(monkeypatch):
    _set_db_env(monkeypatch)
    connection = MagicMock()
    errors = [pymysql.err.OperationalError(2003, "down"), pymysql.err.OperationalError(2003, "down")]

    with patch("core.database.pymysql.connect", side_effect=[*errors, connection]) as mock_connect, \
         patch.object(database._new_connection.retry, "sleep"):   # don't really wait 1s + 2s
        result = database._new_connection()

    assert result is connection
    assert mock_connect.call_count == 3


def test_new_connection_gives_up_after_3_attempts_and_reraises(monkeypatch):
    _set_db_env(monkeypatch)

    with patch("core.database.pymysql.connect",
               side_effect=pymysql.err.OperationalError(2003, "down")) as mock_connect, \
         patch.object(database._new_connection.retry, "sleep"):
        with pytest.raises(pymysql.err.OperationalError):
            database._new_connection()

    assert mock_connect.call_count == 3


def test_new_connection_does_not_retry_other_errors(monkeypatch):
    _set_db_env(monkeypatch)

    with patch("core.database.pymysql.connect", side_effect=pymysql.err.ProgrammingError("bad")) as mock_connect:
        with pytest.raises(pymysql.err.ProgrammingError):
            database._new_connection()

    assert mock_connect.call_count == 1


def test_get_connection_reuses_pooled_connection(monkeypatch):
    _set_db_env(monkeypatch)
    raw = MagicMock()

    with patch("core.database.pymysql.connect", return_value=raw) as mock_connect:
        first = database.get_connection()
        first.close()                      # returns it to the pool
        second = database.get_connection()
        second.close()

    assert mock_connect.call_count == 1    # one TCP connection for both calls
    raw.close.assert_not_called()
    raw.rollback.assert_called()           # an open transaction is rolled back on return


def test_get_mongo_client_is_created_once(monkeypatch):
    monkeypatch.setenv("MONGO_URI", "mongodb://localhost:27017")

    with patch("core.database.pymongo.MongoClient") as mock_client_cls:
        first = database.get_mongo_client()
        second = database.get_mongo_client()

    assert first is second
    mock_client_cls.assert_called_once_with("mongodb://localhost:27017", serverSelectionTimeoutMS=5000)


def test_count_sites_returns_total_and_active(mock_connection, mock_cursor):
    mock_cursor.fetchone.return_value = (7, 3)

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.count_sites()

    assert result == {"success": True, "error": None, "total": 7, "active": 3}
    mock_connection.close.assert_called_once()


def test_count_sites_db_error(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("boom")

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.count_sites()

    assert result["success"] is False
    assert result["error"] == "db_select_failed"


def make_scan_data(**overrides):
    data = {
        "status": {
            "status_code": 200,
            "title": "Title",
            "description": "Desc",
            "duration_ms": 100,
            "error": None,
        },
        "ip": "1.2.3.4",
        "geo": {"country": "UA", "city": "Kyiv", "org": "Org", "error": None},
        "cert": {"ssl_days_left": 90, "valid": True, "error": None},
        "number_of_links": 3,
        "links": {"error": None},
    }
    data.update(overrides)
    return data


def test_save_scan_success(mock_connection, mock_cursor):
    mock_cursor.lastrowid = 42
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.save_scan("https://example.com", make_scan_data(), site_id=1)

    assert result["success"] is True
    assert result["scan_id"] == 42
    assert result["error"] is None
    mock_connection.commit.assert_called_once()
    mock_connection.close.assert_called_once()


def test_save_scan_db_error_rolls_back(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("db error")
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.save_scan("https://example.com", make_scan_data(), site_id=1)

    assert result["success"] is False
    assert result["error"] == "db error"
    mock_connection.rollback.assert_called_once()
    mock_connection.commit.assert_not_called()
    mock_connection.close.assert_called_once()


def test_save_scan_missing_keys_in_scan_data_returns_error_and_rolls_back(mock_connection):
    broken = make_scan_data()
    del broken["cert"]
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.save_scan("https://example.com", broken, site_id=1)

    assert result["success"] is False
    assert "cert" in result["error"]
    mock_connection.rollback.assert_called_once()
    mock_connection.close.assert_called_once()


def test_save_scan_inserts_site_id_and_url(mock_connection, mock_cursor):
    with patch("core.database.get_connection", return_value=mock_connection):
        database.save_scan("https://example.com", make_scan_data(), site_id=9)

    _, values = mock_cursor.execute.call_args[0]
    assert values[0] == "https://example.com"
    assert values[-1] == 9


def test_save_scan_connection_always_closed_even_on_connect_failure():
    with patch("core.database.get_connection", side_effect=Exception("no connection")):
        result = database.save_scan("https://example.com", make_scan_data(), site_id=1)

    assert result["success"] is False
    assert result["error"] == "no connection"

def test_save_links_success(mock_mongo_collection, monkeypatch):
    client, collection = mock_mongo_collection
    monkeypatch.setenv("MONGO_DB", "mydb")
    monkeypatch.setenv("MONGO_CL", "mycol")

    with patch("core.database.pymongo.MongoClient", return_value=client):
        result = database.save_links(42, {"broken_links": ["http://broken.com"]})

    assert result["success"] is True
    assert result["scan_id"] == 42
    collection.insert_one.assert_called_once_with({
        "my_sql_scan_id": 42,
        "broken_links": ["http://broken.com"],
    })


def test_save_links_connects_with_mongo_uri(mock_mongo_collection, monkeypatch):
    client, _ = mock_mongo_collection
    monkeypatch.setenv("MONGO_URI", "mongodb://user:pw@localhost:27018")
    monkeypatch.setenv("MONGO_DB", "mydb")
    monkeypatch.setenv("MONGO_CL", "mycol")

    with patch("core.database.pymongo.MongoClient", return_value=client) as mock_client_cls:
        database.save_links(1, {"broken_links": []})

    mock_client_cls.assert_called_once_with("mongodb://user:pw@localhost:27018", serverSelectionTimeoutMS=5000)


def test_save_links_mongo_error(monkeypatch):
    monkeypatch.setenv("MONGO_DB", "mydb")
    monkeypatch.setenv("MONGO_CL", "mycol")

    with patch("core.database.pymongo.MongoClient", side_effect=Exception("mongo down")):
        result = database.save_links(42, {"broken_links": []})

    assert result["success"] is False
    assert result["error"] == "db_insert_failed"

def test_get_sites_returns_mapped_rows(mock_connection, mock_cursor):
    mock_cursor.fetchall.return_value = [
        (1, "https://a.com", True, True, 200, "A", "2024-01-01"),
        (2, "https://b.com", False, False, None, None, None),
    ]
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_sites()

    assert result["success"] is True
    assert result["result"] == [
        {"id": 1, "url": "https://a.com", "is_active": True,"is_pinned": True, "status_code": 200, "title": "A", "added_at": "2024-01-01", "domain": "a.com"},
        {"id": 2, "url": "https://b.com", "is_active": False,"is_pinned": False, "status_code": None, "title": None, "added_at": None, "domain": "b.com"}
    ]


def test_get_sites_handles_null_url(mock_connection, mock_cursor):
    mock_cursor.fetchall.return_value = [(3, None, True, False, None, None, None)]
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_sites()

    assert result["success"] is True
    assert result["result"][0]["domain"] == ""


def test_get_sites_without_filter_returns_inactive_sites_too(mock_connection, mock_cursor):
    mock_cursor.fetchall.return_value = []
    with patch("core.database.get_connection", return_value=mock_connection):
        database.get_sites()

    assert "WHERE sts.is_active" not in mock_cursor.execute.call_args[0][0]


def test_get_sites_always_closes_connection(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("boom")
    with patch("core.database.get_connection", return_value=mock_connection):
        database.get_sites()

    mock_connection.close.assert_called_once()


def test_get_sites_only_active_adds_where_clause(mock_connection, mock_cursor):
    mock_cursor.fetchall.return_value = []
    with patch("core.database.get_connection", return_value=mock_connection):
        database.get_sites(only_active=True)

    executed_query = mock_cursor.execute.call_args[0][0]
    assert "WHERE sts.is_active = TRUE" in executed_query


def test_get_sites_db_error(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("boom")
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_sites()

    assert result["success"] is False
    assert result["error"] == "db_select_failed"
    assert result["result"] == []

def test_add_site_db_success(mock_connection, mock_cursor):
    mock_cursor.lastrowid = 7
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.add_site_db("https://new.com")

    assert result["success"] is True
    assert result["last_id"] == 7
    mock_cursor.execute.assert_called_once_with(
        "INSERT INTO sites (url) values (%s)", ("https://new.com",)
    )
    mock_connection.commit.assert_called_once()


def test_add_site_db_failure(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("insert failed")
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.add_site_db("https://new.com")

    assert result["success"] is False
    assert result["error"] == "db_insert_failed"
    assert result["last_id"] is None

def _scan_row(scan_id):
    return {"scan_id": scan_id, "status_code": 200, "title": "T", "description": "D", "duration_ms": 50,
            "status_error": None, "ip": "1.1.1.1", "country": "UA", "city": "Kyiv", "org": "Org",
            "geo_error": None, "ssl_days_left": 30, "valid": True, "cert_error": None, "total_links": 5,
            "links_error": None, "scanned_at": "2024-01-02"}


def test_get_site_returns_site(mock_connection, mock_cursor):
    site = {"id": 1, "url": "https://a.com", "is_active": 1, "added_at": "2024-01-01"}
    mock_cursor.fetchone.return_value = site

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_site(1)

    assert result == {"success": True, "error": None, "site": site}
    mock_cursor.execute.assert_called_once_with("SELECT id, url, is_active, added_at FROM sites WHERE id = %s", (1,))
    mock_connection.close.assert_called_once()


def test_get_site_not_found(mock_connection, mock_cursor):
    mock_cursor.fetchone.return_value = None

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_site(999)

    assert result["success"] is False
    assert result["error"] == "site_not_found"
    mock_connection.close.assert_called_once()


def test_get_site_db_error(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("boom")

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_site(1)

    assert result["error"] == "db_select_failed"
    mock_connection.close.assert_called_once()


def test_get_chart_series_selects_only_chart_fields_with_limit(mock_connection, mock_cursor):
    rows = [{"scan_id": 2, "status_code": 200, "duration_ms": 10, "scanned_at": "t2"}]
    mock_cursor.fetchall.return_value = rows

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_chart_series(1)

    assert result == {"success": True, "error": None, "scans": rows}
    query, values = mock_cursor.execute.call_args.args
    assert "SELECT id AS scan_id, status_code, duration_ms, scanned_at FROM scans" in query
    assert "ORDER BY id DESC LIMIT %s" in query
    assert values == (1, database.SITE_DETAILS_MAX_SCANS)


def test_get_chart_series_db_error(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("boom")

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_chart_series(1)

    assert result["success"] is False
    assert result["error"] == "db_select_failed"
    assert result["scans"] == []


def test_get_scan_history_reads_one_page_and_its_broken_links(
    mock_connection, mock_cursor, mock_mongo_collection, monkeypatch
):
    monkeypatch.setenv("MONGO_DB", "mydb")
    monkeypatch.setenv("MONGO_CL", "mycol")
    mock_cursor.fetchall.return_value = [_scan_row(102), _scan_row(101), _scan_row(100)]
    client, collection = mock_mongo_collection
    collection.find.return_value = [
        {"my_sql_scan_id": 101, "broken_links": [{"url": "http://b.com", "status": 404}]},
        {"my_sql_scan_id": 100},   # document without "broken_links"
    ]

    with patch("core.database.get_connection", return_value=mock_connection), \
         patch("core.database.pymongo.MongoClient", return_value=client):
        result = database.get_scan_history(1, offset=30, limit=170)

    query, values = mock_cursor.execute.call_args.args
    assert "ORDER BY id DESC LIMIT %s OFFSET %s" in query
    assert values == (1, 170, 30)
    collection.find.assert_called_once_with({"my_sql_scan_id": {"$in": [102, 101, 100]}})
    assert result["success"] is True
    assert result["links_unavailable"] is False
    assert result["scans"][0]["broken_links"] == []                      # no Mongo doc
    assert result["scans"][1]["broken_links"] == [{"url": "http://b.com", "status": 404}]
    assert result["scans"][2]["broken_links"] == []                      # doc without the key
    assert result["scans"][0]["title"] == "T"
    mock_connection.close.assert_called_once()


def test_get_scan_history_empty_page_skips_mongo(mock_connection, mock_cursor):
    mock_cursor.fetchall.return_value = []

    with patch("core.database.get_connection", return_value=mock_connection), \
         patch("core.database.pymongo.MongoClient") as mock_client_cls:
        result = database.get_scan_history(1, offset=0, limit=30)

    assert result == {"success": True, "error": None, "links_unavailable": False, "scans": []}
    mock_client_cls.assert_not_called()


def test_get_scan_history_mongo_down_marks_links_unavailable(mock_connection, mock_cursor):
    mock_cursor.fetchall.return_value = [_scan_row(100)]

    with patch("core.database.get_connection", return_value=mock_connection), \
         patch("core.database.pymongo.MongoClient", side_effect=Exception("mongo down")):
        result = database.get_scan_history(1, offset=0, limit=30)

    assert result["success"] is True
    assert result["links_unavailable"] is True
    assert result["scans"][0]["broken_links"] == []


def test_get_scan_history_db_error(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("boom")

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_scan_history(1, offset=0, limit=30)

    assert result["success"] is False
    assert result["error"] == "db_select_failed"
    mock_connection.close.assert_called_once()


def test_delete_old_scans_deletes_in_batches_from_mongo_then_mysql(
    mock_connection, mock_cursor, mock_mongo_collection, monkeypatch
):
    monkeypatch.setenv("MONGO_DB", "mydb")
    monkeypatch.setenv("MONGO_CL", "mycol")
    client, collection = mock_mongo_collection
    mock_cursor.fetchall.side_effect = [[(1,), (2,)], [(3,)]]   # a full batch of 2, then the rest

    with patch("core.database.get_connection", return_value=mock_connection), \
         patch("core.database.pymongo.MongoClient", return_value=client):
        result = database.delete_old_scans(90, batch_size=2)

    assert result == {"success": True, "error": None, "deleted": 3}
    assert [c.args[0] for c in collection.delete_many.call_args_list] == [
        {"my_sql_scan_id": {"$in": [1, 2]}}, {"my_sql_scan_id": {"$in": [3]}},
    ]
    select_query, select_values = mock_cursor.execute.call_args_list[0].args
    assert "scanned_at < NOW() - INTERVAL %s DAY" in select_query
    assert select_values == (90, 2)
    mock_cursor.execute.assert_any_call("DELETE FROM scans WHERE id IN (%s, %s)", [1, 2])
    mock_cursor.execute.assert_any_call("DELETE FROM scans WHERE id IN (%s)", [3])
    assert mock_connection.commit.call_count == 2
    mock_connection.close.assert_called_once()


def test_delete_old_scans_nothing_to_delete(mock_connection, mock_cursor, mock_mongo_collection):
    client, collection = mock_mongo_collection
    mock_cursor.fetchall.return_value = []

    with patch("core.database.get_connection", return_value=mock_connection), \
         patch("core.database.pymongo.MongoClient", return_value=client):
        result = database.delete_old_scans(90)

    assert result == {"success": True, "error": None, "deleted": 0}
    collection.delete_many.assert_not_called()
    mock_connection.commit.assert_not_called()


def test_delete_old_scans_keeps_mysql_rows_when_mongo_fails(mock_connection, mock_cursor, mock_mongo_collection):
    client, collection = mock_mongo_collection
    mock_cursor.fetchall.return_value = [(1,)]
    collection.delete_many.side_effect = Exception("mongo down")

    with patch("core.database.get_connection", return_value=mock_connection), \
         patch("core.database.pymongo.MongoClient", return_value=client):
        result = database.delete_old_scans(90)

    assert result["success"] is False
    assert result["error"] == "db_delete_failed"
    assert not any("DELETE" in c.args[0] for c in mock_cursor.execute.call_args_list)
    mock_connection.commit.assert_not_called()


def test_delete_site_success(mock_connection, mock_cursor):
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.delete_site(1)

    assert result["success"] is True
    mock_cursor.execute.assert_called_once_with(
        "DELETE FROM sites WHERE sites.id = %s", (1,)
    )
    mock_connection.commit.assert_called_once()
    mock_connection.close.assert_called_once()


def test_delete_site_failure(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("fail")
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.delete_site(1)

    assert result["success"] is False
    assert result["error"] == "db_delete_failed"
    mock_connection.commit.assert_not_called()
    mock_connection.close.assert_called_once()


def test_toggle_site_active_failure(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("fail")
    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.toggle_site_active(1)

    assert result["success"] is False
    assert result["error"] == "db_update_failed"


def test_check_mysql_connection_success(mock_connection):
    with patch("core.database.get_connection", return_value=mock_connection):
        assert database.check_mysql_connection() is True
    mock_connection.ping.assert_called_once_with(reconnect=True)
    mock_connection.close.assert_called_once()


def test_check_mysql_connection_failure():
    with patch("core.database.get_connection", side_effect=Exception("down")):
        assert database.check_mysql_connection() is False

def test_check_mongo_connection_success():
    mock_client = MagicMock()
    with patch("core.database.pymongo.MongoClient", return_value=mock_client):
        assert database.check_mongo_connection() is True
    mock_client.admin.command.assert_called_once_with("ping")
    mock_client.close.assert_not_called()   # the shared client stays open


def test_check_mongo_connection_failure():
    with patch("core.database.pymongo.MongoClient", side_effect=Exception("down")):
        assert database.check_mongo_connection() is False

def test_toggle_site_active_success_when_deactivating(mock_connection, mock_cursor):
    mock_cursor.fetchone.return_value = (True,)

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.toggle_site_active(1)

    assert result["success"] is True
    assert mock_cursor.execute.call_count == 2
    mock_cursor.execute.assert_any_call("SELECT is_active FROM sites WHERE id = %s", (1,))
    mock_cursor.execute.assert_any_call(
        "UPDATE sites SET is_active = NOT is_active WHERE sites.id = %s", (1,)
    )
    mock_connection.commit.assert_called_once()


def test_toggle_site_active_success_when_activating_below_limit(mock_connection, mock_cursor):
    mock_cursor.fetchone.side_effect = [(False,), (0,)]   # is_active, then COUNT of active sites

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.toggle_site_active(1)

    assert result["success"] is True
    mock_cursor.execute.assert_any_call("SELECT COUNT(*) FROM sites WHERE is_active = TRUE")
    mock_connection.commit.assert_called_once()


def test_toggle_site_active_blocks_activation_when_limit_reached(mock_connection, mock_cursor):
    mock_cursor.fetchone.side_effect = [(False,), (5,)]

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.toggle_site_active(1)

    assert result["success"] is False
    assert result["error"] == "total_active_links_reached"
    mock_connection.commit.assert_not_called()
    assert mock_cursor.execute.call_count == 2   # SELECT is_active + COUNT, no UPDATE


def test_toggle_site_active_deactivates_even_when_limit_reached(mock_connection, mock_cursor):
    mock_cursor.fetchone.return_value = (True,)

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.toggle_site_active(1)

    assert result["success"] is True
    mock_connection.commit.assert_called_once()
    assert mock_cursor.execute.call_count == 2   # no COUNT when deactivating


def test_toggle_site_active_site_not_found(mock_connection, mock_cursor):
    mock_cursor.fetchone.return_value = None

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.toggle_site_active(999)

    assert result["success"] is False
    assert result["error"] == "site_not_found"
    mock_connection.commit.assert_not_called()
    assert mock_cursor.execute.call_count == 1


def test_toggle_site_active_db_error_on_select(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("db down")

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.toggle_site_active(1)

    assert result["success"] is False
    assert result["error"] == "db_update_failed"


def test_toggle_site_active_db_error_on_update(mock_connection, mock_cursor):
    mock_cursor.fetchone.return_value = (True,)
    mock_cursor.execute.side_effect = [None, Exception("update failed")]

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.toggle_site_active(1)

    assert result["success"] is False
    assert result["error"] == "db_update_failed"

@patch("core.database.get_connection")
def test_toggle_site_pin_success(mock_get_connection):
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = (0,)  # is_pinned = False
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_get_connection.return_value = mock_conn

    result = database.toggle_site_pin(1)

    assert result["success"] is True
    assert result["error"] is None
    mock_conn.commit.assert_called_once()
    mock_conn.close.assert_called_once()

@patch("core.database.get_connection")
def test_toggle_site_pin_executes_update_query(mock_get_connection):
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = (1,)
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_get_connection.return_value = mock_conn

    database.toggle_site_pin(4)

    mock_cursor.execute.assert_any_call("UPDATE sites SET is_pinned = NOT is_pinned WHERE sites.id = %s", (4,))

@patch("core.database.get_connection")
def test_toggle_site_pin_site_not_found(mock_get_connection):
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = None  # сайту не існує
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_get_connection.return_value = mock_conn

    result = database.toggle_site_pin(999)

    assert result["success"] is False
    assert result["error"] == "site_not_found"
    mock_conn.commit.assert_not_called()

@patch("core.database.get_connection")
def test_toggle_site_pin_db_error(mock_get_connection):
    mock_get_connection.side_effect = Exception("connection refused")

    result = database.toggle_site_pin(1)

    assert result["success"] is False
    assert result["error"] == "db_update_failed"

@patch("core.database.get_connection")
def test_get_sites_includes_is_pinned_field(mock_get_connection):
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.fetchall.return_value = [
        (1, "https://example.com", True, True, 200, "Example", None),
    ]
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_get_connection.return_value = mock_conn

    result = database.get_sites()

    assert result["success"] is True
    site = result["result"][0]
    assert "is_pinned" in site
    assert site["is_pinned"] is True


@patch("core.database.get_connection")
def test_get_sites_is_pinned_false_by_default(mock_get_connection):
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.fetchall.return_value = [
        (2, "https://another.com", True, False, 404, "Another", None),
    ]
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_get_connection.return_value = mock_conn

    result = database.get_sites()

    assert result["result"][0]["is_pinned"] is False

def test_get_last_geolocation_returns_latest_successful_lookup(mock_connection, mock_cursor):
    row = {"ip": "1.2.3.4", "country": "UA", "city": "Kyiv", "org": "Org"}
    mock_cursor.fetchone.return_value = row

    with patch("core.database.get_connection", return_value=mock_connection):
        result = database.get_last_geolocation(7)

    assert result == row
    query, values = mock_cursor.execute.call_args.args
    assert "geo_error IS NULL" in query
    assert "country IS NOT NULL OR city IS NOT NULL" in query
    assert "ORDER BY id DESC LIMIT 1" in query
    assert values == (7,)
    mock_connection.close.assert_called_once()


def test_get_last_geolocation_returns_none_on_db_error(mock_connection, mock_cursor):
    mock_cursor.execute.side_effect = Exception("boom")

    with patch("core.database.get_connection", return_value=mock_connection):
        assert database.get_last_geolocation(7) is None
    mock_connection.close.assert_called_once()
