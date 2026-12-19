"""Agent-oriented navigation: declarations, type definition and type hierarchy."""
from cppgraph.cli import main
from cppgraph.mcp_server import TOOLS, call_tool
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
