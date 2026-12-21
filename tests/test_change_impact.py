import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# CodeDiff is a sibling workspace during development; for an installed wheel the
# ordinary import below is enough.  Keeping the fallback makes the integration
# test runnable from a checkout with both repos side by side.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "CodeDiff"))

from codediff.engine import compare_paths

from cppgraph.change_impact import ChangeImpactError, analyze_change_report
from cppgraph.cli import main
from cppgraph.indexer import index_project
from test_pipeline import build


def _changed_report(tmp_path):
    proj, db, _summary = build(tmp_path)
    old = tmp_path / "old"
    shutil.copytree(proj, old)
    source = proj / "src" / "base.cpp"
    text = source.read_text(encoding="utf-8")
    assert "return x + 1;" in text
    source.write_text(text.replace("return x + 1;", "return x + 2;"), encoding="utf-8")
    index_project(
        str(proj), compile_db=str(proj / "compile_commands.json"),
        db_path=str(db), jobs=1, quiet=True,
    )
    report = compare_paths(old, proj)
    assert report["summary"]["files"] == 1
    return proj, db, report


def test_change_impact_maps_changed_line_to_symbol_and_callers(tmp_path, capsys):
    proj, db, report = _changed_report(tmp_path)
    report_file = tmp_path / "change.json"
    report_file.write_text(json.dumps(report), encoding="utf-8")

    result = analyze_change_report(report, project=str(proj), db_path=str(db), limit=30)

    assert result["schema_version"] == 1
    assert result["summary"]["changed_symbols"] == 1
    direct = [s for s in result["symbols"] if s["role"] == "direct"]
    base = next(s for s in direct if s["qualified"] == "Base::f")
    assert base["file"] == "src/base.cpp"
    assert base["line"] == 5 and base["end_line"] == 7
    assert base["changed_lines"] == [6]
    assert base["basis"] == "changed_lines"
    assert base["impact"]["levels"], "expected reverse-call candidates"
    names = {
        item["symbol"]["qualified"]
        for level in base["impact"]["levels"] for item in level["items"]
    }
    assert names & {"main", "Derived::f"}, names
    assert result["summary"]["affected_tus"] >= 1

    assert main(["change-impact", "--diff", str(report_file), "--format", "json", "--db", str(db)]) == 0
    cli_result = json.loads(capsys.readouterr().out)
    assert cli_result["summary"]["changed_symbols"] == 1


def test_change_impact_cli_text_and_output_file(tmp_path, capsys):
    proj, db, report = _changed_report(tmp_path)
    report_file = tmp_path / "change.json"
    report_file.write_text(json.dumps(report), encoding="utf-8")
    out_file = tmp_path / "impact.json"
    assert main([
        "change-impact", "--diff", str(report_file), "--db", str(db),
        "--format", "json", "--output", str(out_file),
    ]) == 0
    assert capsys.readouterr().out == ""
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert loaded["summary"]["changed_symbols"] == 1
    assert main(["change-impact", "--diff", str(report_file), "--db", str(db)]) == 0
    text = capsys.readouterr().out
    assert "Base::f" in text
    assert "Changed symbols: 1" in text


def test_change_impact_rejects_unsupported_schema(tmp_path):
    with pytest.raises(ChangeImpactError, match="schema_version"):
        analyze_change_report({"schema_version": 99, "files": []}, project=str(tmp_path))


def test_change_impact_warns_for_unindexed_and_deleted_files(tmp_path):
    proj, db, report = _changed_report(tmp_path)
    report["files"].append({
        "path": "src/not-indexed.c", "old_path": None, "new_path": "src/not-indexed.c",
        "status": "added", "binary": False, "hunks": [],
        "changed_ranges": {"old": [], "new": [[1, 1]]}, "stats": {"added": 1, "deleted": 0},
    })
    report["files"].append({
        "path": "src/gone.c", "old_path": "src/gone.c", "new_path": None,
        "status": "deleted", "binary": False, "hunks": [],
        "changed_ranges": {"old": [[1, 1]], "new": []}, "stats": {"added": 0, "deleted": 1},
    })
    result = analyze_change_report(report, project=str(proj), db_path=str(db))
    warnings = "\n".join(result["warnings"])
    assert "src/not-indexed.c" in warnings
    assert "deleted file is not resolved" in warnings
    assert result["summary"]["unindexed_changed_files"] == 1


def test_change_impact_mcp_tool_maps_relative_diff_path(tmp_path):
    from cppgraph.mcp_server import TOOLS, call_tool
    from cppgraph.query import Query

    proj, db, report = _changed_report(tmp_path)
    (proj / "change.json").write_text(json.dumps(report), encoding="utf-8")
    tool = next(t for t in TOOLS if t["name"] == "cppgraph_change_impact")
    props = tool["inputSchema"]["properties"]
    assert tool["inputSchema"]["required"] == ["diff"]
    assert "projectPath" in props and "max_chars" in props
    assert tool["outputSchema"]["type"] == "object"
    assert "summary" in tool["outputSchema"]["properties"]

    q = Query(str(db), project=str(proj))
    try:
        out = call_tool(q, "cppgraph_change_impact", {"diff": "change.json", "depth": 1, "limit": 10})
    finally:
        q.close()
    result = json.loads(out)
    assert result["summary"]["changed_symbols"] == 1
    assert result["symbols"][0]["qualified"] == "Base::f"


