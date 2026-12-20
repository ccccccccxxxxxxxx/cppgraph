import json
import os
from pathlib import Path

import pytest

from cppgraph.indexer import index_project, status
from cppgraph.mcp_server import _handle
from cppgraph.query import Query
from cppgraph.store import Store


def compile_db(project, names):
    entries = [
        {"directory": str(project), "file": name, "arguments": ["clang++", "-c", name]}
        for name in names
    ]
    (project / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")


def index(project, db="graph.db", **options):
    return index_project(str(project), db_path=str(project / db), jobs=1, quiet=True, **options)


@pytest.fixture
def project(tmp_path):
    p = tmp_path / "project #1 %23 空格"
    p.mkdir()
    compile_db(p, ["a.cpp", "b.cpp"])
    (p / "api.h").write_text("int api(int);\nint headerOnly();\n")
    (p / "a.cpp").write_text(
        '#include "api.h"\nint api(int x){return x;}\nint oldName(){return api(2);}\n'
    )
    (p / "b.cpp").write_text('#include "api.h"\nint caller(){int x=3; return api(x);}\n')
    assert index(p)["success"] == 2
    return p


def snapshot(path):
    with Store(path) as store:
        assert Path(store.con.execute("PRAGMA database_list").fetchone()[2]).samefile(path)
        assert not store.con.execute("PRAGMA foreign_key_check").fetchall()
        out = {
            table: sorted(tuple(r) for r in store.con.execute(f"SELECT * FROM {table}"))
            for table in ("nodes", "nodes_fts", "edges", "includes", "unresolved_calls")
        }
        out["ref_targets"] = sorted(tuple(r) for r in store.con.execute(
            "SELECT k.value,t.name,t.qualified,t.kind FROM ref_targets t "
            "JOIN text_ids k ON k.id=t.id"))
        # symbol_refs stores integer target/file ids and dense owner ids. Expand
        # them back to text for the snapshot and compare owner path sets.
        units = {int(r[0]): r[1] for r in store.con.execute(
            "SELECT id,path FROM translation_units")}
        refs = []
        for target, file, line, col, owners in store.con.execute(
                "SELECT k.value,f.value,r.line,r.col,r.owners FROM symbol_refs r "
                "JOIN text_ids k ON k.id=r.target_id "
                "JOIN text_ids f ON f.id=r.file_id"):
            for uid in owners.split(","):
                if uid:
                    refs.append((target, file, line, col, units[int(uid)]))
        out["symbol_refs"] = sorted(refs)
        # The owner columns store dense TU ids. Compare the actual owner path
        # sets so a renumbering TU id does not create a false diff.
        nv = []
        for node_id, payload, owners in store.con.execute(
                "SELECT node_id,payload,owners FROM node_variants"):
            paths_ = tuple(sorted(units[int(x)] for x in str(owners).split(",") if x))
            nv.append((node_id, payload, paths_))
        out["node_variants"] = sorted(nv)
        return out


def evidence_snapshot(path):
    """All user-visible evidence, not just the legacy graph tables."""
    out = snapshot(path)
    with Store(path) as store:
        out["diagnostics"] = sorted(tuple(r) for r in store.con.execute(
            "SELECT tu,severity,file,line,col,message,extras,origin FROM diagnostics"))
        out["translation_units"] = sorted(tuple(r) for r in store.con.execute(
            "SELECT path,state,diagnostics FROM translation_units"))
        out["files"] = sorted(tuple(r) for r in store.con.execute(
            "SELECT path,size,sha,args_digest,synthetic,source_set FROM files"))
        for table in ("uc_facts", "uc_locations", "uc_seek"):
            if store._has_table(table):
                out[table] = sorted(tuple(r) for r in store.con.execute(
                    f"SELECT * FROM {table}"))
        return out


def assert_fresh(project):
    index(project, "fresh.db")
    assert evidence_snapshot(project / "graph.db") == evidence_snapshot(project / "fresh.db")


@pytest.mark.parametrize("change", ["rename", "remove", "delete", "entry", "header", "empty"])
def test_incremental_matches_fresh(project, change):
    src = project / "a.cpp"
    if change == "rename":
        src.write_text(src.read_text().replace("oldName", "replacementName"))
    elif change == "remove":
        src.write_text('#include "api.h"\n')
    elif change == "delete":
        src.unlink()
    elif change == "entry":
        compile_db(project, ["b.cpp"])
    elif change == "header":
        (project / "api.h").write_text("int api(int);\n")
    else:
        compile_db(project, [])
    index(project)
    with Store(project / "graph.db") as store:
        if change == "header":
            assert not store.search("headerOnly")
        else:
            assert not store.search("oldName")
        if change in ("remove", "delete", "entry"):
            api = store.resolve("api")[0]
            assert not api["is_def"] and api["file"].endswith("api.h")
    assert_fresh(project)


def test_deleted_header(project):
    header = project / "api.h"
    original = header.read_text()
    header.unlink()
    result = index(project)
    assert result["dirty"] == 2 and result["partial"] == 2
    assert_fresh(project)
    assert index(project)["dirty"] == 0
    header.write_text(original)
    assert index(project)["success"] == 2
    assert index(project)["dirty"] == 0
    index(project, "restored.db")
    assert snapshot(project / "graph.db") == snapshot(project / "restored.db")


def test_diagnostics_persist_and_clear(project):
    src = project / "a.cpp"
    original = src.read_text()
    src.write_text(original + "int broken(){return missingFunction();}\n")
    result = index(project)
    assert result["partial"] == 1 and not result["failed"]
    assert "missingFunction" in str(result["errors"])
    index(project)
    db = str(project / "graph.db")
    q = Query(db, project=str(project))
    try:
        assert "1 partial" in q.status() and "missingFunction" in q.status()
        request = {"method": "tools/call", "id": 1, "params": {
            "name": "cppgraph_search", "arguments": {"query": "api"}
        }}
        assert "incomplete or stale" in _handle(q, request)["result"]["content"][0]["text"]
        src.write_text(original)
        index(project)
        assert "missingFunction" not in q.status()
        assert "incomplete or stale" not in _handle(q, request)["result"]["content"][0]["text"]
        before = snapshot(project / "graph.db")
        result = index(project, force=True, max_file_mb=0.00001)
        assert result["failed"] == 2
        assert snapshot(project / "graph.db") == before
        assert status(str(project), db)["failed"] == 2
        assert index(project)["success"] == 2
        assert status(str(project), db)["failed"] == 0
    finally:
        q.close()


def test_rollback_after_removal(project, monkeypatch):
    before = snapshot(project / "graph.db")
    compile_db(project, ["b.cpp"])

    def fail(store):
        raise RuntimeError("simulated write failure")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "gc", fail)
        with pytest.raises(RuntimeError, match="simulated write failure"):
            index(project)
    assert snapshot(project / "graph.db") == before
    index(project)
    assert_fresh(project)


