import io
import sys
import threading
from cppgraph import stream

import pytest

from cppgraph.cli import main
from cppgraph.progress import IndexProgress
from test_pipeline import make_project


@pytest.mark.parametrize("jobs", ["1", "2"])
def test_index_progress_and_log(tmp_path, capsys, jobs):
    project = make_project(tmp_path)
    args = ["--project", str(project), "--jobs", jobs, "--log"]
    assert main(["index", *args]) == 0
    out = capsys.readouterr()
    assert not out.out and "\r" not in out.err
    for phase in ("Scan", "Parse", "Write"):
        assert f"{phase} [################] 100% 4/4" in out.err
    assert "Merging symbols" in out.err and "Committing index" in out.err
    log = project / ".cppgraph/index.log"
    first = log.read_text(encoding="utf-8")
    assert first.count("Parsed ") == 4 and "main.cpp" in first
    assert "indexed 4 TU" in first
    assert main(["index", *args, "--quiet"]) == 0
    out = capsys.readouterr()
    assert not out.err and "indexed 0 TU" in out.out
    second = log.read_text(encoding="utf-8")
    assert second.startswith(first) and "indexed 0 TU" in second[len(first):]


def test_custom_log_and_failure(tmp_path, monkeypatch, capsys):
    project = make_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    args = ["index", "--project", str(project), "--quiet", "--jobs", "1"]
    src = project / "src/helper.cpp"
    src.write_text("int broken(){return missingSymbol();}")
    log = tmp_path / "logs/details.log"
    assert main([*args, "--log", "logs/details.log"]) == 0
    assert not capsys.readouterr().err
    text = log.read_text(encoding="utf-8")
    assert "missingSymbol" in text and "(partial)" in text
    assert main([*args, "--log", str(log), "--compile-db", "missing.json"]) == 1
    assert "cannot read compile DB" in log.read_text(encoding="utf-8")
    before = src.read_bytes()
    assert main([*args, "--log", str(src)]) == 1
    assert src.read_bytes() == before


def test_waiting_heartbeat_and_terminal_cleanup(tmp_path, monkeypatch):
    waiting = threading.Event()

    class Terminal(io.StringIO):
        def isatty(self):
            return True

        def write(self, text):
            if "waiting" in text:
                waiting.set()
            return super().write(text)

    terminal = Terminal()
    monkeypatch.setattr(sys, "stderr", terminal)
    log = tmp_path / "run.log"
    with IndexProgress(False, log, interval=0.02) as progress:
        progress.update("Parse", 0, 1, "slow.cpp")
        assert waiting.wait(timeout=3)
        assert "waiting" in log.read_text(encoding="utf-8")
        progress.update("Parse", 1, 1, "")
    assert "\r" in terminal.getvalue() and terminal.getvalue().endswith("\n")
    assert "slow.cpp" in terminal.getvalue()
    assert not progress.thread.is_alive()


def test_parallel_progress_does_not_wait_for_first_file(monkeypatch, tmp_path):
    tasks = [{"tu": "a-slow.cpp"}, {"tu": "b-fast.cpp"}]
    reports = []

    def reverse_completion(items, *args):
        for task, path in reversed(items):
            path.write_bytes(stream.zlib.compress(stream.json.dumps([task, {}]).encode()))
            yield (task, path), None

    monkeypatch.setattr(stream, "scheduled", reverse_completion)
    with IndexProgress(True, None) as progress:
        monkeypatch.setattr(progress, "update", lambda *args: reports.append(args))
        results = list(stream.stream(tasks, (), 2, str(tmp_path / "db"), [], 2**30, 0,
                                     progress, {"resumed": 0}, []))
    assert reports[1] == ("Parse", 1, 2, "a-slow.cpp")
    assert results == tasks[::-1]


@pytest.mark.parametrize("command", [[], ["index"], ["sources", "add"]])
def test_help_alias(command, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["help", *command])
    assert exc.value.code == 0
    text = capsys.readouterr().out
    assert "usage: cppgraph" in text
    if command == ["index"]:
        assert "--log [FILE]" in text and ".cppgraph/index.log" in text
        assert "Progress and logs" in text and "10s" in text
        assert f"cppgraph {command[0]} --log" in text