def test_change_impact_mcp_budget_keeps_valid_json(tmp_path):
    from cppgraph.mcp_server import call_tool
    from cppgraph.query import Query

    proj, db, report = _changed_report(tmp_path)
    (proj / "change.json").write_text(json.dumps(report), encoding="utf-8")
    q = Query(str(db), project=str(proj))
    try:
        out = call_tool(q, "cppgraph_change_impact", {"diff": "change.json", "max_chars": 256})
    finally:
        q.close()
    result = json.loads(out)
    assert result.get("truncated") is True
    assert len(out) <= 256


def _mcp_send(proc, message):
    proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
    proc.stdin.flush()


def _mcp_recv(proc):
    line = proc.stdout.readline()
    assert line, "MCP server closed stdout"
    return json.loads(line.decode("utf-8"))


def test_change_impact_mcp_stdio_end_to_end(tmp_path):
    proj, db, report = _changed_report(tmp_path)
    report_file = tmp_path / "change.json"
    report_file.write_text(json.dumps(report), encoding="utf-8")
    # Make the dynamically resolved project point at the test database (test
    # fixture built the DB outside the project directory).
    (proj / ".cppgraph").mkdir(exist_ok=True)
    (proj / ".cppgraph" / "config.json").write_text(
        json.dumps({"db_path": str(db)}), encoding="utf-8"
    )
    neutral = tmp_path / "neutral"
    neutral.mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1]) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(
        [sys.executable, "-m", "cppgraph.mcp_server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(neutral), env=env,
    )
    try:
        _mcp_send(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "pytest", "version": "0"}}})
        init = _mcp_recv(proc)
        assert init["result"]["serverInfo"]["name"] == "cppgraph"
        assert "cppgraph_change_impact" in init["result"]["instructions"]
        _mcp_send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _mcp_send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = {t["name"]: t for t in _mcp_recv(proc)["result"]["tools"]}
        assert "diff" in tools["cppgraph_change_impact"]["inputSchema"]["properties"]
        assert "projectPath" in tools["cppgraph_change_impact"]["inputSchema"]["properties"]

        _mcp_send(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "cppgraph_change_impact",
            "arguments": {"diff": str(report_file), "projectPath": str(proj),
                          "depth": 1, "limit": 10},
        }})
        response = _mcp_recv(proc)

        assert response["result"]["isError"] is False, response
        data = json.loads(response["result"]["content"][0]["text"])
        assert response["result"]["structuredContent"] == data
        assert data["summary"]["changed_symbols"] == 1
        assert data["symbols"][0]["qualified"] == "Base::f"
        assert any(item["symbol"]["qualified"] == "main"
                   for level in data["symbols"][0]["impact"]["levels"]
                   for item in level["items"])
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.wait(timeout=10)


def test_partial_mcp_envelope_and_large_ranges(tmp_path):
    import sqlite3
    from cppgraph.mcp_server import _handle
    from cppgraph.query import Query
    from cppgraph.change_impact import _unmapped_ranges

    proj, db, report = _changed_report(tmp_path)
    (proj / "change.json").write_text(json.dumps(report), encoding="utf-8")
    with sqlite3.connect(db) as con:
        con.execute("INSERT OR REPLACE INTO meta VALUES ('incomplete_units','1')")
    q = Query(str(db), project=str(proj))
    try:
        for budget in (256, 12000):
            response = _handle(q, {"id": 1, "method": "tools/call", "params": {
                "name": "cppgraph_change_impact",
                "arguments": {"diff": "change.json", "max_chars": budget}}})
            text = response["result"]["content"][0]["text"]
            assert len(text) <= budget
            assert json.loads(text)["incomplete_units"] == 1
            assert response["result"]["structuredContent"] == json.loads(text)
    finally:
        q.close()
    assert _unmapped_ranges([(1, 10**9), (2, 5)], [
        {"_ranges": [[2, 4], [7, 10**9]]}]) == [[1, 1], [5, 6]]


def test_batch_symbol_queries_and_preview(tmp_path):
    from cppgraph.change_impact import _symbol_candidates, _match_symbols
    from cppgraph.store import Store
    _, db, _ = build(tmp_path)
    with Store(db) as store:
        paths = [r["path"] for r in store.files()]
        statements = []
        store.con.set_trace_callback(statements.append)
        groups = _symbol_candidates(store, paths)
        assert sum(bool(v) for v in groups.values()) >= 2
        assert len(statements) == 2
    result = _match_symbols([({"line": 1, "end_line": 10**9}, "nodes")],
                            [(1, 500), (4, 10**9)])[0]
    assert result["_ranges"] == [[1, 10**9]]
    assert result["_count"] == 10**9
    assert result["_changed_lines"] == list(range(1, 257))


def test_mcp_missing_project_marks_error(tmp_path):
    from cppgraph.mcp_server import _handle, ProjectHub
    response = _handle(ProjectHub(), {"id": 1, "method": "tools/call", "params": {
        "name": "cppgraph_change_impact",
        "arguments": {"projectPath": str(tmp_path / "missing"), "diff": "change.json"}}})
    assert response["result"]["isError"] is True


def test_innermost_equal_and_crossing_spans():
    from cppgraph.change_impact import _match_symbols
    spans = [(1, 7), (1, 5), (1, 5), (4, 8), (4, 9), (10, 12)]
    rows = [({"id": i, "line": a, "end_line": b}, "nodes")
            for i, (a, b) in enumerate(spans)]
    matched = _match_symbols(rows, [(1, 12)])
    assert [m["_innermost"] for m in matched] == [False, True, True, True, False, True]
