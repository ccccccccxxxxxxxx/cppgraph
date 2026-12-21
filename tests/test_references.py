"""Find All References: field/local references, CLI/MCP, and dataflow removal."""
import json
from contextlib import contextmanager

import pytest

from cppgraph.cli import main
from cppgraph.indexer import index_project
from cppgraph.mcp_server import TOOLS, call_tool
from cppgraph.query import Query


HEADER = """struct Payload { int value; };
struct Holder { Payload *ptr; };
"""

SOURCE = """#include "api.h"
static Holder h{};
void attach(Payload &d) {
    h.ptr = &d;
    int local = d.value;
    local++;
}
int read_value() {
    return h.ptr->value;
}
void run(Payload &p) {
    attach(p);
}
"""


@contextmanager
def indexed(tmp_path, files=None):
    proj = tmp_path / "refs-proj"
    proj.mkdir(exist_ok=True)
    files = files or {"api.h": HEADER, "use.cpp": SOURCE}
    entries = []
    for name, body in files.items():
        path = proj / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        if path.suffix == ".cpp":
            entries.append({
                "directory": str(proj), "file": name,
                "arguments": ["clang++", "-std=c++17", "-I", str(proj), "-c", name],
            })
    (proj / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")
    result = index_project(str(proj), quiet=True, jobs=1, mode="standard")
    assert result["failed"] == 0 and result["partial"] == 0, result
    q = Query(result["db"], project=str(proj))
    try:
        yield q, proj, result
    finally:
        q.close()


def test_find_all_references_for_field_and_local(tmp_path):
    with indexed(tmp_path) as (q, proj, result):
        text = q.references("Holder::ptr")
        assert "References to Holder::ptr [field]: 2 reference site(s)" in text
        assert "h.ptr = &d;" in text
        assert "h.ptr->value;" in text
        assert "use.cpp:4:" in text and "use.cpp:9:" in text

        value = q.references("Payload::value")
        assert "2 reference site(s)" in value
        assert "d.value" in value and "h.ptr->value" in value

        local = q.references("local")
        assert "attach::local" in local
        assert "1 reference site(s)" in local and "local++;" in local

        attach = q.references("attach")
        assert "attach(p);" in attach


def test_references_cli_and_mcp(tmp_path, capsys):
    with indexed(tmp_path) as (q, proj, result):
        assert any(t["name"] == "cppgraph_references" for t in TOOLS)
        text = call_tool(q, "cppgraph_references", {"symbol": "Holder::ptr"})
        assert "References to Holder::ptr" in text and "use.cpp" in text

        assert main(["references", "Holder::ptr", "-p", str(proj)]) == 0
        out = capsys.readouterr().out
        assert "2 reference site(s)" in out and "h.ptr = &d;" in out
        assert not hasattr(q, "dataflow")
        assert "cppgraph_dataflow" not in {t["name"] for t in TOOLS}


def test_reference_sites_follow_incremental_changes(tmp_path):
    with indexed(tmp_path) as (q, proj, result):
        before = q.store.stats()["symbol_refs"]
        source = proj / "use.cpp"
        source.write_text(SOURCE + "\nvoid extra(Payload &p) { h.ptr = &p; }\n", encoding="utf-8")
        result = index_project(str(proj), quiet=True, jobs=1, mode="standard")
        assert result["dirty"] == 1
        q.close()
        q = Query(result["db"], project=str(proj))
        try:
            text = q.references("Holder::ptr")
            assert "3 reference site(s)" in text and "h.ptr = &p;" in text
            assert q.store.stats()["symbol_refs"] > before
        finally:
            q.close()


def test_reference_site_dedup_owners_and_partial_removal(tmp_path):
    files = {
        "shared.h": """extern int shared_value;
inline int read_shared() { return shared_value; }
""",
        "a.cpp": '#include "shared.h"\nint use_a() { return read_shared(); }\n',
        "b.cpp": '#include "shared.h"\nint use_b() { return read_shared(); }\n',
    }
    with indexed(tmp_path, files) as (q, proj, result):
        target_id = q.store.resolve("shared_value")[0]["id"]
        row = q.store.con.execute(
            "SELECT f.value AS file,r.line,r.col,r.owners FROM symbol_refs r "
            "JOIN text_ids f ON f.id=r.file_id JOIN text_ids k ON k.id=r.target_id "
            "WHERE k.value=? AND f.value LIKE '%shared.h'", (target_id,)).fetchone()
        assert row is not None and row["line"] == 2
        assert len(row["owners"].split(",")) == 2
        owner_text = row["owners"]
        assert q.store.stats()["symbol_refs"] == q.store.con.execute(
            "SELECT count(*) FROM symbol_refs").fetchone()[0]
        db = q.db_path

    from cppgraph.store import Store
    with Store(db, create=True) as store:
        paths = {int(r[0]): r[1] for r in store.con.execute(
            "SELECT id,path FROM translation_units")}
        owner_paths = [paths[int(x)] for x in owner_text.split(",")]
        assert any(p.endswith("a.cpp") for p in owner_paths)
        assert any(p.endswith("b.cpp") for p in owner_paths)
        store.delete_tu(next(p for p in owner_paths if p.endswith("a.cpp")))
        store.flush_references()
        left = store.con.execute(
            "SELECT r.owners FROM symbol_refs r JOIN text_ids f ON f.id=r.file_id "
            "JOIN text_ids k ON k.id=r.target_id WHERE k.value=? AND f.value LIKE '%shared.h'",
            (target_id,)).fetchone()
        assert left is not None
        assert [paths[int(x)] for x in left["owners"].split(",")][0].endswith("b.cpp")


def test_repeated_calls_keep_sites_and_file_names_across_tus(tmp_path):
    from cppgraph import extract
    extract.init_worker(None, str(tmp_path), [], 10)
    for name in ("first", "second"):
        header = tmp_path / f"{name}.h"
        header.write_text(f"inline int {name}(int i) {{ return i; }}\n")
        source = tmp_path / f"{name}.cpp"
        source.write_text(f'#include "{header.name}"\n'
                          f'int run() {{ return {name}(1) + {name}(2); }}\n')
        result = extract.parse_and_extract({"tu": str(source), "args": ["-std=c++17"]})
        assert not result["errors"]
        target, = [r for r in result["nodes"] if r["name"] == name]
        assert target["file"] == str(header)
        sites = {(r["file"], r["line"], r["col"]) for r in result["symbol_refs"]
                 if r["target"] == target["id"]}
        assert sites == {(str(source), 2, 20), (str(source), 2, 26 + len(name))}
        assert len([e for e in result["edges"] if e["dst"] == target["id"]]) == 2


@pytest.mark.parametrize("removed", [{1}, {1, 2}, {1, 2, 3, 4, 5}])
def test_remove_reference_owners_exact_ids(tmp_path, removed):
    from cppgraph.store import Store
    with Store(tmp_path / "owners.db", create=True) as store:
        rows = ["1", "11", "1,11", "11,1", "3,1,2,11", "2,3,4,5", "10,12"]
        store.con.executemany("INSERT INTO symbol_refs VALUES(1,2,?,1,?)", enumerate(rows))
        store._pending_removed_ref_units.update(removed)
        store.flush_references()
        expected = {i: ",".join(x for x in ids.split(",") if int(x) not in removed)
                    for i, ids in enumerate(rows)}
        assert dict(store.con.execute("SELECT line,owners FROM symbol_refs")) == {
            i: ids for i, ids in expected.items() if ids}


def test_cached_visitor_matches_binding_traversal(tmp_path, monkeypatch):
    from cppgraph import extract

    source = tmp_path / "callbacks.cpp"
    source.write_text("""
        void first() {}
        void second() {}
        void submit(void (*cb)()) { cb(); }
        void run(bool flag) { submit(flag ? first : second); first(); }
    """)
    extract.init_worker(None, str(tmp_path), [], 10)
    task = {"tu": str(source), "args": ["-std=c++17"]}
    def snapshot():
        result = extract.parse_and_extract(task)
        assert not result["errors"]
        result.pop("elapsed")
        for row in result["unresolved"]:
            row.pop("cursor_hash", None)  # Native IDs differ between parses.
        return result

    optimized = snapshot()
    assert {edge["kind"] for edge in optimized["edges"]} == {"registers", "calls"}
    monkeypatch.setattr(extract, "_child_reader", lambda tu: lambda cur: list(cur.get_children()))
    assert snapshot() == optimized
