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
