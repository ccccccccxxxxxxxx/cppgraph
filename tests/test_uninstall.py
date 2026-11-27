import json

from cppgraph.install_clients import install_claude, uninstall


def test_uninstall_claude_keeps_other_servers(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    assert "updated" in install_claude(str(proj), "python.exe", "graph.db")
    path = proj / ".mcp.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["mcpServers"]["other"] = {"command": "other"}
    path.write_text(json.dumps(data), encoding="utf-8")

    assert "removed cppgraph" in uninstall("claude", str(proj), scope="project")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "cppgraph" not in data["mcpServers"]
    assert "other" in data["mcpServers"]


def test_uninstall_claude_removes_own_file(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    install_claude(str(proj), "python.exe", "graph.db")
    path = proj / ".mcp.json"
    assert path.is_file()
    uninstall("claude", str(proj), scope="project")
    assert not path.exists()


def test_uninstall_dsh_block_and_agents(tmp_path, monkeypatch):
    home = tmp_path / "dsh"
    home.mkdir()
    monkeypatch.setenv("DSH_HOME", str(home))
    (home / "cordis.patch.yml").write_text(
        """- insert:
    - id: mcp-cppgraph
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: cppgraph
        transport: stdio
        command: "python.exe"
        args: ["-m", "cppgraph.mcp_server"]
- insert:
    - id: mcp-other
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: other
""",
        encoding="utf-8",
    )
    (home / "AGENTS.md").write_text(
        """## other
keep me

## cppgraph
Use cppgraph tools.
""",
        encoding="utf-8",
    )

    assert "removed cppgraph" in uninstall("dsh", str(tmp_path))
    text = (home / "cordis.patch.yml").read_text(encoding="utf-8")
    assert "mcp-cppgraph" not in text
    assert "serverName: cppgraph" not in text
    assert "mcp-other" in text
    agents = (home / "AGENTS.md").read_text(encoding="utf-8")
    assert "## cppgraph" not in agents
    assert "## other" in agents
