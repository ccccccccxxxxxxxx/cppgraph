import json
import shutil
from pathlib import Path

from cppgraph.indexer import index_project
from cppgraph.query import Query

FIXTURE = Path(__file__).parent / "fixtures" / "tiny_cpp"
SOURCES = ["src/base.cpp", "src/derived.cpp", "src/helper.cpp", "src/main.cpp"]


def make_project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)
    entries = [
        {
            "directory": str(proj),
            "command": f"clang++ -std=c++17 -Iinclude -c {rel}",
            "file": rel,
        }
        for rel in SOURCES
    ]
    (proj / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")
    return proj


def build(tmp_path: Path, force: bool = False):
    proj = make_project(tmp_path)
    db = tmp_path / "graph.db"
    summary = index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        force=force,
        quiet=True,
    )
    return proj, db, summary


def test_call_graph_and_virtual_family(tmp_path):
    proj, db, summary = build(tmp_path)
    assert summary["nodes"] > 0
    assert summary["edges"] > 0
    q = Query(str(db), project=str(proj))
    try:
        # Cross-TU call edge.
        text = q.callers("Base::f", depth=1)
        assert "main" in text

        # Downstream edge inside an override.
        text = q.callees("Derived::f", depth=1)
        assert "Base::f" in text

        # Multi-hop call path.
        text = q.path("main", "helper", max_depth=4)
        assert "Path 1" in text
        assert "helper" in text

        # Virtual family: an override of a virtual method is included even though
        # the call site statically resolves to the base method.
        base = q.store.resolve("Base::f")[0]
        fam = {q.store.get_node(i)["qualified"] for i in q.store.family([base["id"]])}
        assert "Base::f" in fam
        assert "Derived::f" in fam

        # Impact climbs through callers and the virtual family.
        text = q.impact("Base::f", depth=2)
        assert "main" in text

        # Call tree includes the downstream chain.
        text = q.call_tree("main", "callees", depth=2)
        assert "helper" in text

        # A leaf function legitimately has no downstream calls.  An empty
        # callees/tree result is a valid answer, not a missing edge.
        assert "(none)" in q.callees("helper", depth=1)
        leaf_tree = q.call_tree("helper", "callees", depth=2)
        assert leaf_tree.strip().count("\n") == 0
    finally:
        q.close()


def test_incremental_header_and_source(tmp_path):
    proj, db, first = build(tmp_path)
    assert first["dirty"] == len(SOURCES)

    # A header change invalidates every TU that includes it transitively.
    header = proj / "include" / "base.h"
    header.write_text(header.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")
    second = index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        quiet=True,
    )
    assert second["dirty"] >= 2

    # A .cpp change only invalidates that TU.
    src = proj / "src" / "helper.cpp"
    src.write_text(src.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")
    third = index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        quiet=True,
    )
    assert third["dirty"] == 1


def test_utf16_source(tmp_path):
    proj, db, _ = build(tmp_path)
    src = proj / "src" / "helper.cpp"
    text = src.read_text(encoding="utf-8")
    # Legacy Keil projects sometimes store sources as UTF-16LE with a BOM.
    src.write_bytes(text.encode("utf-16"))
    index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        force=True,
        quiet=True,
    )
    q = Query(str(db), project=str(proj))
    try:
        out = q.path("main", "helper", max_depth=4)
        assert "helper" in out
        ctx = q.context("helper", max_files=2, max_tokens=3000)
        assert "helper" in ctx
        assert "cannot decode" not in ctx
    finally:
        q.close()


def test_gbk_snippet(tmp_path):
    proj, db, _ = build(tmp_path)
    src = proj / "src" / "helper.cpp"
    text = (
        "// 中文注释\n"
        "#include \"helper.h\"\n\n"
        "int helper(int x) {\n    return x * 2;\n}\n"
    )
    src.write_bytes(text.encode("gbk"))
    index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        force=True,
        quiet=True,
    )
    q = Query(str(db), project=str(proj))
    try:
        out = q.context("helper", max_files=2, max_tokens=3000)
        assert "中文注释" in out
    finally:
        q.close()


def test_node_preview_reports_omitted_relationships(tmp_path):
    root = tmp_path / "hub"
    root.mkdir()
    caller_defs = "\n".join(f"void caller{i}() {{ target(); }}" for i in range(8))
    callee_defs = "\n".join(f"void callee{i}() {{}}" for i in range(8))
    (root / "hub.cpp").write_text(
        "void target() {}\n" + caller_defs + "\n" + callee_defs + "\nvoid hub() { "
        + " ".join(f"callee{i}();" for i in range(8)) + " }\n",
        encoding="utf-8",
    )
    (root / "compile_commands.json").write_text(json.dumps([
        {"directory": str(root), "file": "hub.cpp",
         "arguments": ["clang++", "-std=c++17", "-c", "hub.cpp"]}
    ]), encoding="utf-8")
    result = index_project(str(root), quiet=True, jobs=1, mode="standard")
    q = Query(result["db"], project=str(root))
    try:
        callers = q.node("target")
        assert "callers: 8" in callers and "2 more caller(s) not shown" in callers
        assert "use cppgraph_callers" in callers
        callees = q.node("hub")
        assert "callees: 8" in callees and "2 more callee(s) not shown" in callees
        assert "use cppgraph_callees" in callees
    finally:
        q.close()
