"""The GPS indexer must not lose fixes when Elasticsearch has a bad moment.

Entries read from the stream are pending until acked. The indexer used to read
only new entries (">") and let any ES error crash it, so a batch in flight
during an outage stayed pending forever and was never indexed.
"""

import pytest

from app.worker import gps_es_indexer as indexer

ENTRY = ("1-0", {"bus_id": "b", "ts": "2026-01-01T00:00:00+00:00", "lat": "23.7", "lng": "90.4"})


class _Stop(Exception):
    pass


class _FakeRedis:
    def __init__(self, replies):
        self.replies = list(replies)
        self.cursors: list[str] = []
        self.acked: list[str] = []

    async def xgroup_create(self, *a, **k):
        pass

    async def xreadgroup(self, group, consumer, streams, count, block):
        self.cursors.append(next(iter(streams.values())))
        if not self.replies:
            raise _Stop
        return self.replies.pop(0)

    async def xack(self, stream, group, *ids):
        self.acked.extend(ids)


async def test_a_failed_batch_is_retried_from_pending_then_new_entries_are_read(monkeypatch):
    r = _FakeRedis(
        [
            [("gps_ingest", [ENTRY])],  # "0": left pending by a previous crash
            [("gps_ingest", [ENTRY])],  # "0" again after the ES failure
            [("gps_ingest", [])],  # "0": backlog drained
        ]
    )
    calls = {"n": 0}

    async def _bulk(es, docs, raise_on_error):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("es down")
        return len(docs), []

    async def _no_sleep(_s):
        pass

    async def _ensure_index(_es):
        pass

    monkeypatch.setattr(indexer, "get_redis_client", lambda: r)
    monkeypatch.setattr(indexer, "get_es_client", lambda: None)
    monkeypatch.setattr(indexer, "ensure_gps_index", _ensure_index)
    monkeypatch.setattr(indexer, "async_bulk", _bulk)
    monkeypatch.setattr(indexer.asyncio, "sleep", _no_sleep)

    with pytest.raises(_Stop):
        await indexer.run()

    assert r.acked == ["1-0"]  # acked once, after the retry succeeded
    assert r.cursors == ["0", "0", "0", ">"]


def test_an_unparseable_entry_is_dropped_not_fatal():
    assert indexer._docs([("2-0", {"bus_id": "b"}), ENTRY]) == [indexer._to_doc(*ENTRY)]
