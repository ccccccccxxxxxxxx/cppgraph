"""On-demand help shared by the terminal and the read-only MCP server."""
import argparse

GROUPS = {
    "Project and index": "init keil index status diagnostics check files watch uninit",
    "Supplemental sources": "sources",
    "Code navigation": "search show references ast declarations type-definition type-hierarchy context implementations",
    "Calls and references": "callers callees tree path",
    "Change analysis": "impact affected change-impact cycles unresolved",
    "MCP and tools": "mcp doctor version",
}

MODES = """Index modes
  basic      Symbols, includes, calls, inheritance and diagnostics.
  standard   Adds unresolved-call evidence details. Default for new CLI indexes.

Check the current mode with cppgraph status. Existing indexes keep their mode.
Switching modes rebuilds the index. Use --db to keep separate indexes."""

PERFORMANCE = """Indexing large projects
  cppgraph index --mode standard --jobs 4 --memory-limit 8G --timeout 600 --log

--jobs limits parser processes. Reduce it if memory is tight.
--memory-limit sets a soft budget for the writer and parsers (default 8G).
K, M and G use powers of 1024. Native allocations may exceed the sampled budget.
--timeout limits each parser task in seconds (0 disables the timeout).
--log appends to PROJECT/.cppgraph/index.log. Use --log FILE for a custom path.
--quiet suppresses terminal progress while keeping requested file logs.

Use basic for graph navigation and standard for unresolved-call evidence
and C++ details. Try cppgraph help recovery after an interruption."""

RECOVERY = """Incremental updates and recovery
  cppgraph index --log
  cppgraph status
  cppgraph diagnostics --severity error

Re-run index after edits. Changes to tracked headers invalidate dependent units.
After interruption, repeat the same command without --force. Valid completed
parses in graph.db.resume are reused. Graph writes are replayed before publishing.
The last committed graph remains readable. Failed units retry on the next run.
After fixing previously missing generated headers, use cppgraph index --force
if changes were not detected. This skips checkpoints and reparses every unit."""

TROUBLESHOOTING = """Troubleshooting
  cppgraph check                 Check configuration and index health
  cppgraph doctor                Check Python, libclang and source access
  cppgraph status                Inspect mode, coverage and stale files
  cppgraph diagnostics           Locate compiler errors and missing headers

For a missing index, run cppgraph init --auto, then cppgraph index.
For partial results, verify compile_commands.json, include paths and generated
files. Failed parses can leave old results visible. Check diagnostics before
trusting an empty query. See cppgraph help performance or cppgraph help recovery."""

GUIDES = {"modes": MODES, "performance": PERFORMANCE, "recovery": RECOVERY,
          "troubleshooting": TROUBLESHOOTING}

EVIDENCE = "Unresolved call evidence requires standard mode. Indirect targets are not inferred."
REFERENCES = "Lists indexed semantic references (use sites) with file:line and context. Not variable dataflow. For only declaration/definition locations, use cppgraph_declarations or cppgraph_node."
AST_NOTE = "Reparses one translation unit on demand with libclang and prints a bounded Clang AST cursor tree. Read-only."
DECLARATIONS_NOTE = "Lists declaration/prototype and definition sites recovered from indexed node variants."
TYPE_DEFINITION_NOTE = "Resolves the declared type with libclang and returns its type definition site."
TYPE_HIERARCHY_NOTE = "Shows base types upward and derived types downward through inherits edges. Use implementations for method overrides."
NOTES = {
    "show": "Select overloads with a quoted qualified signature or id:<USR> from the candidate list.",
    "callers": EVIDENCE, "callees": EVIDENCE, "unresolved": EVIDENCE,
    "references": REFERENCES,
    "ast": AST_NOTE,
    "declarations": DECLARATIONS_NOTE,
    "type_definition": TYPE_DEFINITION_NOTE,
    "type_hierarchy": TYPE_HIERARCHY_NOTE,
    "status": "MCP calls default to detail=summary; pass detail=normal or full for paths and compile inputs. Check the mode and project parse success rate before interpreting missing results. Use a separate target database for another build, or pass projectPath to MCP tools.",
    "watch": "Uses the current index mode by default. See cppgraph help performance.",
    "mcp": "Use mcp reload to re-register user-level MCP config or mcp uninstall to remove it. MCP config is project-neutral; projects resolve by workspace root/roots/list or projectPath.",
    "diagnostics": "Project diagnostics are shown by default. Diagnostics caused by toolchain headers or compiler intrinsics are classified as toolchain: use --origin toolchain to expand them, or --origin all for both. detail=full with group_by=none also shows libclang ranges, notes, fix-its, category and option; fix-its are not applied.",
}


def children(parser):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def help_page(parser, topic="overview", language="en"):
    """Render an existing command without parsing arguments or invoking handlers."""
    if language not in ("en", "cn"):
        raise ValueError("language must be en or cn")
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError("Expected a help topic, e.g. index or performance")
    topic = " ".join(topic.split())
    if topic in GUIDES:
        if language == "cn":
            from .help_cn import GUIDES_CN
            return GUIDES_CN[topic]
        return GUIDES[topic]
    if topic != "overview":
        for word in topic.split():
            parser = children(parser).get(word)
            if parser is None:
                if language == "cn":
                    raise ValueError("未知帮助主题，请使用 cppgraph help --cn 查看命令列表")
                raise ValueError("Unknown help topic. Use overview for the command list.")
    if language == "cn":
        from .help_cn import render_cn
        return render_cn(parser, topic)
    return parser.format_help().rstrip()
