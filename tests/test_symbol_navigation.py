"""Agent-oriented navigation: declarations, type definition and type hierarchy."""
import sqlite3

from cppgraph.cli import main
from cppgraph.config import EXTRACTION_VERSION
from cppgraph.indexer import index_project
from cppgraph.mcp_server import TOOLS, call_tool
from cppgraph.query import Query
from test_references import indexed


FILES = {
    "api.h": """int compute(int x);
struct Payload { int value; };
struct Holder { Payload *ptr; };
struct Base { int root; };
struct Mid : Base { int middle; };
struct Leaf : Mid { int leaf; };
""",
    "use.cpp": """#include "api.h"
int compute(int x) { return x + 1; }
int read(Holder &h) { return h.ptr->value; }
int main() { return compute(2); }
""",
}


def test_declarations_lists_prototype_and_definition(tmp_path, capsys):
    with indexed(tmp_path, FILES) as (q, proj, result):
        text = q.declarations("compute")
        assert "Declarations of compute [function]: 1 declaration(s), 1 definition(s)" in text
        assert "declaration: api.h:1:5" in text
        assert "definition: use.cpp:2:5" in text

        main_only = q.declarations("main")
        assert "0 declaration(s), 1 definition(s)" in main_only
        assert "no separate declaration or prototype indexed" in main_only
        assert "No symbol found" in q.declarations("no_such_symbol")

        assert main(["declarations", "compute", "-p", str(proj)]) == 0
        assert "declaration: api.h:1:5" in capsys.readouterr().out
        assert any(t["name"] == "cppgraph_declarations" for t in TOOLS)
        assert "declaration: api.h:1:5" in call_tool(
            q, "cppgraph_declarations", {"symbol": "compute"})


def test_type_definition_unwraps_pointer_member(tmp_path, capsys):
    with indexed(tmp_path, FILES) as (q, proj, result):
        text = q.type_definition("Holder::ptr")
        assert "declared type: Payload *" in text
        assert "type definition: Payload [struct_decl]  api.h:2:8" in text

        builtin = q.type_definition("Payload::value")
        assert "builtin or opaque type" in builtin
        assert "No symbol found" in q.type_definition("no_such_symbol")

        assert main(["type-definition", "Holder::ptr", "-p", str(proj)]) == 0
        assert "type definition: Payload" in capsys.readouterr().out
        assert any(t["name"] == "cppgraph_type_definition" for t in TOOLS)
        assert "type definition: Payload" in call_tool(
            q, "cppgraph_type_definition", {"symbol": "Holder::ptr"})


def test_type_hierarchy_both_directions_and_depth(tmp_path, capsys):
    with indexed(tmp_path, FILES) as (q, proj, result):
        up = q.type_hierarchy("Leaf")
        assert "Type hierarchy for Leaf [struct]" in up
        assert "base types:" in up and "derived types:" in up
        assert "[depth 1] Mid [struct]" in up
        assert "[depth 2] Base [struct]" in up
        assert "(none)" in up

        down = q.type_hierarchy("Base")
        assert "[depth 1] Mid [struct]" in down
        assert "[depth 2] Leaf [struct]" in down

        shallow = q.type_hierarchy("Leaf", depth=1)
        assert "[depth 1] Mid [struct]" in shallow
        assert "Base [struct]" not in shallow

        assert main(["type-hierarchy", "Leaf", "-p", str(proj)]) == 0
        assert "[depth 2] Base [struct]" in capsys.readouterr().out
        assert any(t["name"] == "cppgraph_type_hierarchy" for t in TOOLS)
        assert "[depth 2] Base [struct]" in call_tool(
            q, "cppgraph_type_hierarchy", {"symbol": "Leaf"})
        assert "not a class or struct" in q.type_hierarchy("compute")


def test_local_variable_declaration_and_type_definition(tmp_path):
    with indexed(tmp_path) as (q, proj, result):
        text = q.declarations("local")
        assert "Declarations of attach::local [variable]: 1 declaration(s)" in text
        assert "declaration: use.cpp:5:9  var_decl" in text

        typed = q.type_definition("local")
        assert "Type definition for attach::local [variable]" in typed
        assert "declared type: int" in typed
        assert "builtin or opaque type" in typed


