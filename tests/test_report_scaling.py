from cppgraph.query import Query
from cppgraph.store import Store


def test_seek_and_incremental_evidence(tmp_path):
    db = tmp_path / "graph.db"
    records = [dict(src="f", ref_name=f"ref{i}", file="shared.h", line=i // 6, col=2,
                    tu=f"t{i%3}.c", category=("external", "indirect")[i % 2])
               for i in range(3200)]
    with Store(db, create=True) as store:
        store.insert_unresolved_calls(records)
        store.refresh_call_reports()
        store.commit()
        expected = [r[0] for r in store.con.execute(
            "SELECT ref_name FROM unresolved_calls ORDER BY file,line,col,tu,rowid")]
        assert store.con.execute("SELECT count(*) FROM uc_seek").fetchone()[0] >= 3
        original = store.con.total_changes
        rows = [r for r in records if r["tu"] == "t0.c"]
        store.insert_unresolved_calls(rows, replace_tu="t0.c")
        store.commit()
        assert original == store.con.total_changes
    q = Query(db)
    try:
        for offset in (0, 1023, 1027, 2059, 3198, 3200):
            raw = q.unresolved(group_by="none", limit=11, cursor=offset, detail="summary")
            names = [s.split(" -> ")[1].split(" ")[0] for s in raw.splitlines() if s.startswith("- [")]
            assert names == expected[offset:offset+11]
    finally:
        q.close()

    with Store(db, create=True) as store:
        store.begin()
        store.insert_unresolved_calls([dict(rows[0], category="unknown")], replace_tu="t0.c")
        store.commit()
        assert store.con.execute("SELECT sum(hits) FROM uc_facts").fetchone()[0] == 3200-len(rows)+1
        assert store.con.execute("SELECT count(*) FROM uc_facts WHERE category='unknown'").fetchone()[0] == 1
        store.begin()
        store.delete_tu("t0.c")
        store.refresh_call_reports()
        store.rollback()
        assert store.con.execute("SELECT sum(hits) FROM uc_locations").fetchone()[0] == 3200-len(rows)+1
