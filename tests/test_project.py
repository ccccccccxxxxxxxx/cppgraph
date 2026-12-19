import shutil
from pathlib import Path

from cppgraph.cli import main
from cppgraph.project import initialize, load_config

from test_pipeline import make_project

FIXTURE = Path(__file__).parent / "fixtures" / "keil_demo"


def test_init_index_check(tmp_path):
    proj = make_project(tmp_path)
    compile_db = proj / "compile_commands.json"
    rc = main([
        "init",
        "--project", str(proj),
        "--compile-db", str(compile_db),
    ])
    assert rc == 0
    cfg = load_config(str(proj))
    assert cfg["compile_db"] == str(compile_db)
    assert cfg["project"] == str(proj)
    assert cfg["sample"].endswith(".cpp")
    assert (proj / ".cppgraph" / "config.json").is_file()

    rc = main(["index", "--project", str(proj), "--jobs", "1"])
    assert rc == 0
    assert (proj / ".cppgraph" / "graph.db").is_file()

    rc = main(["check", "--project", str(proj)])
    assert rc == 0

    # Re-running init is idempotent unless --force is used.
    rc = main(["init", "--project", str(proj)])
    assert rc == 0
    cfg2 = load_config(str(proj))
    assert cfg2["compile_db"] == cfg["compile_db"]

    # graphify/CodeGraph-style aliases and file listing.
    assert main(["search", "helper", "--project", str(proj)]) == 0
    assert main(["context", "helper", "--project", str(proj)]) == 0
    assert main(["files", "--project", str(proj), "--limit", "5"]) == 0
    assert main(["version"]) == 0
    assert main(["index", "--project", str(proj), "--jobs", "1"]) == 0

    # uninit removes the local index/config.
    assert main(["uninit", "--project", str(proj), "--yes"]) == 0
    assert not (proj / ".cppgraph").exists()


def test_init_external_compile_db(tmp_path):
    proj = make_project(tmp_path)
    build = tmp_path / "external-build"
    build.mkdir()
    shutil.copy(proj / "compile_commands.json", build / "compile_commands.json")

    rc = main([
        "init", "--project", str(proj),
        "--compile-db", str(build),
    ])
    assert rc == 0
    cfg = load_config(str(proj))
    assert cfg["compile_db"] == str(build / "compile_commands.json")

    assert main(["index", "--project", str(proj), "--jobs", "1"]) == 0
    assert main(["check", "--project", str(proj)]) == 0


def test_init_keil(tmp_path):
    proj = tmp_path / "keil"
    shutil.copytree(FIXTURE, proj)
    assert main(["init", "--project", str(proj), "--keil"]) == 0
    cfg = load_config(str(proj))
    assert cfg["compile_db"].endswith("compile_commands.json")
    assert main(["index", "--project", str(proj), "--jobs", "1"]) == 0
    assert main(["check", "--project", str(proj)]) == 0
