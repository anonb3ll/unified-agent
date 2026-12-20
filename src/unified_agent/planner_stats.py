"""Keep SQLite's query-planner statistics current on the hub (task #2993).

Without ``sqlite_stat1`` the planner guesses index selectivity. For lookups
written as ``org_id IS ?`` it picked ``idx_event_log_org_id``, where nearly
every row has a NULL org, over ``idx_event_log_channel``. Each
``agent_lifecycle._latest`` call then read ~700k event rows (0.3-0.5 s, inside
write transactions). The hub ran at one full core for days, and other writers
hit "database is locked". With statistics present the same queries take under
a millisecond.

The hub therefore runs ``PRAGMA optimize`` at startup, before it serves, and
every few hours after that, as SQLite recommends for long-lived processes. ``analysis_limit`` bounds each
ANALYZE to a sample of rows, so a refresh costs about a second, not a full
table scan. Set ``UA_PLANNER_STATS_REFRESH_S=0`` to turn the refresh off.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time

from . import storage

log = logging.getLogger(__name__)

# Rows sampled per index by ANALYZE; SQLite suggests 100-1000 for this use.
ANALYSIS_LIMIT = 1000
DEFAULT_REFRESH_S = 6 * 3600
# 0x10000: consider every table, not only those this connection has used.
# 0x00002: run ANALYZE where statistics are missing or stale.
OPTIMIZE_MASK = 0x10002

_lock = threading.Lock()
_started_pid: int | None = None


def refresh_interval_s() -> int:
    raw = os.environ.get("UA_PLANNER_STATS_REFRESH_S", "").strip()
    if not raw:
        return DEFAULT_REFRESH_S
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_REFRESH_S


def refresh() -> bool:
    """Bring planner statistics up to date. Never raises; returns success."""
    try:
        conn = storage.connect(scoped=False)
    except Exception:  # noqa: BLE001 - a maintenance pass must never break the hub
        log.warning("planner stats: cannot open the store", exc_info=True)
        return False
    try:
        conn.execute(f"PRAGMA analysis_limit={ANALYSIS_LIMIT}")
        conn.execute(f"PRAGMA optimize={OPTIMIZE_MASK:#x}")
        conn.commit()
        return True
    except sqlite3.Error:
        log.warning("planner stats: PRAGMA optimize failed", exc_info=True)
        return False
    finally:
        conn.close()


def _loop(interval_s: int) -> None:
    while True:
        time.sleep(interval_s)
        refresh()


def start() -> bool:
    """Refresh now, then every interval, once per process. Returns whether it started.

    The first pass runs in the caller's thread. The hub calls this before it
    serves, so that pass never holds the write lock against live requests. The
    daemon thread that repeats it ends with the process.
    """
    global _started_pid
    interval_s = refresh_interval_s()
    if interval_s == 0:
        return False
    with _lock:
        if _started_pid == os.getpid():
            return False
        refresh()
        threading.Thread(
            target=_loop, args=(interval_s,), name="ua-planner-stats", daemon=True
        ).start()
        _started_pid = os.getpid()
    return True
