import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_top_level_help_format():
    proc = subprocess.run(
        [sys.executable, "-m", "cppgraph", "-h"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    out = proc.stdout
    assert "usage: cppgraph <subcommand> [options] [positional arguments]" in out
    assert "Command format:" in out
    assert "subcommands:" in out
    assert "Examples:" in out
    assert "cppgraph path main send_data" in out
    assert "Supplemental sources:" in out
    assert "cppgraph extra add" in out
    assert "cppgraph dataflow" in out


def _help(command):
    proc = subprocess.run(
        [sys.executable, "-m", "cppgraph", *command, "-h"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    return proc.stdout


def test_compile_db_is_explained_in_init_and_index_help():
    for command in (["init"], ["index"]):
        out = _help(command)
        assert "--compile-db" in out
        assert "compile_commands.json" in out
        assert "does NOT select which files" in out
        assert "D:/proj/build/compile_commands.json" in out
        assert "not the compile database" in out


def test_extra_source_help_is_explicit():
    for command in (["init"], ["index"]):
        out = _help(command)
        assert "--extra-source" in out
        assert "Add source files/dirs" in out

    out = _help(["extra", "add"])
    assert "--source-dir" in out
    assert "--include" in out
    assert "--compile-db" in out
    assert "--allow-external" in out
    assert "headers are parsed through source TUs" in out
