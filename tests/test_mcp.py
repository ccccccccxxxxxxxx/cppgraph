import json
import os
import subprocess
import sys
from pathlib import Path

from cppgraph.cli import main

from test_pipeline import build, make_project

ROOT = Path(__file__).resolve().parents[1]


def _send(proc, obj):
    proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
    proc.stdin.flush()


def _recv(proc):
    line = proc.stdout.readline()
    assert line, "server closed stdout"
    return json.loads(line.decode("utf-8"))


def test_mcp_handshake_and_path(tmp_path):
    proj, db, _ = build(tmp_path)
    proc = subprocess.Popen(
        [sys.executable, "-m", "cppgraph.mcp_server", "--db", str(db)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
    )
    try:
        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "0"},
                },
            },
        )
        init = _recv(proc)
        assert init["result"]["serverInfo"]["name"] == "cppgraph"
        assert "tools" in init["result"]["capabilities"]

        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = _recv(proc)["result"]["tools"]
        names = {t["name"] for t in tools}
        assert "cppgraph_path" in names
        assert "cppgraph_callers" in names
        assert "cppgraph_unresolved" in names
        assert "cppgraph_references" in names
        assert "cppgraph_help" in names
        assert "cppgraph_help" in init["result"]["instructions"]
        _send(proc, {"jsonrpc": "2.0", "id": 20, "method": "tools/call",
                     "params": {"name": "cppgraph_help", "arguments": {
                         "topic": "performance", "language": "cn"}}})
        reply = _recv(proc)["result"]
        assert not reply["isError"]
        assert "内存软预算" in reply["content"][0]["text"]

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "cppgraph_path",
                    "arguments": {"from": "main", "to": "helper", "max_depth": 4},
                },
            },
        )
        result = _recv(proc)["result"]
        assert not result.get("isError")
        assert "helper" in result["content"][0]["text"]

        # path needs both endpoints; the guard should point at the right tools.
        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "cppgraph_path", "arguments": {"from": "main"}},
            },
        )
        result = _recv(proc)["result"]
        assert "needs both" in result["content"][0]["text"]

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "cppgraph_implementations", "arguments": {"symbol": "Base"}},
            },
        )
        result = _recv(proc)["result"]
        assert "Derived" in result["content"][0]["text"]

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "cppgraph_node", "arguments": {"file": "src/main.cpp"}},
            },
        )
        result = _recv(proc)["result"]
        assert "File:" in result["content"][0]["text"]

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "cppgraph_cycles", "arguments": {}},
            },
        )
        result = _recv(proc)["result"]
        assert "No include cycles" in result["content"][0]["text"]

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "cppgraph_unresolved",
                    "arguments": {"limit": 5},
                },
            },
        )
        result = _recv(proc)["result"]
        assert "unresolved" in result["content"][0]["text"].lower()
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.wait(timeout=10)


def test_mcp_auto_discovery(tmp_path):
    proj = make_project(tmp_path)
    assert main([
        "init", "--project", str(proj),
        "--compile-db", str(proj / "compile_commands.json"),
        "--index", "--jobs", "1",
    ]) == 0

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.Popen(
        [sys.executable, "-m", "cppgraph.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(proj),
        env=env,
    )
    try:
        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "0"},
                },
            },
        )
        assert _recv(proc)["result"]["serverInfo"]["name"] == "cppgraph"
        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {t["name"] for t in _recv(proc)["result"]["tools"]}
        assert "cppgraph_path" in names
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.wait(timeout=10)


def _indexed_for_mcp(tmp_path):
    proj = make_project(tmp_path)
    assert main([
        "init", "--project", str(proj),
        "--compile-db", str(proj / "compile_commands.json"),
        "--index", "--jobs", "1",
    ]) == 0
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return proj, env


def _mcp_proc(cwd, env):
    return subprocess.Popen(
        [sys.executable, "-m", "cppgraph.mcp_server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(cwd), env=env,
    )


def _initialize_payload(params=None):
    base = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    }
    if params:
        base.update(params)
    return {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": base}


def test_mcp_project_path_without_default_project(tmp_path):
    proj, env = _indexed_for_mcp(tmp_path)
    proc = _mcp_proc(ROOT, env)
    try:
        _send(proc, _initialize_payload())
        assert _recv(proc)["result"]["serverInfo"]["name"] == "cppgraph"
        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = {t["name"]: t for t in _recv(proc)["result"]["tools"]}
        assert "projectPath" in tools["cppgraph_search"]["inputSchema"]["properties"]
        assert "projectPath" not in tools["cppgraph_help"]["inputSchema"]["properties"]

        _send(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                     "params": {"name": "cppgraph_search", "arguments": {"query": "main"}}})
        missing = _recv(proc)["result"]
        assert not missing["isError"]
        assert "projectPath" in missing["content"][0]["text"]

        _send(proc, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                     "params": {"name": "cppgraph_search",
                                "arguments": {"query": "main", "projectPath": str(proj)}}})
        found = _recv(proc)["result"]
        assert not found["isError"]
        assert "main" in found["content"][0]["text"]
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.wait(timeout=10)


def test_mcp_roots_list_selects_default_project(tmp_path):
    proj, env = _indexed_for_mcp(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    proc = _mcp_proc(elsewhere, env)
    try:
        _send(proc, _initialize_payload({"capabilities": {"roots": {}}}))
        assert _recv(proc)["result"]["serverInfo"]["name"] == "cppgraph"
        root_request = _recv(proc)
        assert root_request["method"] == "roots/list"
        _send(proc, {"jsonrpc": "2.0", "id": root_request["id"],
                     "result": {"roots": [{"uri": proj.as_uri(), "name": "cppgraph-test"}]}})
        _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        _send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                     "params": {"name": "cppgraph_search", "arguments": {"query": "main"}}})
        result = _recv(proc)["result"]
        assert not result["isError"]
        assert "main" in result["content"][0]["text"]
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        proc.wait(timeout=10)


def test_mcp_status_defaults_to_compact_summary(tmp_path):
    from cppgraph.mcp_server import call_tool
    from cppgraph.query import Query

    proj, db, _ = build(tmp_path)
    q = Query(str(db), project=str(proj))
    try:
        summary = call_tool(q, "cppgraph_status", {})
        assert "mode: standard" in summary
        assert "Project parse success rate:" in summary
        assert "Compile inputs:" not in summary and "db:" not in summary
        detail = call_tool(q, "cppgraph_status", {"detail": "normal"})
        assert "Compile inputs:" in detail
    finally:
        q.close()
