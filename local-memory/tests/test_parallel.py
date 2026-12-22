"""mcp 2.x runs tool calls on several threads, all sharing one Store."""

import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from wingman_memory import server
from wingman_memory.store import Store


def test_parallel_saves_each_get_their_own_id_back(tmp_path):
    s = Store(tmp_path / "m.db")

    def work(i):
        saved = s.add(f"note {i}", ["t"])
        s.search("note")
        s.list(limit=5)
        s.stats()
        return i, saved

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(work, range(400)))
    assert all(saved["note"] == f"note {i}" for i, saved in results)
    assert len({saved["id"] for _, saved in results}) == 400
    assert s.stats()["memories"] == 400


def test_parallel_first_calls_share_one_store(tmp_path, monkeypatch):
    made = []

    class SlowStore(Store):
        def __init__(self):
            made.append(1)
            time.sleep(0.05)
            super().__init__(tmp_path / "m.db")

    monkeypatch.setattr(server, "_store", None)
    monkeypatch.setattr(server, "Store", SlowStore)
    with ThreadPoolExecutor(8) as pool:
        stores = list(pool.map(lambda _: server.store(), range(8)))
    assert len(made) == 1 and len({id(x) for x in stores}) == 1


def test_parallel_pushes_do_not_overlap(tmp_path, monkeypatch):
    running, overlaps = [], []

    def fake_push(store, ids, force=False):
        overlaps.append(len(running))
        running.append(1)
        time.sleep(0.02)
        running.pop()
        return {}

    monkeypatch.setattr(server, "_store", Store(tmp_path / "m.db"))
    monkeypatch.setattr(server.sync, "push", fake_push)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: server.wingman_push(), range(8)))
    assert overlaps == [0] * 8


def test_a_failed_write_does_not_block_later_saves(tmp_path):
    # Two apps share one file by default, so each has its own connection to it.
    a, b = Store(tmp_path / "m.db"), Store(tmp_path / "m.db")
    with pytest.raises(OverflowError):
        a.delete(10**20)
    assert a.db.in_transaction is False
    a.list()
    b.add("from the other app")
    assert a.add("still works")["note"] == "still works"
    assert [m["note"] for m in a.list()] == ["still works", "from the other app"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_a_new_memory_file_is_private(tmp_path):
    path = tmp_path / "new" / "m.db"
    Store(path).add("x")
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
