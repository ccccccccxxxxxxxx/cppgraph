import json
import re
from contextlib import contextmanager

from cppgraph.cli import main
from cppgraph.indexer import index_project
from cppgraph.mcp_server import TOOLS, call_tool
from cppgraph.query import Query


@contextmanager
def build(root, sources):
    entries = []
    for file, code in sources.items():
        path = root / file
        if not path.exists() or path.read_text() != code:
            path.write_text(code)
        if file.endswith((".c", ".cpp")):
            entries.append(dict(directory=str(root), file=file, arguments=["clang", "-c", file]))
    (root / "compile_commands.json").write_text(json.dumps(entries))
    result = index_project(str(root), jobs=1, quiet=True)
    q = Query(result["db"])
    try:
        yield q
    finally:
        q.close()


def test_related_diagnostics_and_incremental_cleanup(tmp_path, capsys):
    files = {
        "sample.h": "".join(f"#error failure_{i}\n" for i in range(7)),
        "a.c": '#include "sample.h"\nvoid run(void) {}',
        "b.c": '#include "sample.h"\nvoid other(void) {}',
        "c.c": 'void clean(void) {}',
    }
    with build(tmp_path, files) as q:
        report = call_tool(q, "cppgraph_diagnostics", dict(file="sample.h", severity="error"))
        assert "7 results" in report and "failure_6 (2 TU)" in report
        assert "failure_6 (1 TU)" in q.diagnostics(function="run")
        assert "0 results" in q.diagnostics(function="clean")
        assert "Related TUs" in q.callees("run") and "Related TUs" not in q.callees("clean")
        assert "Related TUs" not in q.callers("run", include_diagnostics=False)
        assert "Related TUs" in q.call_tree("run")
        assert "3/3 (100.0%)" in q.status() and "1/3 (33.3%)" in q.status()
        assert main(["diagnostics", "--db", q.db_path, "--tu", "a.c", "--message", "failure_6"]) == 0
        text = capsys.readouterr().out
        assert "failure_6" in text and "failure_5" not in text
    files["sample.h"] = ""
    with build(tmp_path, files) as q:
        assert "0 results" in q.diagnostics()
        assert "partial=1" not in q.node("run")
        assert "Clean parse rate: 3/3" in q.status()


def test_page_budget_and_groups(tmp_path, monkeypatch):

    code = "typedef void (*F)(void);\nvoid run(F cb){\n" + "cb();\n"*15 + "}"
    with build(tmp_path, {"a.c": code}) as q:
        def no_trace(*args):
            raise AssertionError("a summary must not traverse candidates")
        monkeypatch.setattr(q, "_pointer_targets", no_trace)
        args = dict(detail="summary", limit=8, max_chars=256, category="indirect")
        seen = []
        for _ in range(16):
            result = call_tool(q, "cppgraph_unresolved", args)
            assert len(result) <= 256
            seen.extend(re.findall(r"a\.c:(\d+)", result))
            if "Next cursor:" not in result:
                break
            args["cursor"] = int(result.split("Next cursor: ")[1])
        assert list(map(int, seen)) == list(range(3, 18))
        assert "1 groups" in q.unresolved(group_by="function")
        assert "indirect=15" in q.unresolved(group_by="category")
        assert "0 results" in q.diagnostics()


def test_diagnostics_native_detail_and_old_schema(tmp_path):
    with build(tmp_path, {
        "bad.c": "void f(int *p);\nvoid g(void) { f(1); }\n",
        "semi.c": "int main(void) { return 0 }\n",
    }) as q:
        text = q.diagnostics(group_by="none", detail="full", limit=30)
        assert "category: Value Conversion Issue" in text
        assert "option: -Wint-conversion" in text
        assert "range: bad.c:2:18-2:19" in text
        assert "note: passing argument to parameter 'p' here at bad.c:1:13" in text
        assert "fixit: semi.c:1:26-1:26 -> ';'" in text
        assert "category: Parse Issue" in text
        # Extras are opt-in; grouped/default reports keep their existing text.
        assert "category:" not in q.diagnostics()
        db = q.db_path

    import sqlite3
    from cppgraph.store import Store

    with sqlite3.connect(db) as con:
        con.execute("ALTER TABLE diagnostics DROP COLUMN extras")
        con.execute("DROP INDEX IF EXISTS ix_diag_origin")
        con.execute("ALTER TABLE diagnostics DROP COLUMN origin")
    old = Query(str(db), project=str(tmp_path))
    try:
        old_text = old.diagnostics(group_by="none", detail="full", limit=30)
        assert "incompatible integer to pointer conversion" in old_text
        assert "category:" not in old_text
    finally:
        old.close()
    with Store(db, create=True) as store:
        assert store._has_column("diagnostics", "extras")
        assert store._has_column("diagnostics", "origin")

def test_access_and_candidate_queries(tmp_path):
    code = """int state;
void target(void) { state++; }
int read_state(void) { return state; }
void take(void (*f)(void)) { f(); }
void start(void) { take(target); }
"""
    with build(tmp_path, {"a.c": code}) as q:
        writes = call_tool(q, "cppgraph_dataflow", {"access": "write", "variable": "state"})
        assert "target" in writes and "read_state" not in writes
        assert "target" in q.dataflow("state", access="read")
        assert "read_state" in q.dataflow("state", access="read", group_by="function")
        assert "state" in call_tool(q, "cppgraph_dataflow", {"shared": True})
        assert "state" in q.dataflow(None, scope="global", function="target")
        assert "Next cursor: 1" in q.dataflow("state", access="read", limit=1)
        assert "read_state" in q.dataflow("state", access="read", cursor=1)
        assert "candidate target" in q.callees("take", relation="candidate")
        assert "candidate caller take" in q.callers("target", relation="candidate")
        assert "candidate" not in q.callees("take", relation="direct")
        assert "[registered]" in q.callees("start", relation="registered")
        assert "[registered]" not in q.callees("start", relation="direct")


def test_virtual_filter_and_schema(tmp_path):
    with build(tmp_path, {"a.cpp": """struct Base { virtual void run() {} };
void plain() {}
void test(Base& b) { b.run(); plain(); }
"""}) as q:
        assert "Base::run" in q.callees("test", relation="virtual")
        assert "plain" not in q.callees("test", relation="virtual")
        assert "Base::run" not in q.callees("test", relation="direct")
        assert "plain" in q.callees("test", relation="direct")
    schema = {t["name"]: t["inputSchema"]["properties"] for t in TOOLS}
    assert "cppgraph_diagnostics" in schema
    assert all("max_chars" in props for props in schema.values())
