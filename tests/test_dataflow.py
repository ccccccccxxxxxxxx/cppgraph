import json
import shutil
from pathlib import Path

from cppgraph.cli import main
from cppgraph.indexer import index_project
from cppgraph.query import Query

FIXTURE = Path(__file__).parent / "fixtures" / "dataflow_cpp"


def _project(tmp_path: Path):
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)
    entries = [
        {
            "directory": str(proj),
            "command": f'clang++ -std=c++17 -Iinclude -c src/{name}',
            "file": f"src/{name}",
        }
        for name in ("dataflow.cpp", "consumer.cpp")
    ]
    (proj / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")
    db = proj / ".cppgraph" / "graph.db"
    index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        force=True,
        quiet=True,
    )
    return proj, db


def test_local_timeline_sources_and_cross_function(tmp_path):
    proj, db = _project(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        text = q.dataflow("local", "bump", depth=2)
        assert "bump::x -> bump::local" in text
        assert "bump::local -> Counter::value" in text
        assert "bump::local -> add::a" in text
        assert "add::a -> add::s" in text
        assert "[read/write]" in text
        assert "[address]" in text
        assert "sizeof" not in text
    finally:
        q.close()


def test_parameter_literal_and_call_result(tmp_path):
    proj, db = _project(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        x = q.dataflow("x", "bump", depth=2)
        assert "literal/expr 3 -> bump::x" in x
        v = q.dataflow("v", "main", depth=3)
        assert "<return of bump> -> main::v" in v
        assert "g_total -> <return of bump>" in v
    finally:
        q.close()


def test_local_address_binding_writes_pointee_not_pointer(tmp_path):
    proj, db = _project(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        text = q.dataflow("p", "bump", depth=1)
        assert "[unresolved pointee]" not in text
        assert "literal/expr 5 -> bump::local" in q.dataflow("local", "bump")
        assert "bump::local -> bump::p" in text
        # The pointer points at local, but *p = 5 must not become a value flow.
        assert "bump::p -> bump::local" not in text
    finally:
        q.close()


def test_field_and_class_setter_call(tmp_path):
    proj, db = _project(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        field = q.dataflow("Counter::value", depth=2)
        assert "Counter::value" in field
        assert "bump::local -> Counter::value" in field

        setter = q.dataflow("A::x", depth=3)
        assert "A::setX" in setter
        assert "A::setX::v -> A::x" in setter
        assert "useA::value -> A::setX::v" in setter
    finally:
        q.close()


def test_ambiguous_variable_lists_candidates(tmp_path):
    proj, db = _project(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        text = q.dataflow("value", depth=1)
        assert "matches" in text
        assert "Use --function" in text
    finally:
        q.close()


def test_dataflow_cli_and_help(tmp_path):
    proj, db = _project(tmp_path)
    assert main(
        ["dataflow", "local", "--function", "bump", "--depth", "2", "--project", str(proj)]
    ) == 0
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-m", "cppgraph", "dataflow", "-h"],
        cwd=str(root),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0
    assert "--function" in proc.stdout
    assert "--depth" in proc.stdout
    assert "static" in proc.stdout.lower()



def test_loop_boundary_marks_reaching_writes_unknown(tmp_path):
    root = tmp_path / "loopproj"
    root.mkdir()
    (root / "flow.cpp").write_text("""int loop(int n) {
    int x = 0;
    for (int i = 0; i < n; ++i) { x = 1; }
    int y = x;
    return y;
}
int overwrite(int n) {
    int x = 0;
    for (int i = 0; i < n; ++i) { x = 1; }
    x = 2;
    int y = x;
    return y;
}
""", encoding="utf-8")
    (root / "compile_commands.json").write_text(json.dumps([
        {"directory": str(root), "file": "flow.cpp",
         "arguments": ["clang++", "-std=c++17", "-c", "flow.cpp"]}
    ]), encoding="utf-8")
    result = index_project(str(root), quiet=True, jobs=1, mode="full")
    assert result["success"] == 1 and result["failed"] == 0
    q = Query(result["db"], project=str(root))
    try:
        loop_x = q.store.resolve_variable("x", "loop")[0]["var"]
        loop_reads = [e["expr"] for e in q.store.variable_events_for(loop_x)
                      if e["kind"] == "read"]
        assert any("loop/switch boundary" in expr for expr in loop_reads)
        assert all("reaching writes: " not in expr for expr in loop_reads)

        # A definite assignment after the loop clears the boundary marker.
        later_x = q.store.resolve_variable("x", "overwrite")[0]["var"]
        later_reads = [e["expr"] for e in q.store.variable_events_for(later_x)
                       if e["kind"] == "read"]
        assert any("reaching writes:" in expr and "unknown" not in expr
                   for expr in later_reads)
    finally:
        q.close()


def test_mcp_dataflow_tool(tmp_path):
    proj, db = _project(tmp_path)
    from cppgraph.mcp_server import call_tool

    q = Query(str(db), project=str(proj))
    try:
        names = [t["name"] for t in __import__("cppgraph.mcp_server", fromlist=["TOOLS"]).TOOLS]
        assert "cppgraph_dataflow" in names
        text = call_tool(q, "cppgraph_dataflow", {"variable": "local", "function": "bump", "depth": 2})
        assert "bump::local" in text
        assert "static source-order" in text
    finally:
        q.close()

def test_pointer_copy_alias_tracks_pointee_writes(tmp_path):
    root = tmp_path / "aliasproj"
    root.mkdir()
    (root / "alias.cpp").write_text("""int nested_alias() {
    int x = 0;
    int *p = &x;
    int *q = p;
    *q = 5;
    return x;
}
int reassigned_alias() {
    int x = 0, y = 1;
    int *p = &x;
    int *q = &y;
    q = p;
    *q = 7;
    return x;
}
""", encoding="utf-8")
    (root / "compile_commands.json").write_text(json.dumps([
        {"directory": str(root), "file": "alias.cpp",
         "arguments": ["clang++", "-std=c++17", "-c", "alias.cpp"]}
    ]), encoding="utf-8")
    result = index_project(str(root), quiet=True, jobs=1, mode="full")
    assert result["success"] == 1 and result["failed"] == 0
    q = Query(result["db"], project=str(root))
    try:
        nested = q.dataflow("x", "nested_alias")
        assert "literal/expr 5 -> nested_alias::x [assign]" in nested
        assert "reaching writes:" in nested
        reassigned = q.dataflow("x", "reassigned_alias")
        assert "literal/expr 7 -> reassigned_alias::x [assign]" in reassigned
        assert "literal/expr 1 -> reassigned_alias::x" not in reassigned
    finally:
        q.close()


def test_operator_text_uses_binary_operator_kind_api(tmp_path, monkeypatch):
    import clang.cindex as ci
    from cppgraph.config import setup_libclang
    from cppgraph.dataflow_extract import _operator_text

    setup_libclang()
    path = tmp_path / "ops.cpp"
    path.write_text(
        "void f(int &a, int b) { a = b; a += b; a -= b; a *= b; a /= b; a %= b;"
        " a <<= b; a >>= b; a &= b; a ^= b; a |= b; int x = a + b; int y = a == b; }\n",
        encoding="utf-8",
    )
    tu = ci.Index.create().parse(str(path), args=["-std=c++17"])

    def no_tokens(self):
        raise AssertionError("binary operators should not tokenize their subtree")

    monkeypatch.setattr(ci.Cursor, "get_tokens", no_tokens)
    found = []

    def walk(cur):
        if cur.kind in (ci.CursorKind.BINARY_OPERATOR, ci.CursorKind.COMPOUND_ASSIGNMENT_OPERATOR):
            found.append(_operator_text(cur))
        for child in cur.get_children():
            walk(child)

    walk(tu.cursor)
    assert found.count("=") == 1 and found.count("+=") == 1 and found.count("+") == 1
    assert {"=", "*=", "/=", "%=", "+=", "-=", "<<=", ">>=", "&=", "^=", "|=", "=="} <= set(found)