def test_unreadable_compile_db_preserves_graph(project):
    before = snapshot(project / "graph.db")
    compile_db(project, ["b.cpp"])
    with pytest.raises(RuntimeError, match="cannot read compile DB"):
        index(project, compile_db=[str(project / "compile_commands.json"), str(project / "lost.json")])
    (project / "compile_commands.json").write_text('[{"file":"a.cpp"}]')
    with pytest.raises(RuntimeError, match="invalid compile command"):
        index(project)
    assert snapshot(project / "graph.db") == before


def test_legacy_rebuild(project):
    with Store(project / "graph.db", create=True) as store:
        store.con.execute("DELETE FROM meta WHERE key='extraction_version'")
        store.con.execute("CREATE TABLE node_tu(node_id TEXT,tu TEXT)")
        store.commit()
    (project / "a.cpp").write_text("int newSymbol(){return 42;}\n")
    assert index(project)["dirty"] == 2
    assert_fresh(project)


def test_shared_files_hashed_once(project, monkeypatch):
    from cppgraph import indexer
    original = indexer._sha256_file
    paths = []

    def counted(path):
        paths.append(Path(path).name)
        return original(path)

    monkeypatch.setattr(indexer, "_sha256_file", counted)
    index(project, "other.db")
    assert paths.count("api.h") == 1


def test_touch_header_only_hashes_once(project, monkeypatch):
    from cppgraph import indexer
    header = project / "api.h"
    stamp = header.stat().st_mtime + 5
    os.utime(header, (stamp, stamp))
    assert index(project)["dirty"] == 0
    monkeypatch.setattr(indexer, "_sha256_file", lambda path: pytest.fail(path))
    assert index(project)["dirty"] == 0
    assert status(str(project), str(project / "graph.db"))["stale"] == 0


def test_exclusion_cache_is_scoped_to_worker_settings(project):
    assert index(project, excludes=["api.h"])["success"] == 2
    with Store(project / "graph.db") as store:
        assert not store.search("headerOnly")
    assert index(project)["dirty"] == 2
    assert_fresh(project)


def test_chained_changes_match_fresh_evidence(project):
    (project / "c.cpp").write_text('#include "api.h"\nint extra(){return api(1);}\n', encoding="utf-8")
    compile_db(project, ["a.cpp", "b.cpp", "c.cpp"])
    result = index(project)
    assert result["failed"] == 0 and result["partial"] == 0
    assert_fresh(project)

    (project / "api.h").write_text("int api(int);\nint added(int);\n", encoding="utf-8")
    result = index(project)
    assert result["failed"] == 0 and result["partial"] == 0
    assert_fresh(project)

    compile_db(project, ["b.cpp", "c.cpp"])
    (project / "a.cpp").unlink()
    result = index(project)
    assert result["failed"] == 0 and result["partial"] == 0
    assert_fresh(project)


def test_rebuild_rollback_and_unrelated_db(project):
    import sqlite3
    db = project / "graph.db"
    with sqlite3.connect(db) as con:
        con.execute("UPDATE meta SET value='21' WHERE key='extraction_version'")
        count = con.execute("SELECT count(*) FROM nodes").fetchone()[0]
    with Store(db, create=True, begin_index=True) as store:
        assert not store.con.execute("SELECT 1 FROM nodes").fetchone()
        store.con.rollback()
    with sqlite3.connect(db) as con:
        assert con.execute("SELECT count(*) FROM nodes").fetchone()[0] == count > 0
        assert con.execute("SELECT value FROM meta WHERE key='extraction_version'").fetchone()[0] == "21"
    other = project / "unrelated.db"
    with sqlite3.connect(other) as con:
        con.execute("CREATE TABLE customers(id INTEGER)")
    with pytest.raises(ValueError, match="Not a cppgraph index"):
        Store(other, create=True)
    with sqlite3.connect(other) as con:
        assert con.execute("SELECT name FROM sqlite_master").fetchall() == [("customers",)]
