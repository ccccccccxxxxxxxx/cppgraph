"""Clang AST query tests for the CLI and MCP cppgraph_ast tool."""
from cppgraph.cli import main
from cppgraph.mcp_server import TOOLS, call_tool
from test_references import indexed


def test_ast_query_by_symbol_file_and_header(tmp_path, capsys):
    with indexed(tmp_path) as (q, proj, result):
        text = q.ast("attach", depth=2, limit=60)
        assert "AST for attach [function]" in text
        assert "FUNCTION_DECL attach" in text
        assert "COMPOUND_STMT" in text

        outline = q.ast(file="use.cpp", depth=0, limit=50)
        assert "FUNCTION_DECL attach" in outline
        assert "FUNCTION_DECL read_value" in outline
        assert "FUNCTION_DECL run" in outline

        at_line = q.ast(file="use.cpp", line=3, depth=1, limit=20)
        assert "FUNCTION_DECL attach" in at_line
        assert "PARM_DECL" in at_line

        header = q.ast(file="api.h", depth=1, limit=20)
        assert "STRUCT_DECL Payload" in header
        assert "STRUCT_DECL Holder" in header
        assert "FIELD_DECL ptr" in header

        field = q.ast("Payload::value", depth=1, limit=20)
        assert "FIELD_DECL value" in field

        assert main(["ast", "attach", "-p", str(proj), "--limit", "20"]) == 0
        out = capsys.readouterr().out
        assert "FUNCTION_DECL attach" in out

        assert any(t["name"] == "cppgraph_ast" for t in TOOLS)
        tool = call_tool(q, "cppgraph_ast", {"symbol": "attach", "depth": 1, "limit": 15})
        assert "FUNCTION_DECL attach" in tool
        via_file = call_tool(q, "cppgraph_ast", {"file": "use.cpp", "line": 3, "limit": 10})
        assert "FUNCTION_DECL attach" in via_file

        tiny = q.ast("attach", depth=8, limit=2)
        assert "node limit 2 reached" in tiny
        assert "No symbol found" in q.ast("not_a_symbol")


def test_ast_query_requires_symbol_or_file(tmp_path):
    with indexed(tmp_path) as (q, proj, result):
        assert "needs a symbol" in q.ast()
        assert "source file not found" in q.ast(file="no_such_file.cpp")
