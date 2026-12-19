import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from cppgraph.cli import main
from cppgraph.compdb import _normalize_args
from cppgraph.indexer import index_project
from cppgraph.query import Query
from cppgraph.store import Store
from test_pipeline import make_project


def test_nested_responses_and_msvc_flags(tmp_path):
    (tmp_path / "a.rsp").write_text('-std:c++17 @b.rsp /external:I"dir one"', encoding="utf16")
    (tmp_path / "b.rsp").write_text('-external:I ext -external:W0 @a.rsp')
    args, _, _, warnings = _normalize_args(["cl.exe", "@a.rsp"], str(tmp_path), "cl.exe")
    assert "-std=c++17" in args and "-external:W0" not in args
    assert args.count("-isystem") == 2
    assert str(tmp_path / "ext") in args and str(tmp_path / "dir one") in args
    assert len(warnings) == 1 and "recursive" in warnings[0]
    args, _, _, warnings = _normalize_args(["gcc", "@missing.rsp"], str(tmp_path), "gcc")
    assert "missing.rsp" in warnings[0] and "@missing.rsp" not in args


def test_modes_and_cli_persistence(tmp_path):
    project = make_project(tmp_path)
    args = ["index", "-p", str(project), "-j", "2", "--quiet", "--memory-limit", "2G"]
    assert main(args) == 0
    db = project / ".cppgraph/graph.db"
    q = Query(db)
    try:
        assert "mode: standard" in q.status()
        assert "helper" in q.context("helper")
        assert "main.cpp:" in q.references("helper")
        assert main([*args, "--mode", "basic"]) == 0
        assert "--mode standard" in q.callees("main", relation="candidate")
        assert main(args) == 0 and "mode: basic" in q.status()
        with pytest.raises(SystemExit) as exc:
            main([*args, "--mode", "full"])
        assert exc.value.code == 2
        assert main(args) == 0 and "mode: basic" in q.status()
    finally:
        q.close()


def test_resume_committed_and_pending_batches(tmp_path, monkeypatch):
    proj = tmp_path / "p"
    proj.mkdir()
    entries = []
    for i in range(17):
        path = proj / f"s{i}.c"
        path.write_text(f"int f{i}(void){{return {i};}}")
        entries.append(dict(directory=str(proj), file=path.name, arguments=["clang", "-c", path.name]))
    (proj / "compile_commands.json").write_text(json.dumps(entries))
    db = str(tmp_path / "graph.db")

    def run():
        return index_project(str(proj), db_path=db, quiet=True, jobs=2, mode="standard")

    def fail(store):
        raise RuntimeError("aborted publish")

    with monkeypatch.context() as patch:
        patch.setattr(Store, "gc", fail)
        with pytest.raises(RuntimeError, match="aborted publish"):
            run()
    with Store(db) as old:
        assert old.stats()["nodes"] == 0
    (proj / "s1.c").write_text("void replaced(void){}")
    result = run()
    assert result["resumed"] == 16 and result["success"] == 17
    assert not Path(db + ".resume").exists()
    with Store(db) as ready:
        assert ready.search("replaced") and not ready.search("f1")
        assert ready.con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert ready.con.execute("SELECT 1 FROM sqlite_master WHERE name='ix_uc_page'").fetchone()
    assert run()["dirty"] == 0


@pytest.mark.parametrize("constraint", [{"timeout": 0.001}, {"memory_limit": 1}])
def test_resource_limit_retries(tmp_path, constraint):
    proj = make_project(tmp_path)
    result = index_project(str(proj), jobs=2, quiet=True, **constraint)
    assert result["failed"] > 0
    assert index_project(str(proj), jobs=1, quiet=True)["success"] == result["failed"]


def test_standard_cross_unit_callback_and_owner_gc(tmp_path):
    files = {"a.c": "typedef void (*F)(void); void run(F f){ f(); }",
             "b.c": "void run(void (*f)(void)); void target(void){} void start(void){run(target);}"}
    entries = []
    for name, code in files.items():
        (tmp_path / name).write_text(code)
        entries.append(dict(directory=str(tmp_path), file=name, arguments=["clang", "-c", name]))
    (tmp_path / "compile_commands.json").write_text(json.dumps(entries))
    def run():
        return index_project(str(tmp_path), mode="standard", quiet=True, jobs=1)
    q = Query(run()["db"])
    try:
        assert "candidate target" in q.unresolved(category="indirect")
        (tmp_path / "b.c").write_text(files["b.c"].replace("target", "new_target"))
        assert run()["dirty"] == 1
        text = q.unresolved(category="indirect")
        assert "candidate target" not in text and "candidate new_target" in text
        assert not q.store.con.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        q.close()


def test_interrupted_refresh_retains_last_graph(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    options = dict(jobs=2, quiet=True, mode="standard")
    db = index_project(str(project), **options)["db"]
    helper = project / "src/helper.cpp"
    helper.write_text(helper.read_text() + "\nint extra(){return 1;}\n")
    q = Query(db)
    try:
        def abort(store):
            assert not q.store.search("extra")
            raise KeyboardInterrupt()
        with monkeypatch.context() as patch:
            patch.setattr(Store, "gc", abort)
            with pytest.raises(KeyboardInterrupt):
                index_project(str(project), **options)
        assert not q.store.search("extra")
        result = index_project(str(project), **options)
        assert result["resumed"] == 1 and q.store.search("extra")
        assert q.store.stats()["nodes"] == result["nodes"]
    finally:
        q.close()


def _exit_worker(pipe, args):
    pipe.recv()


def test_worker_exit_does_not_lose_other_results(tmp_path, monkeypatch):
    from cppgraph import stream

    project = make_project(tmp_path)
    # Simulate one failed parser. Replacement workers use the normal entry point.
    ctx = stream.mp.get_context("spawn")

    class Context:
        Pipe = staticmethod(ctx.Pipe)
        first = True

        def Process(self, *, target, args):
            proc = ctx.Process(target=_exit_worker if self.first else target, args=args)
            self.first = False
            return proc

    with monkeypatch.context() as patch:
        patch.setattr(stream, "mp", SimpleNamespace(get_context=lambda *args: Context()))
        result = index_project(str(project), quiet=True, jobs=1)
    assert result["failed"] == 1 and result["success"] == 3
    assert index_project(str(project), quiet=True, jobs=1)["dirty"] == 1


def test_context_reuses_snippets_and_honors_graph_budget(tmp_path, monkeypatch):
    project = make_project(tmp_path)
    db = index_project(str(project), quiet=True, jobs=1)["db"]
    q = Query(db)
    reads = []
    original = Path.read_bytes
    def read(path):
        reads.append(path)
        return original(path)
    try:
        monkeypatch.setattr(Path, "read_bytes", read)
        text = q.context("helper main", max_chars=300)
        assert "helper" in text and len(text) <= 300
        assert reads and len(set(reads)) == len(reads)
        root = q.store.resolve("main")[0]["id"]
        assert q.store.neighbors([root], "forward", limit=1) == q.store.neighbors([root], "forward")[:1]
    finally:
        q.close()
