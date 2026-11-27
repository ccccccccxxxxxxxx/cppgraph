import shutil
from pathlib import Path

from cppgraph.cli import main
from cppgraph.project import (
    choose_auto_candidate,
    discover_auto_candidates,
    load_config,
)

from test_pipeline import make_project

FIXTURE = Path(__file__).parent / "fixtures" / "keil_demo"


def test_auto_finds_single_compile_db(tmp_path):
    proj = make_project(tmp_path)
    candidates = discover_auto_candidates(str(proj))
    assert [(c["kind"], Path(c["path"]).name) for c in candidates] == [
        ("compile_db", "compile_commands.json")
    ]

    assert main(
        [
            "init",
            "--auto",
            "--project", str(proj),
            "--index", "--jobs", "1",
        ]
    ) == 0
    cfg = load_config(str(proj))
    assert cfg["compile_db"] == str(proj / "compile_commands.json")
    assert (proj / ".cppgraph" / "graph.db").is_file()


def test_auto_multiple_requires_selection(tmp_path):
    proj = make_project(tmp_path)
    build = proj / "build-debug"
    build.mkdir()
    shutil.copy(proj / "compile_commands.json", build / "compile_commands.json")

    candidates = discover_auto_candidates(str(proj))
    assert len(candidates) == 2
    assert main(["init", "--auto", "--project", str(proj)]) == 2
    assert not (proj / ".cppgraph" / "config.json").exists()

    choice = choose_auto_candidate(candidates, ask=lambda _: "2")
    assert Path(choice["path"]) == build / "compile_commands.json"


def test_auto_finds_keil_project(tmp_path):
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)

    candidates = discover_auto_candidates(str(proj))
    assert len(candidates) == 1
    assert candidates[0]["kind"] == "keil"

    assert main(
        [
            "init",
            "--auto",
            "--project", str(proj),
            "--index", "--jobs", "1",
        ]
    ) == 0
    cfg = load_config(str(proj))
    assert cfg["compile_db"].endswith("compile_commands.json")
    assert Path(cfg["compile_db"]).is_file()
