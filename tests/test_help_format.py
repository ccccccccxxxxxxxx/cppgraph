import subprocess
import sys
import pytest
from cppgraph.cli import build_parser, main
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_command_groups_and_short_options():
    parser = build_parser()
    text = parser.format_help()
    for command in parser._actions[-1].choices:
        assert f"  {command:17} " in text
    args = parser.parse_args(["index", "-p", "src", "-j", "4", "-q"])
    assert (args.project, args.jobs, args.quiet) == ("src", 4, True)
    args = parser.parse_args(["callers", "main", "-d", "3", "-n", "8"])
    assert (args.depth, args.limit) == (3, 8)
    assert parser.parse_args(["context", "motor", "control"]).query == ["motor", "control"]


@pytest.mark.parametrize("args", [[], ["path"], ["sources", "add"]])
def test_help_forms_match(args, capsys):
    outputs = []
    for argv in (["help", *args], [*args, "-h"], [*args, "--help"]):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == 0
        outputs.append(capsys.readouterr().out)
    assert len(set(outputs)) == 1
    if not args:
        assert main([]) == 0
        assert capsys.readouterr().out == outputs[0]


@pytest.mark.parametrize("name", ["query", "explore", "node", "extra", "sync", "dataflow"])
def test_removed_commands(name):
    with pytest.raises(SystemExit) as exc:
        main([name])
    assert exc.value.code == 2


def test_top_level_help_format():
    proc = subprocess.run(
        [sys.executable, "-m", "cppgraph", "-h"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0
    out = proc.stdout
    assert "usage: cppgraph <subcommand> [options] [positional arguments]" in out
    assert "Command format:" in out
    assert "subcommands:" in out
    assert "Examples:" in out
    assert "cppgraph path main send_data" in out
    assert "Supplemental sources:" in out
    assert "cppgraph sources add" in out
    assert "cppgraph references" in out


def _help(command):
    proc = subprocess.run(
        [sys.executable, "-m", "cppgraph", *command, "-h"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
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

    out = _help(["sources", "add"])
    assert "--source-dir" in out
    assert "--include" in out
    assert "--compile-db" in out
    assert "--allow-external" in out
    assert "headers are parsed through source TUs" in out


@pytest.mark.parametrize("topic", ["overview", "index", "references", "sources add",
                                   "performance", "recovery", "modes", "troubleshooting"])
@pytest.mark.parametrize("language", ["en", "cn"])
def test_mcp_matches_cli_help(topic, language, capsys):
    from cppgraph.mcp_server import call_tool

    words = [] if topic == "overview" else topic.split()
    flags = ["--cn"] if language == "cn" else []
    result = call_tool(None, "cppgraph_help", {"topic": topic, "language": language})
    for args in (["help", *words, *flags], ["help", *flags, *words]):
        with pytest.raises(SystemExit) as exc:
            main(args)
        assert exc.value.code == 0
        assert capsys.readouterr().out.strip() == result.strip()
    if language == "cn":
        assert any("\u4e00" <= c <= "\u9fff" for c in result)


def test_all_help_topics_and_translations():
    import argparse
    from cppgraph.help_cn import COMMANDS, OPTIONS_CN
    from cppgraph.help_topics import children, GUIDES
    from cppgraph.mcp_server import TOOLS, call_tool

    def commands(parser, prefix=""):
        for key, child in children(parser).items():
            topic = prefix + key
            yield topic, child
            yield from commands(child, topic + " ")

    pages = dict(commands(build_parser()))
    assert set(COMMANDS) == set(pages)
    schema = next(t["inputSchema"] for t in TOOLS if t["name"] == "cppgraph_help")
    assert set(schema["properties"]["topic"]["enum"]) == {"overview", *pages, *GUIDES}
    for topic, parser in pages.items():
        text = call_tool(None, "cppgraph_help", {"topic": topic, "language": "cn"})
        assert COMMANDS[topic] in text
        for action in parser._actions:
            if action.help and action.help != argparse.SUPPRESS:
                assert action.help in OPTIONS_CN
            for flag in action.option_strings:
                assert flag in text


def test_help_errors_budget_and_language_isolation(capsys):
    from cppgraph.mcp_server import call_tool

    for bad in ({"topic": "index --force"}, {"language": "unknown"},
                {"topic": None}, {"execute": True}):
        with pytest.raises(ValueError):
            call_tool(None, "cppgraph_help", bad)
    with pytest.raises(SystemExit) as exc:
        main(["help", "missing", "--cn"])
    assert exc.value.code == 2
    assert "未知帮助主题" in capsys.readouterr().err
    text = call_tool(None, "cppgraph_help", {"language": "cn", "max_chars": 256})
    assert len(text) <= 256 and "truncated" in text
    assert "Command format:" in call_tool(None, "cppgraph_help", {})
