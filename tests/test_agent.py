import json
import sys

import pytest

from cppgraph.cli import main

from test_pipeline import make_project


class _FakeStdin:
    def __init__(self, tty: bool):
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_mcp_reload_print_all_is_project_neutral(capsys):
    assert main(["mcp", "reload", "--client", "all", "--print"]) == 0
    out = capsys.readouterr().out
    assert "Claude Code:" in out and "Codex:" in out and "DeepSeek Harness:" in out
    assert "--db" not in out


def test_mcp_reload_print_explicit_db(tmp_path, capsys):
    db = str(tmp_path / "pinned.db")
    assert main(["mcp", "reload", "--client", "claude", "--print", "--db", db]) == 0
    assert "--db" in capsys.readouterr().out


def test_mcp_reload_menu_selects_one_client(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _FakeStdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": "1")
    assert main(["mcp", "reload", "--print"]) == 0
    out = capsys.readouterr().out
    assert "Claude Code:" in out
    assert "Codex:" not in out
    assert "DeepSeek Harness:" not in out


def test_mcp_reload_menu_selects_multiple_clients(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _FakeStdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": "1,2")
    assert main(["mcp", "reload", "--print"]) == 0
    out = capsys.readouterr().out
    assert "Claude Code:" in out and "Codex:" in out
    assert "DeepSeek Harness:" not in out


def test_mcp_reload_non_interactive_requires_client(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", _FakeStdin(False))
    assert main(["mcp", "reload", "--print"]) == 2
    out = capsys.readouterr()
    assert "needs --client" in (out.out + out.err)


def test_mcp_uninstall_dsh_and_confirmation(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "dsh-home"))
    assert main(["mcp", "reload", "--client", "dsh"]) == 0
    config = tmp_path / "dsh-home" / "cordis.patch.yml"
    assert "cppgraph.mcp_server" in config.read_text(encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", _FakeStdin(False))
    assert main(["mcp", "uninstall", "--client", "dsh"]) == 2
    assert "--yes" in capsys.readouterr().err
    assert main(["mcp", "uninstall", "--client", "dsh", "--yes"]) == 0
    assert "serverName: cppgraph" not in config.read_text(encoding="utf-8")


@pytest.mark.parametrize("command", ["agent", "install", "uninstall"])
def test_removed_mcp_management_commands_rejected(command):
    with pytest.raises(SystemExit) as exc:
        main([command])
    assert exc.value.code == 2


def test_init_interactive_mcp_registration(tmp_path, monkeypatch, capsys):
    proj = make_project(tmp_path)
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "dsh-home"))
    monkeypatch.setattr(sys, "stdin", _FakeStdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": "3")
    assert main(["init", "--project", str(proj), "--compile-db", str(proj / "compile_commands.json")]) == 0
    dsh = (tmp_path / "dsh-home" / "cordis.patch.yml").read_text(encoding="utf-8")
    assert "serverName: cppgraph" in dsh and "--db" not in dsh


def test_init_no_mcp_skips_prompt(tmp_path, monkeypatch, capsys):
    proj = make_project(tmp_path)
    monkeypatch.setattr(sys, "stdin", _FakeStdin(True))
    monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(AssertionError("prompted")))
    assert main(["init", "--project", str(proj), "--no-mcp",
                 "--compile-db", str(proj / "compile_commands.json")]) == 0
    assert "MCP registration skipped" not in capsys.readouterr().out


def test_init_noninteractive_skips_mcp_prompt(tmp_path, monkeypatch, capsys):
    proj = make_project(tmp_path)
    monkeypatch.setattr(sys, "stdin", _FakeStdin(False))
    monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(AssertionError("prompted")))
    assert main(["init", "--project", str(proj), "--compile-db", str(proj / "compile_commands.json")]) == 0
