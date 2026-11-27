import sys

from cppgraph.cli import main
from cppgraph.install_clients import install_claude

from test_pipeline import make_project


def test_agent_print_local_and_global(tmp_path):
    proj = make_project(tmp_path)
    db = str(proj / ".cppgraph" / "graph.db")

    assert main(
        ["agent", "--client", "all", "--local", "--print", "--project", str(proj), "--db", db]
    ) == 0
    assert main(
        ["agent", "--client", "all", "--global", "--print", "--project", str(proj), "--db", db]
    ) == 0


def test_claude_local_scope_omits_db_and_global_keeps_it(tmp_path):
    proj = make_project(tmp_path)
    db = str(proj / ".cppgraph" / "graph.db")

    local = install_claude(
        str(proj), "python.exe", db, print_only=True, scope="local", use_db=False
    )
    assert "--scope local" in local
    assert "--db" not in local

    user = install_claude(
        str(proj), "python.exe", db, print_only=True, scope="user", use_db=True
    )
    assert "--scope user" in user
    assert "--db" in user


class _FakeStdin:
    def __init__(self, tty: bool):
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_agent_menu_selects_one_client(monkeypatch, capsys, tmp_path):
    proj = make_project(tmp_path)
    db = str(proj / ".cppgraph" / "graph.db")
    monkeypatch.setattr(sys, "stdin", _FakeStdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": "1")
    assert main(["agent", "--local", "--print", "--project", str(proj), "--db", db]) == 0
    out = capsys.readouterr().out
    assert "Claude Code: local scope" in out
    assert "Codex:" not in out
    assert "DeepSeek Harness:" not in out


def test_agent_menu_selects_multiple_clients(monkeypatch, capsys, tmp_path):
    proj = make_project(tmp_path)
    db = str(proj / ".cppgraph" / "graph.db")
    monkeypatch.setattr(sys, "stdin", _FakeStdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": "1,2")
    assert main(["agent", "--local", "--print", "--project", str(proj), "--db", db]) == 0
    out = capsys.readouterr().out
    assert "Claude Code: local scope" in out
    assert "Codex:" in out
    assert "DeepSeek Harness:" not in out


def test_agent_non_interactive_requires_client(monkeypatch, capsys, tmp_path):
    proj = make_project(tmp_path)
    monkeypatch.setattr(sys, "stdin", _FakeStdin(False))
    assert main(["agent", "--local", "--print", "--project", str(proj)]) == 2
    out = capsys.readouterr()
    assert "needs --client" in (out.out + out.err)
