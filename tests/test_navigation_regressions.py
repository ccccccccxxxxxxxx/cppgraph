"""Regression cases for navigation, attribution and MCP option validation."""
import json
import os

import pytest

from cppgraph.cli import main
from cppgraph.compdb import is_excluded_for_extra
from cppgraph.mcp_server import TOOLS, _handle, call_tool
from test_reports import build


def test_skip_directories_are_relative_to_project(tmp_path):
    project = tmp_path / "build" / "example"
    assert not is_excluded_for_extra(project / "lib" / "unit.c", project)
    assert is_excluded_for_extra(project / "build" / "unit.c", project)


def test_paths_count_symbols_not_sites(tmp_path):
    names = [f"branch{i}" for i in range(12)]
    source = "void sink(void){}\n"
    for name in names:
        source += "void " + name + "(void) {" + "sink();" * 12 + "}\n"
    source += "void root(void) {" + "".join(f"{name}();" for name in names) + "}"
    with build(tmp_path, {"a.c": source}) as q:
        result = q.path("root", "sink", max_paths=20)
        assert result.count("hop(s)") == len(names)
        assert all(f"{name} [function]" in result for name in names)
        assert q.path("root", "sink", max_paths=3).count("hop(s)") == 3
        assert "No call path" in q.path("root", "sink", max_depth=1)
        ids = [q.store.resolve(name)[0]["id"] for name in names]
        root = q.store.resolve("root")[0]["id"]
        assert len(q.store.shortest_paths([root], ids, max_paths=20)) == len(names)


@pytest.mark.parametrize(("tag", "body"), [("enum", "RED"), ("struct", "int id;"), ("union", "long n;")])
def test_tag_and_typedef_selection(tmp_path, tag, body):
    source = f"typedef {tag} Token {{ {body} }} Token;\nToken current;"
    with build(tmp_path, {"a.c": source}) as q:
        for cmd in (q.node, q.impact, q.callers):
            text = cmd("Token")
            assert f'"{tag} Token"' in text and '"typedef Token"' in text
        for kind in (tag, "typedef"):
            text = call_tool(q, "cppgraph_node", {"symbol": f"{kind} Token"})
            assert f"Token [{kind}]" in text and "matches" not in text
            assert f"Token [{kind}]" in q.impact(f"{kind} Token")


def test_virtual_reverse_tree_and_impact(tmp_path):
    code = """struct Interface { virtual int read() { return 0; } };
struct Device: Interface { int read() override {return 1;} };
struct Special: Device { int read() override {return 2;} };
int dispatch(Interface& v) {return v.read();}
int operate(Device& v) {return v.read() + dispatch(v);}
"""
    with build(tmp_path, {"a.cpp": code}) as q:
        for query in (q.callers("Interface::read"), q.call_tree("Interface::read", "callers", 1)):
            assert "dispatch" in query and "operate" in query
        impact = q.impact("Interface::read")
        assert "Device::read" in impact and "Special::read" in impact
        assert "operate" not in q.callers("Interface::read", relation="direct")


def test_declaration_owner_and_access_scope(tmp_path):
    code = """int grid[3];
int zeta(int value) {return value + grid[value];}
int other(int value) {return value;}
int alpha(void) {return zeta(1) + other(2);}
"""
    with build(tmp_path, {"a.c": code}) as q:
        text = q.dataflow("value")
        assert " in zeta " in text and " in other " in text and " in alpha " not in text
        assert "No variable found" in q.dataflow("value", "alpha")
        assert "zeta::value" in q.dataflow("value", "zeta")
        for scope in ("array", "return"):
            result = call_tool(q, "cppgraph_dataflow", {"scope": scope})
            assert "Variable access" in result
        text = call_tool(q, "cppgraph_dataflow", {"variable":"value", "function":"zeta", "limit":1})
        assert "--limit 0" not in text and "cursor" in text


def test_path_spelling_and_source_without_includes(tmp_path):
    files = {"Types.h": "int run(void);", "Unit.c": '#include "Types.h"\nint run(void){return 1;}',
             "Solo.c": "int independent(void){return 3;}"}
    with build(tmp_path, files) as q:
        assert "Affected TUs (compile) (1)" in q.affected(["Solo.c"])
        for name in files:
            lower = q.affected([name.lower()])
            if os.name == "nt":
                assert lower == q.affected([name])
            else:
                assert "Affected TUs: (none)" in lower


def test_dsh_uses_explicit_project_database(tmp_path, capsys):
    db = str(tmp_path / "my graph.db")
    assert main(["agent", "--client", "dsh", "--local", "--print",
                 "--project", str(tmp_path), "--db", db]) == 0
    text = capsys.readouterr().out
    line = next(line for line in text.splitlines() if line.strip().startswith("args:"))
    assert json.loads(line.split("args:", 1)[1])[-2:] == ["--db", db]


def test_registration_label_and_schema_validation(tmp_path):
    code = "void f(void){} void reg(void(*cb)(void)){} void start(void){reg(f);}"
    with build(tmp_path, {"a.c": code}) as q:
        text = q.callers("f", relation="registered")
        assert "via registration at" in text and "via call at" not in text
        for tool in TOOLS:
            for budget in (10, True, "256", None):
                with pytest.raises(ValueError, match="max_chars"):
                    call_tool(q, tool["name"], {"max_chars": budget})
        msg = {"method":"tools/call", "id":1, "params":{
            "name":"cppgraph_unresolved", "arguments":{"category":"bogus"}}}
        result = _handle(q, msg)["result"]
        assert result["isError"] and "category" in result["content"][0]["text"]
