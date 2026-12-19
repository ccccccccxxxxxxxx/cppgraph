import json
from pathlib import Path

import pytest

from cppgraph.cli import main
from cppgraph.mcp_server import call_tool
from cppgraph.query import Query
from cppgraph.toolchain import align_gcc
from cppgraph.compdb import CompileEntry


def test_target_isolation_reuse_and_rejection(tmp_path, capsys, monkeypatch):
    src = tmp_path / "same.c"
    src.write_text("""#if CONFIG_A
void alpha(void){}
void run(void){alpha();}
#else
void beta(void){}
void run(void){beta();}
#endif
""")
    db = tmp_path / "compile_commands.json"
    entries = [
        dict(file=src.name, directory=str(tmp_path), output="a/same.o",
             arguments=["gcc", "-DCONFIG_A=1", "-c", src.name]),
        dict(file=src.name, directory=str(tmp_path),
             arguments=["gcc", "-DCONFIG_A=0", "-o", "b/same.o", "-c", src.name]),
    ]
    db.write_text(json.dumps(entries))
    def args(command, target):
        return [command, "--target", target, "--project", str(tmp_path)]
    def index(target, *options):
        return main(args("index", target) + ["-j", "1", "-q", *options])
    assert index("missing") == 1
    assert index("mixed", "--compile-db", str(db)) == 1
    assert index("../escape", "--compile-db", str(db)) == 1
    for name in ("a", "b"):
        assert index(name, "--compile-db", str(db), "--output-glob", name+"/*") == 0
        assert index(name) == 0
    assert index("a", "--output-glob", "empty/*") == 1
    assert main(args("status", "absent")) == 1
    for name, expected, excluded in [("a", "alpha", "beta"), ("b", "beta", "alpha")]:
        capsys.readouterr()
        assert main(args("callees", name) + ["run"]) == 0
        text = capsys.readouterr().out
        assert expected in text and excluded not in text
        q = Query(tmp_path / ".cppgraph/targets" / f"graph-{name}.db")
        try:
            assert "Build target: " + name in call_tool(q, "cppgraph_status", {})
            assert expected in call_tool(q, "cppgraph_callees", {"symbol": "run"})
        finally:
            q.close()
    assert not (tmp_path / ".cppgraph/graph.db").exists()
    watched = {}
    monkeypatch.setattr("cppgraph.indexer.watch", lambda project, **options: watched.update(options))
    assert main(args("watch", "a")) == 0
    assert watched["build_target"] == "a" and watched["output_glob"] == "a/*"
    assert Path(watched["compile_db"]) == db


def test_probe_only_uses_explicit_executable_and_safe_flags(tmp_path, monkeypatch):
    from types import SimpleNamespace
    exe = tmp_path / "compiler.exe"
    exe.touch()
    calls = []
    def run(cmd, **kwargs):
        calls.append(cmd)
        assert cmd[0] == str(exe.resolve())
        return SimpleNamespace(returncode=0, stdout=b"arm-none-eabi\n", stderr=(
            f"#include <...> search starts here:\n {tmp_path}\nEnd of search list.\n").encode())
    monkeypatch.setattr("cppgraph.toolchain.subprocess.run", run)
    entry = CompileEntry(str(tmp_path), "sample.cpp",
                         ["-fplugin=bad", "-Bbad", "-DTEST", "-mcpu=cortex-m4"], compiler="untrusted")
    align_gcc([entry], str(exe))
    assert len(calls) == 2 and calls[1][1:4] == ["-x", "c++", "-mcpu=cortex-m4"]
    assert "bad" not in " ".join(calls[1][1:])
    assert entry.target == "arm-none-eabi" and str(tmp_path) in entry.args
    entry.target = "other"
    with pytest.raises(ValueError, match="conflicts"):
        align_gcc([entry], str(exe))
    with pytest.raises(ValueError, match="absolute"):
        align_gcc([entry], "gcc")
