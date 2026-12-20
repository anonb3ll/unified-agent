"""Planner statistics refresh (task #2993)."""

import pytest

from unified_agent import planner_stats, storage

_QUERY = "SELECT id FROM probe WHERE channel=? AND org_id IS ? ORDER BY id DESC LIMIT 1"


def _plan(conn) -> str:
    rows = conn.execute("EXPLAIN QUERY PLAN " + _QUERY, ("c7", None)).fetchall()
    return " | ".join(r[3] for r in rows)


def _seed() -> None:
    conn = storage.connect(scoped=False)
    try:
        conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY, channel TEXT, org_id TEXT)")
        conn.execute("CREATE INDEX probe_channel ON probe(channel)")
        conn.execute("CREATE INDEX probe_org ON probe(org_id)")
        # Like event_log: every org is NULL, channels are selective.
        conn.executemany(
            "INSERT INTO probe(channel, org_id) VALUES (?, NULL)",
            [(f"c{i % 200}",) for i in range(4000)],
        )
        conn.commit()
    finally:
        conn.close()


def test_refresh_writes_stats_that_steer_off_the_unselective_index(isolated_env):
    _seed()

    assert planner_stats.refresh() is True

    conn = storage.connect(scoped=False)
    try:
        stats = dict(conn.execute("SELECT idx, stat FROM sqlite_stat1 WHERE tbl='probe'"))
        assert {"probe_channel", "probe_org"} <= stats.keys()
        plan = _plan(conn)
    finally:
        conn.close()
    assert "probe_channel" in plan, plan
    assert "probe_org" not in plan, plan


def test_refresh_never_raises_when_the_store_cannot_open(isolated_env, monkeypatch):
    def broken(**_kw):
        raise OSError("no store")

    monkeypatch.setattr(storage, "connect", broken)
    assert planner_stats.refresh() is False


def test_refresh_interval_can_be_disabled(monkeypatch):
    monkeypatch.setenv("UA_PLANNER_STATS_REFRESH_S", "0")
    assert planner_stats.refresh_interval_s() == 0
    assert planner_stats.start() is False
    monkeypatch.setenv("UA_PLANNER_STATS_REFRESH_S", "junk")
    assert planner_stats.refresh_interval_s() == planner_stats.DEFAULT_REFRESH_S


def test_start_refreshes_in_the_caller_before_the_thread_starts(monkeypatch):
    events = []

    class FakeThread:
        def __init__(self, **_kw):
            pass

        def start(self):
            events.append("thread")

    monkeypatch.delenv("UA_PLANNER_STATS_REFRESH_S", raising=False)
    monkeypatch.setattr(planner_stats, "_started_pid", None)
    monkeypatch.setattr(planner_stats, "refresh", lambda: events.append("refresh"))
    monkeypatch.setattr(planner_stats.threading, "Thread", FakeThread)

    assert planner_stats.start() is True
    assert planner_stats.start() is False
    assert events == ["refresh", "thread"]


def test_periodic_loop_waits_an_interval_before_refreshing(monkeypatch):
    events = []

    def sleep(seconds):
        if events:
            raise KeyboardInterrupt
        events.append(seconds)

    monkeypatch.setattr(planner_stats.time, "sleep", sleep)
    monkeypatch.setattr(planner_stats, "refresh", lambda: events.append("refresh"))

    with pytest.raises(KeyboardInterrupt):
        planner_stats._loop(60)
    assert events == [60, "refresh"]
