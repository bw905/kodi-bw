import json
import sqlite3
from datetime import datetime
from time import time

import xbmc
import xbmcvfs

CACHE_DB_VFS = "special://profile/addon_data/plugin.video.umbrella/cache.db"
TTL_BOOST_SECONDS = 30 * 86400
REFRESH_AGE_SECONDS = 3600
CHECK_INTERVAL_SECONDS = 1800

TARGET_TARGETS = (
    (
        "Episodes.trakt_episodes_list%",
        "plugin://plugin.video.umbrella/?action=calendar&url=mycalendarRecent&folderName=Recent+Episodes",
    ),
    (
        "TVshows.trakt_tvshow_progress%",
        "plugin://plugin.video.umbrella/?action=shows_progress&url=progresstv&folderName=Progress+Shows",
    ),
)

_META_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS umbrestuary_cache_meta "
    "(key TEXT PRIMARY KEY, real_date INTEGER, built_day TEXT)"
)


def _get_cache_db_path():
    path = xbmcvfs.translatePath(CACHE_DB_VFS)
    if not path or not xbmcvfs.exists(path):
        return None
    return path


def _today_str():
    return datetime.now().strftime("%Y-%m-%d")


def _connect(db_path, timeout=2.0):
    con = sqlite3.connect(db_path, timeout=timeout)
    con.execute("PRAGMA busy_timeout = 2000")
    return con


def ensure_boot_cache_ttl():
    """Record genuine cache timestamps and extend TTL so cold boots hit SQLite."""
    db_path = _get_cache_db_path()
    if not db_path:
        return
    now = int(time())
    today = _today_str()
    boosted_date = now + TTL_BOOST_SECONDS
    con = None
    try:
        con = _connect(db_path, timeout=2.0)
        has_cache = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cache'"
        ).fetchone()
        if not has_cache:
            return
        con.execute(_META_SCHEMA)
        for prefix, _ in TARGET_TARGETS:
            rows = con.execute(
                "SELECT key, date FROM cache WHERE key LIKE ?", (prefix,)
            ).fetchall()
            for key, cur_date in rows:
                cur_date = int(cur_date or 0)
                if cur_date <= now + 3600:
                    real_date = cur_date if cur_date > 0 else now
                    con.execute(
                        "INSERT OR REPLACE INTO umbrestuary_cache_meta "
                        "(key, real_date, built_day) VALUES (?, ?, ?)",
                        (key, real_date, today),
                    )
                if cur_date < now + 86400:
                    con.execute(
                        "UPDATE cache SET date = ? WHERE key = ?",
                        (boosted_date, key),
                    )
        con.commit()
    except Exception as exc:
        xbmc.log(f"###Umbrestuary: ensure_boot_cache_ttl skipped: {exc}", xbmc.LOGINFO)
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def _find_stale_keys(db_path, prefix):
    now = int(time())
    today = _today_str()
    con = None
    try:
        con = _connect(db_path, timeout=2.0)
        has_cache = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cache'"
        ).fetchone()
        if not has_cache:
            return []
        con.execute(_META_SCHEMA)
        rows = con.execute(
            "SELECT c.key, c.date, m.real_date, m.built_day "
            "FROM cache c LEFT JOIN umbrestuary_cache_meta m ON c.key = m.key "
            "WHERE c.key LIKE ?",
            (prefix,),
        ).fetchall()
        stale = []
        for key, cur_date, real_date, built_day in rows:
            effective_date = int(real_date) if real_date is not None else int(cur_date or 0)
            if (now - effective_date) > REFRESH_AGE_SECONDS or built_day != today:
                stale.append(key)
        return stale
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def _expire_keys(db_path, keys):
    con = None
    try:
        con = _connect(db_path, timeout=2.0)
        for key in keys:
            con.execute("UPDATE cache SET date = 0 WHERE key = ?", (key,))
        con.commit()
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def _refresh_plugin_directory(plugin_url):
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "Files.GetDirectory",
            "params": {"directory": plugin_url, "properties": ["title"]},
            "id": 1,
        }
    )
    xbmc.executeJSONRPC(payload)


def refresh_stale_caches_once(monitor):
    """Refresh stale Umbrella calendar/progress cache rows in the background."""
    if xbmc.Player().isPlaying():
        return
    db_path = _get_cache_db_path()
    if not db_path:
        return
    for prefix, plugin_url in TARGET_TARGETS:
        if monitor.abortRequested():
            return
        try:
            stale_keys = _find_stale_keys(db_path, prefix)
            if not stale_keys:
                continue
            xbmc.log(
                f"###Umbrestuary: background cache refresh for {prefix}",
                xbmc.LOGINFO,
            )
            _expire_keys(db_path, stale_keys)
            _refresh_plugin_directory(plugin_url)
            ensure_boot_cache_ttl()
        except Exception as exc:
            xbmc.log(
                f"###Umbrestuary: background cache refresh failed for {prefix}: {exc}",
                xbmc.LOGINFO,
            )
        if monitor.waitForAbort(2):
            return


def background_cache_maintenance():
    """Periodically keep Umbrella home widget caches warm without slowing boot."""
    monitor = xbmc.Monitor()
    if monitor.waitForAbort(20):
        return
    while not monitor.abortRequested():
        refresh_stale_caches_once(monitor)
        if monitor.waitForAbort(CHECK_INTERVAL_SECONDS):
            return
