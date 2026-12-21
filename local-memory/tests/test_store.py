import pytest

from wingman_memory.store import Store


@pytest.fixture
def s(tmp_path):
    return Store(tmp_path / "m.db")


def test_add_get_list_delete(s):
    a = s.add("first note", ["Work", "work", " todo "])
    b = s.add("second note")
    assert a["tags"] == "todo,work"
    assert s.get(a["id"])["note"] == "first note"
    assert [m["id"] for m in s.list()] == [b["id"], a["id"]]
    assert [m["id"] for m in s.list(tag="work")] == [a["id"]]
    assert s.delete(a["id"]) is True
    assert s.get(a["id"]) is None
    assert s.delete(a["id"]) is False


def test_empty_note_rejected(s):
    with pytest.raises(ValueError):
        s.add("   ")


def test_search_ranks_by_overlap_and_survives_fts_syntax(s):
    s.add("the deploy script restarts the gateway")
    s.add("buy milk")
    target = s.add("mortgage calculator api for the estimate page")
    hits = s.search('mortgage "calculator" AND (api) -estimate*')
    assert hits and hits[0]["id"] == target["id"]
    assert s.search("") == []
    assert s.search("zzzz-nothing") == []


def test_search_updates_after_delete(s):
    m = s.add("unique-word-xyzzy here")
    assert s.search("xyzzy")
    s.delete(m["id"])
    assert s.search("xyzzy") == []


def test_token_budget_cuts_results(s):
    for i in range(20):
        s.add(f"budget item {i} " + "x" * 200)
    assert len(s.search("budget", limit=20, token_budget=60)) < 20
    assert len(s.search("budget", limit=20, token_budget=60)) >= 1


def test_context_newest_first_and_empty(s):
    assert s.context() == "(no memories yet)"
    s.add("old")
    s.add("new", ["t"])
    ctx = s.context()
    assert ctx.index("new") < ctx.index("old") and "(tags: t)" in ctx


def test_upsert_remote_dedupes(s):
    assert s.upsert_remote(7, "from wingman", None, "2026-12-21T00:00:00Z") is True
    assert s.upsert_remote(7, "from wingman", None, None) is False
    assert s.unpushed() == []  # pulled memories are never pushed back


def test_file_persists_across_instances(tmp_path):
    p = tmp_path / "m.db"
    Store(p).add("survives restart")
    assert Store(p).search("restart")[0]["note"] == "survives restart"


def test_tag_filter_is_exact_not_a_wildcard(s):
    s.add("a", ["x_y"])
    s.add("b", ["xzy"])
    assert [m["note"] for m in s.list(tag="x_y")] == ["a"]


def test_like_fallback_escapes_wildcards(s):
    s.fts = False  # exercise the path used when SQLite has no FTS5
    s.add("progress 50_percent")
    s.add("progress 50Xpercent")
    assert [m["note"] for m in s.search("50_percent")] == ["progress 50_percent"]
    assert s.search(" ".join(f"w{i}" for i in range(500))) == []  # long query capped, no error


def test_oversized_single_memory_is_cut_to_budget(s):
    s.add("x" * 100_000)
    out = s.context(token_budget=10)
    assert len(out) < 80 and out.endswith("…")


def test_rows_written_before_the_fts_index_are_indexed_on_open(tmp_path):
    import sqlite3

    from wingman_memory import store as store_mod

    path = tmp_path / "old.db"
    db = sqlite3.connect(path)  # a file written by a build without FTS5
    db.executescript(store_mod._SCHEMA)
    db.execute("INSERT INTO memories(note, tags, created_at) VALUES ('kept from before', '', 'x')")
    db.commit()
    db.close()
    s = Store(path)
    assert [m["note"] for m in s.search("before")] == ["kept from before"]
    assert s.delete(1) is True
    assert s.search("before") == []
