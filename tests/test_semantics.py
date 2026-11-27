import json
import shutil
from pathlib import Path

from cppgraph.indexer import index_project
from cppgraph.query import Query

FIXTURE = Path(__file__).parent / "fixtures" / "semantics_cpp"


def _build(tmp_path: Path):
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)
    entries = [
        {
            "directory": str(proj),
            "command": "clang++ -std=c++17 -Iinclude -c src/callback.cpp",
            "file": "src/callback.cpp",
        }
    ]
    (proj / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")
    db = proj / ".cppgraph" / "graph.db"
    index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        quiet=True,
    )
    return proj, db


def test_callback_registration_and_intrinsic_filter(tmp_path):
    proj, db = _build(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        callers = q.callers("task_entry")
        assert "start" in callers
        assert "registered" in callers

        callees = q.callees("uses_builtin")
        assert "__builtin_clz" not in callees
    finally:
        q.close()


def test_declaration_only_and_unresolved(tmp_path):
    proj, db = _build(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        node = q.node("declared_only")
        assert "declaration only" in node

        unresolved = q.unresolved()
        assert "strlen" in unresolved
        assert "missing_target" in unresolved
    finally:
        q.close()


def test_call_tree_truncation_is_visible(tmp_path):
    proj, db = _build(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        tree = q.call_tree("hub", max_children=3)
        assert "more" in tree
        assert "not exhaustive" in tree

        tree = q.call_tree("hub", max_nodes=4)
        assert "budget" in tree
    finally:
        q.close()


def test_path_traverses_registered_edges(tmp_path):
    proj, db = _build(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        text = q.path("start", "task_entry", max_depth=4)
        assert "registered" in text
        assert "task_entry" in text
    finally:
        q.close()


def test_unresolved_accepts_relative_file_and_tu(tmp_path):
    proj, db = _build(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        assert "strlen" in q.unresolved(file="src/callback.cpp")
        assert "strlen" in q.unresolved(file="callback.cpp")
        assert "strlen" in q.unresolved(tu="src/callback.cpp")
        assert "strlen" in q.unresolved(tu="callback.cpp")
        assert "No unresolved calls match" in q.unresolved(file="nope.cpp")
    finally:
        q.close()


def test_file_view_past_eof_is_friendly(tmp_path):
    proj, db = _build(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        text = q.file_view("src/callback.cpp", 500, 520)
        assert "past EOF" in text
        text = q.file_view("src/callback.cpp", 1, 9999)
        assert "File:" in text
        assert "clamped" in text
    finally:
        q.close()


def test_file_line_count_uses_splitlines(tmp_path):
    proj, db = _build(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        total = len((proj / "src" / "callback.cpp").read_text(encoding="utf-8").splitlines())
        header = q.file_view("src/callback.cpp")
        assert f"({total} lines)" in header
        last = q.file_view("src/callback.cpp", total, total)
        assert "past EOF" not in last
        past = q.file_view("src/callback.cpp", total + 1, total + 1)
        assert f"({total} lines)" in past
        assert f"requested start {total + 1} is past EOF" in past
    finally:
        q.close()
