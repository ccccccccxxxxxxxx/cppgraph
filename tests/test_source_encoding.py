import json
from pathlib import Path

from cppgraph.cli import main
from cppgraph.indexer import index_project
from cppgraph.project import load_config
from cppgraph.query import Query


def _gbk_project(tmp_path: Path) -> Path:
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    text = (
        "// 中文注释\n"
        "int 中文函数(int x) { return x + 1; }\n"
        "int main() { return 中文函数(1); }\n"
    )
    (proj / "src" / "gbk.cpp").write_bytes(text.encode("gbk"))
    entries = [
        {
            "directory": str(proj),
            "command": "clang++ -std=c++17 -c src/gbk.cpp",
            "file": "src/gbk.cpp",
        }
    ]
    (proj / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")
    return proj


def test_index_source_encoding_gbk(tmp_path):
    proj = _gbk_project(tmp_path)
    db = proj / ".cppgraph" / "graph.db"
    index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        source_encoding="gbk",
        quiet=True,
    )
    q = Query(str(db), project=str(proj))
    try:
        assert "中文函数" in q.search("中文函数")
        assert "中文函数" in q.path("main", "中文函数")
        assert "中文注释" in q.file_view("src/gbk.cpp")
    finally:
        q.close()


def test_init_records_and_indexes_source_encoding(tmp_path):
    proj = _gbk_project(tmp_path)
    assert main(
        [
            "init",
            "--project", str(proj),
            "--compile-db", str(proj / "compile_commands.json"),
            "--source-encoding", "gbk",
            "--index", "--jobs", "1",
        ]
    ) == 0
    cfg = load_config(str(proj))
    assert cfg["source_encoding"] == "gbk"
    q = Query(str(proj / ".cppgraph" / "graph.db"), project=str(proj))
    try:
        assert "中文函数" in q.search("中文函数")
    finally:
        q.close()


def test_index_source_encoding_persists_in_config(tmp_path):
    proj = _gbk_project(tmp_path)
    assert main(
        [
            "init",
            "--project", str(proj),
            "--compile-db", str(proj / "compile_commands.json"),
        ]
    ) == 0
    assert main(
        [
            "index",
            "--project", str(proj),
            "--source-encoding", "gbk",
            "--jobs", "1",
        ]
    ) == 0
    assert load_config(str(proj))["source_encoding"] == "gbk"
    q = Query(str(proj / ".cppgraph" / "graph.db"), project=str(proj))
    try:
        assert "中文函数" in q.search("中文函数")
    finally:
        q.close()


def test_mixed_utf8_and_gbk_files(tmp_path):
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    gbk_text = "// GBK 注释\nint 中文GBK(int x) { return x; }\n"
    utf8_text = "// UTF-8 注释\nint 中文UTF8(int x) { return x; }\n"
    (proj / "src" / "gbk.cpp").write_bytes(gbk_text.encode("gbk"))
    (proj / "src" / "utf8.cpp").write_bytes(utf8_text.encode("utf-8"))
    entries = [
        {
            "directory": str(proj),
            "command": f"clang++ -std=c++17 -c src/{name}",
            "file": f"src/{name}",
        }
        for name in ("gbk.cpp", "utf8.cpp")
    ]
    (proj / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")
    db = proj / ".cppgraph" / "graph.db"
    index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        source_encoding="gbk",
        quiet=True,
    )
    q = Query(str(db), project=str(proj))
    try:
        assert "中文GBK" in q.search("中文GBK")
        assert "中文UTF8" in q.search("中文UTF8")
    finally:
        q.close()


def test_bad_encoding_does_not_abort_project(tmp_path):
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "good.cpp").write_bytes(
        "int 正常函数(int x) { return x; }\n".encode("gbk")
    )
    (proj / "src" / "bad.cpp").write_bytes(b"int bad(\xff\xff) { return 0; }\n")
    entries = [
        {
            "directory": str(proj),
            "command": f"clang++ -std=c++17 -c src/{name}",
            "file": f"src/{name}",
        }
        for name in ("good.cpp", "bad.cpp")
    ]
    (proj / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")
    db = proj / ".cppgraph" / "graph.db"
    summary = index_project(
        str(proj),
        compile_db=str(proj / "compile_commands.json"),
        db_path=str(db),
        jobs=1,
        source_encoding="gbk",
        quiet=True,
    )
    assert summary["failed"] >= 1
    assert summary["nodes"] > 0
    q = Query(str(db), project=str(proj))
    try:
        assert "正常函数" in q.search("正常函数")
    finally:
        q.close()
