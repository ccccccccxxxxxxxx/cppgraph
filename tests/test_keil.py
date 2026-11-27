import json
import shutil
from pathlib import Path

from cppgraph.indexer import index_project
from cppgraph.keil import _toolchain_includes, generate_keil_compdb
from cppgraph.query import Query

FIXTURE = Path(__file__).parent / "fixtures" / "keil_demo"


def test_keil_compdb_and_index(tmp_path):
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)
    out = tmp_path / "compile_commands.json"
    summary, out_path = generate_keil_compdb(str(proj), out=str(out))
    assert summary["sources"] == 2
    assert "DEMO=1" in summary["defines"]
    assert out_path == str(out)
    entries = json.loads(out.read_text(encoding="utf-8"))
    assert len(entries) == 2
    flat = [a for e in entries for a in e["arguments"]]
    assert "-DDEMO=1" in flat
    assert not any("__CC_ARM" in a for a in flat)
    assert "--target=arm-none-eabi" in flat

    db = tmp_path / "graph.db"
    index_project(
        str(proj),
        compile_db=str(out),
        db_path=str(db),
        jobs=1,
        quiet=True,
    )
    q = Query(str(db), project=str(proj))
    try:
        text = q.path("main", "helper", max_depth=4)
        assert "helper" in text
        text = q.callers("helper")
        assert "main" in text
    finally:
        q.close()


def test_keil_toolchain_include_order(tmp_path):
    root = tmp_path / "tool"
    gcc = root / "lib" / "gcc" / "arm-none-eabi" / "8.2.0" / "include"
    gcc.mkdir(parents=True)
    newlib = root / "arm-none-eabi" / "include"
    newlib.mkdir(parents=True)
    dirs = _toolchain_includes(root, "arm-none-eabi")
    assert dirs.index(str(gcc.resolve())) < dirs.index(str(newlib.resolve()))
