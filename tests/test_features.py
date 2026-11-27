import os

from cppgraph.cli import main
from cppgraph.query import Query
from cppgraph.store import Store

from test_pipeline import build, make_project


def test_implementations_affected_file_view(tmp_path):
    proj, db, _ = build(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        text = q.implementations("Base")
        assert "Derived" in text
        text = q.implementations("Base::f")
        assert "Derived::f" in text

        text = q.affected(["include/base.h"])
        assert "main.cpp" in text

        text = q.file_view("src/main.cpp")
        assert "File:" in text
        assert "main.cpp" in text
    finally:
        q.close()

    assert main(["implementations", "Base", "--project", str(proj), "--db", str(db)]) == 0
    assert main(["affected", "include/base.h", "--project", str(proj), "--db", str(db)]) == 0
    assert main(["node", "--file", "src/main.cpp", "--project", str(proj), "--db", str(db)]) == 0
    assert main(["cycles", "--project", str(proj), "--db", str(db)]) == 0


def test_include_cycles_and_affected_files(tmp_path):
    db = tmp_path / "graph.db"
    s = Store(str(db), create=True)
    try:
        a = str(tmp_path / "a.h")
        b = str(tmp_path / "b.h")
        src = str(tmp_path / "src" / "a.cpp")
        test = str(tmp_path / "tests" / "test_a.cpp")
        s.insert_include({"src_file": a, "dst_file": b, "tu": src})
        s.insert_include({"src_file": b, "dst_file": a, "tu": src})
        s.insert_include({"src_file": src, "dst_file": a, "tu": src})
        s.insert_include({"src_file": test, "dst_file": a, "tu": test})
        s.commit()

        cycles = s.include_cycles()
        assert cycles
        assert {a, b}.issubset(set(cycles[0]))

        info = s.affected_files([a])
        assert src in info["files"]
        assert test in info["files"]
        assert test in info["tests"]
        assert test in info["tus"]
    finally:
        s.close()


def test_init_index(tmp_path):
    proj = make_project(tmp_path)
    rc = main([
        "init",
        "--project", str(proj),
        "--compile-db", str(proj / "compile_commands.json"),
        "--jobs", "1",
        "--index",
    ])
    assert rc == 0
    assert (proj / ".cppgraph" / "graph.db").is_file()