def test_type_definition_aliases_references_arrays_and_pointers(tmp_path):
    files = {
        "types.h": """struct Payload { int value; };
using PayloadAlias = Payload;
typedef Payload PayloadTypedef;
""",
        "uses.cpp": """#include "types.h"
PayloadAlias g_alias;
PayloadTypedef g_td;
Payload g_value;
Payload &g_ref = g_value;
Payload g_arr[2];
Payload *g_ptr = &g_value;
""",
    }
    with indexed(tmp_path, files) as (q, proj, result):
        for name in ("g_alias", "g_td", "g_ref", "g_arr", "g_ptr"):
            text = q.type_definition(name)
            assert "type definition: Payload [struct_decl]  types.h:1:8" in text, (name, text)
        assert "declared type: Payload &" in q.type_definition("g_ref")
        assert "declared type: Payload[2]" in q.type_definition("g_arr")


def test_type_hierarchy_multiple_inheritance_and_namespace(tmp_path):
    files = {
        "hier.h": """struct Root { int r; };
struct Left : Root { int l; };
struct Right : Root { int x; };
struct Diamond : Left, Right { int d; };
namespace ns { struct Inner {}; struct Outer : Inner {}; }
""",
        "hier.cpp": """#include "hier.h"
""",
    }
    with indexed(tmp_path, files) as (q, proj, result):
        text = q.type_hierarchy("Diamond")
        assert "[depth 1] Left [struct]" in text
        assert "[depth 1] Right [struct]" in text
        assert "[depth 2] Root [struct]" in text
        assert text.count("Root [struct]") == 1
        assert "Base" not in text  # irrelevant placeholder class is absent

        ns_text = q.type_hierarchy("ns::Outer")
        assert "ns::Outer [struct]" in ns_text and "ns::Inner [struct]" in ns_text

        limited = q.type_hierarchy("Diamond", limit=1)
        assert "node limit 1 reached" in limited


def test_declarations_follow_header_changes(tmp_path):
    with indexed(tmp_path, FILES) as (q, proj, result):
        assert "declaration: api.h:1:5" in q.declarations("compute")
        db = q.db_path
    header = proj / "api.h"
    header.write_text(header.read_text(encoding="utf-8").replace("int compute(int x);\n", ""),
                      encoding="utf-8")
    result = index_project(str(proj), quiet=True, jobs=1, mode="standard")
    assert result["dirty"] == 1
    q = Query(result["db"], project=str(proj))
    try:
        text = q.declarations("compute")
        assert "0 declaration(s), 1 definition(s)" in text
        assert "api.h" not in text
    finally:
        q.close()


def test_old_extraction_version_rebuilds_declaration_records(tmp_path):
    with indexed(tmp_path, FILES) as (q, proj, result):
        db = q.db_path
        assert q.store.meta_get("extraction_version") == str(EXTRACTION_VERSION)
        assert "declaration: api.h:1:5" in q.declarations("compute")
    # Turn this into an approximation of the old v16 database: stale version
    # plus declaration variants removed. Reindex must rebuild both.
    con = sqlite3.connect(db)
    try:
        con.execute("UPDATE meta SET value='16' WHERE key='extraction_version'")
        variants = [row[0] for row in con.execute("SELECT id,payload FROM node_variants")
                    if not __import__("json").loads(row[1]).get("is_def")]
        con.executemany("DELETE FROM node_owners WHERE variant=?", [(v,) for v in variants])
        con.executemany("DELETE FROM node_variants WHERE id=?", [(v,) for v in variants])
        con.commit()
    finally:
        con.close()
    rebuilt = index_project(str(proj), quiet=True, jobs=1, mode="standard")
    assert rebuilt["dirty"] == 1
    q = Query(rebuilt["db"], project=str(proj))
    try:
        assert q.store.meta_get("extraction_version") == str(EXTRACTION_VERSION)
        assert "declaration: api.h:1:5" in q.declarations("compute")
    finally:
        q.close()
