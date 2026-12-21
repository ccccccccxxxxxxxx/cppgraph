from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from typing import Any
from urllib.parse import unquote, urlparse

from . import __version__
from .help_topics import GROUPS, GUIDES, NOTES, help_page
from .query import Query
from .report_options import OPTIONS, options
from .reports import bounded

# The MCP stdio transport is newline-delimited JSON-RPC 2.0.  We implement the
# small surface Claude Code / Codex / DeepSeek Harness actually use, with no
# third-party dependency.  This matters on locked-down machines where installing
# the mcp SDK's dependency tree may be impossible; the protocol is stable.

TOOLS: list[dict[str, Any]] = [
    {
        "name": "cppgraph_search",
        "description": (
            "Search indexed C++ symbols (functions, methods, classes, fields) by "
            "name or qualified name. Use this before reading files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Symbol name or fragment, e.g. Scope_Init or Foo::bar."},
                "limit": {"type": "integer", "default": 15, "minimum": 1, "maximum": 100},
            },
            "required": ["query"],
        },
    },
    {
        "name": "cppgraph_node",
        "description": (
            "Show a symbol's definition, signature and direct callers/callees; "
            "or read a project file with line numbers and dependents using "
            "file/start/end."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Function/method/class name."},
                "file": {"type": "string", "description": "Project-relative or absolute file to read."},
                "start": {"type": "integer", "minimum": 1},
                "end": {"type": "integer", "minimum": 1},
            },
        },
    },
    {
        "name": "cppgraph_callers",
        "description": (
            "Who calls this symbol (upstream). Follows virtual overrides. Groups by caller symbol, "
            "reports full caller and call-site counts, and previews up to site_limit call sites per caller "
            "(default 3; 0 = all). Pass caller and site_limit=0 to drill down to all sites of one caller. "
            "To ask what a symbol calls, use cppgraph_callees or cppgraph_call_tree."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "depth": {"type": "integer", "default": 1, "minimum": 1, "maximum": 8},
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 200},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "cppgraph_callees",
        "description": (
            "What this symbol calls (downstream), with call-site locations. Groups by callee symbol, "
            "reports full symbol and call-site counts, and previews up to site_limit call sites per symbol "
            "(default 3; 0 = all). Pass callee and site_limit=0 to drill down to all sites of one callee. "
            "A leaf function legitimately has no callees; an empty result is "
            "not an error. For a multi-level tree use cppgraph_call_tree."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "depth": {"type": "integer", "default": 1, "minimum": 1, "maximum": 8},
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 200},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "cppgraph_call_tree",
        "description": (
            "Render a compact call tree from one symbol: direction=callees "
            "answers 'what does X call', direction=callers answers 'who calls "
            "X'. A one-line tree (only the root) means no calls in that "
            "direction; leaf functions are normal."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "direction": {"type": "string", "enum": ["callees", "callers"], "default": "callees"},
                "depth": {"type": "integer", "default": 3, "minimum": 1, "maximum": 8},
                "max_nodes": {"type": "integer", "default": 120, "minimum": 10, "maximum": 1000},
                "max_children": {"type": "integer", "default": 25, "minimum": 1, "maximum": 500},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "cppgraph_path",
        "description": (
            "Find shortest call paths from one symbol to another, hop by hop. "
            "Requires both 'from' and 'to'. For a single symbol's downstream "
            "calls use cppgraph_callees or cppgraph_call_tree (direction="
            "callees); cppgraph_path is for A -> B chains."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "from": {"type": "string", "description": "Caller symbol (start)."},
                "to": {"type": "string", "description": "Callee symbol (target)."},
                "max_paths": {"type": "integer", "default": 3, "minimum": 1, "maximum": 10},
                "max_depth": {"type": "integer", "default": 8, "minimum": 1, "maximum": 20},
            },
            "required": ["from", "to"],
        },
    },
    {
        "name": "cppgraph_impact",
        "description": (
            "What can break if this symbol changes: direct/transitive callers, "
            "virtual overrides, and header dependents that must recompile."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "depth": {"type": "integer", "default": 2, "minimum": 1, "maximum": 8},
                "limit": {"type": "integer", "default": 30, "minimum": 1, "maximum": 200},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "cppgraph_context",
        "description": (
            "Build a token-budgeted context pack for a task: matching symbols, "
            "their source snippets, callers/callees, and short call paths. Use "
            "when you need to understand an area before editing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Task or symbol description."},
                "max_files": {"type": "integer", "default": 6, "minimum": 1, "maximum": 20},
                "max_tokens": {"type": "integer", "default": 12000, "minimum": 1000, "maximum": 60000},
            },
            "required": ["query"],
        },
    },
    {
        "name": "cppgraph_implementations",
        "description": (
            "List types that derive from/implement a class, or methods that "
            "override a virtual method."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"symbol": {"type": "string"}},
            "required": ["symbol"],
        },
    },
    {
        "name": "cppgraph_affected",
        "description": (
            "Find test files and dependents affected by changed source/header "
            "files, using the include graph. Test paths are heuristic."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Changed files (relative or absolute). Omit to use files changed since the index.",
                },
                "tests_only": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "cppgraph_cycles",
        "description": "List circular #include chains between project files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 500}
            },
        },
    },
    {
        "name": "cppgraph_references",
        "description": (
            "Find All References: list indexed use sites of a symbol (function, method, "
            "class/type, field, global or local variable), with file:line and a source "
            "snippet. This is semantic reference lookup, not variable dataflow. Use it "
            "to find where a struct field is assigned, passed by address or read."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "Qualified name (e.g. A::member), local name, or id:<USR>."},
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 500},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "cppgraph_status",
        "description": "Index freshness: symbol/edge counts, libclang version, stale files.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "cppgraph_unresolved",
        "description": (
            "Audit calls by category (external, builtin, indirect, ambiguous, unknown), "
            "with file:line and TU. Use reason to inspect dependent calls and group_by=location "
            "to collapse repeated sites. Indirect calls are listed as unresolved call sites; "
            "candidate targets are not inferred."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 100, "minimum": 1, "maximum": 1000},
                "tu": {"type": "string", "description": "Filter by translation unit path."},
                "file": {"type": "string", "description": "Filter by call-site file."},
            },
        },
    },
]


TOOLS.append({
    "name": "cppgraph_diagnostics",
    "description": "Inspect compiler diagnostics across translation units. Grouped by message and location by default.",
    "inputSchema": {"type": "object", "properties": {
        "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 1000},
    }},
})


TOOLS.append({
    "name": "cppgraph_help",
    "description": (
        "Read CLI help and examples without executing commands. Use index for flags, "
        "modes for capabilities, performance for memory or timeouts, recovery for "
        "checkpoints, troubleshooting for parse errors. Set language=cn for Chinese."
    ),
    "inputSchema": {"type": "object", "properties": {
        "topic": {"type": "string", "default": "overview",
                  "enum": ["overview", *GUIDES, *(n for names in GROUPS.values() for n in names.split()),
                           "sources add", "sources list", "sources remove",
                           "mcp reload", "mcp uninstall"],
                  "description": "Guide or CLI command. Use show for cppgraph_node and tree for cppgraph_call_tree."},
        "language": {"type": "string", "enum": ["en", "cn"], "default": "en"},
    }, "additionalProperties": False},
})


def _add_report_options():
    for tool in TOOLS:
        command = tool["name"].removeprefix("cppgraph_")
        props = tool["inputSchema"]["properties"]
        topic = "show" if command == "node" else command
        if topic in NOTES:
            tool["description"] += " " + NOTES[topic]
        if "symbol" in props:
            props["symbol"]["description"] = "Qualified name, signature, id:<USR> from candidates, or type selector such as 'struct Item' or 'typedef Item'."
        for key, (kind, description) in OPTIONS.get(command, {}).items():
            if isinstance(kind, list):
                spec = {"type": "string", "enum": kind}
            else:
                spec = {"type": {str: "string", bool: "boolean", int: "integer"}[kind]}
            if key == "max_chars":
                spec.update(minimum=256, default=12000)
            elif key == "cursor":
                spec.update(minimum=0)
            props[key] = dict(spec, description=description)
        props.setdefault("max_chars", {"type": "integer", "minimum": 256, "default": 12000, "description": "Output character budget"})
        if tool["name"] != "cppgraph_help":
            props["projectPath"] = {
                "type": "string",
                "description": "Optional project root or file path. Selects another indexed project for this call; omit to use the session default.",
            }


def _embed_numeric_schema_bounds(node: dict[str, Any]) -> None:
    """Move numeric bounds into descriptions so PTC can render the schema.

    DeepSeek Harness's PTC jsonSchemaToTs accepts only its enforced JSON Schema
    subset. Any other keyword (including minimum/maximum) makes the whole tool
    argument type fall back to unknown. Runtime call paths still clamp numeric
    options, and the bounds remain visible in the parameter description.
    """
    minimum = node.pop("minimum", None)
    maximum = node.pop("maximum", None)
    if minimum is not None or maximum is not None:
        bounds = []
        if minimum is not None:
            bounds.append(f"minimum {minimum}")
        if maximum is not None:
            bounds.append(f"maximum {maximum}")
        note = "Bounds: " + ", ".join(bounds) + "."
        description = node.get("description")
        if description:
            description = description.rstrip()
            if not description.endswith((".", "!", "?", "。", "！", "？")):
                description += "."
            node["description"] = f"{description} {note}"
        else:
            node["description"] = note
    for child in (node.get("properties") or {}).values():
        if isinstance(child, dict):
            _embed_numeric_schema_bounds(child)
    items = node.get("items")
    if isinstance(items, dict):
        _embed_numeric_schema_bounds(items)
    for child in node.get("oneOf", []):
        if isinstance(child, dict):
            _embed_numeric_schema_bounds(child)


TOOLS.append({
    "name": "cppgraph_ast",
    "description": (
        "Inspect the Clang AST on demand: query an indexed symbol, or a source file "
        "(optionally at a line/column), and return a depth-limited cursor tree with "
        "kinds, names, types and source locations. Reparses one translation unit "
        "with libclang using the compile database; read-only. Use for questions "
        "about AST structure or expression/declaration details."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "symbol": {"type": "string", "description": "Symbol name from the index; optional if file is given."},
            "file": {"type": "string", "description": "Translation-unit path or indexed header."},
            "line": {"type": "integer", "minimum": 1, "description": "Line to locate (with file)."},
            "column": {"type": "integer", "minimum": 1, "description": "Optional column to disambiguate a line."},
            "depth": {"type": "integer", "default": 2, "minimum": 0, "maximum": 12},
            "limit": {"type": "integer", "default": 80, "minimum": 1, "maximum": 1000},
        },
    },
})


TOOLS.append({
    "name": "cppgraph_declarations",
    "description": (
        "Show declaration/prototype and definition sites for a symbol, including "
        "separate declarations recorded in headers (from indexed node variants). "
        "Use for Go to Declaration or Jump to Prototype."
    ),
    "inputSchema": {"type": "object", "properties": {
        "symbol": {"type": "string"},
    }, "required": ["symbol"]},
})

TOOLS.append({
    "name": "cppgraph_type_definition",
    "description": (
        "Go to Type Definition: resolve the declared type of a symbol (variable, "
        "field or parameter), unwrap pointer/reference/array types, and return "
        "the type's definition site. Reparses one translation unit with libclang."
    ),
    "inputSchema": {"type": "object", "properties": {
        "symbol": {"type": "string"},
    }, "required": ["symbol"]},
})

TOOLS.append({
    "name": "cppgraph_type_hierarchy",
    "description": (
        "Show the type hierarchy for a class or struct: base types upward and "
        "derived types downward through inherits edges, with depth and node "
        "limits. Use cppgraph_implementations for method overrides."
    ),
    "inputSchema": {"type": "object", "properties": {
        "symbol": {"type": "string"},
        "depth": {"type": "integer", "default": 4, "minimum": 1, "maximum": 12},
        "limit": {"type": "integer", "default": 100, "minimum": 1, "maximum": 1000},
    }, "required": ["symbol"]},
})

TOOLS.append({
    "name": "cppgraph_change_impact",
    "description": (
        "Map a CodeDiff JSON report (schema_version 1) to changed cppgraph symbols and "
        "reverse-call impact candidates. Generate the report first with "
        "codediff compare OLD NEW --format json --output change.json. Returns JSON with "
        "changed direct/enclosing symbols, impact.levels, include-level affected "
        "dependents/tests/TUs, warnings and a coverage note. Static evidence only, not a "
        "risk decision."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "diff": {"type": "string", "description": "Path to the CodeDiff schema v1 JSON report; absolute or relative to the selected project root."},
            "depth": {"type": "integer", "default": 2, "minimum": 0, "maximum": 8, "description": "Reverse call-graph hops per changed symbol."},
            "limit": {"type": "integer", "default": 30, "minimum": 1, "maximum": 200, "description": "Maximum impact candidates per depth level."},
            "max_symbols": {"type": "integer", "default": 100, "minimum": 1, "maximum": 1000, "description": "Maximum changed direct symbols to inspect."},
        },
        "required": ["diff"],
    },
})


_add_report_options()

for _tool in TOOLS:
    _embed_numeric_schema_bounds(_tool["inputSchema"])

for _tool in TOOLS:
    if _tool["name"] == "cppgraph_change_impact":
        _tool["outputSchema"] = {
            "type": "object",
            "description": "Structured change-impact report; content[].text contains the same JSON for text-only clients.",
            "properties": {
                "schema_version": {"type": "integer"},
                "summary": {"type": "object"},
                "symbols": {"type": "array"},
                "warnings": {"type": "array"},
                "truncated": {"type": "boolean"},
            },
            "additionalProperties": True,
        }


def _as_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except Exception:
        return default
    return max(lo, min(hi, n))


def _bound_change_impact_json(text: str, budget: int) -> str:
    if not budget or len(text) <= budget:
        return text
    data = json.loads(text)
    hint = "Response exceeded max_chars. Reduce depth/limit/max_symbols, or run cppgraph change-impact --format json --output impact.json for the full report."
    brief = {
        "schema_version": data.get("schema_version"),
        "tool": data.get("tool"), "project": data.get("project"), "db": data.get("db"),
        "diff": data.get("diff"), "summary": data.get("summary", {}),
        "coverage_note": data.get("coverage_note", ""), "truncated": True, "hint": hint,
        "symbols": [
            {k: symbol.get(k) for k in ("id", "qualified", "kind", "file", "line", "end_line",
                                       "role", "basis", "changed_line_ranges")}
            for symbol in data.get("symbols", [])
        ],
        "warnings": data.get("warnings", []),
    }
    candidates = [brief.copy()]
    if brief.get("warnings"):
        brief["warnings"] = brief["warnings"][:10]
        brief["omitted"] = "impact details and some warnings omitted because of max_chars"
        candidates.append(brief)
    candidates.append({
        "schema_version": data.get("schema_version"), "project": data.get("project"),
        "summary": data.get("summary", {}), "truncated": True, "hint": hint,
        "warnings": data.get("warnings", [])[:5],
    })
    candidates.append({"schema_version": data.get("schema_version"),
                       "truncated": True, "hint": hint,
                       "summary": data.get("summary", {})})
    candidates.append({"schema_version": data.get("schema_version"), "truncated": True,
                       "hint": "max_chars too small; raise it or use CLI --format json --output."})
    for candidate in candidates:
        candidate["incomplete_units"] = data.get("incomplete_units", 0)
        compact = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))
        if len(compact) <= budget:
            return compact
    # minimum is under the schema's 256 minimum; this is only a defensive fallback.
    return json.dumps({"schema_version": data.get("schema_version"), "truncated": True},
                      separators=(",", ":"))


def call_tool(q: Query, name: str, args: dict[str, Any]) -> str:
    command = name.removeprefix("cppgraph_")
    opts = options(command, args, mcp=True)
    text = _dispatch(q, name, args, opts)
    budget = args.get("max_chars", 12000)
    if name == "cppgraph_change_impact":
        return _bound_change_impact_json(text, int(budget))
    return bounded(text, budget)


def _dispatch(q, name, args, opts):
    if name == "cppgraph_help":
        from .cli import build_parser

        unknown = set(args) - {"topic", "language", "max_chars"}
        if unknown:
            raise ValueError("Unknown help options: " + ", ".join(sorted(unknown)))
        return help_page(build_parser(), args.get("topic", "overview"), args.get("language", "en"))
    if name in {
        "cppgraph_callers",
        "cppgraph_callees",
        "cppgraph_call_tree",
        "cppgraph_implementations",
        "cppgraph_impact",
    }:
        symbol = str(args.get("symbol", "")).strip()
        if not symbol:
            return (
                f"{name} needs a non-empty 'symbol' argument "
                "(function/method/class name)."
            )
    if name == "cppgraph_node":
        file = str(args.get("file", "")).strip()
        if file:
            try:
                start = int(args["start"]) if args.get("start") is not None else None
                end = int(args["end"]) if args.get("end") is not None else None
            except (TypeError, ValueError):
                return "cppgraph_node start/end must be integers."
            return q.file_view(file, start, end)
        symbol = str(args.get("symbol", "")).strip()
        if not symbol:
            return "cppgraph_node needs 'symbol' or 'file'."
        return q.node(symbol, **opts)
    if name == "cppgraph_search":
        query = str(args.get("query", "")).strip()
        if not query:
            return "cppgraph_search needs a non-empty 'query'."
        return q.search(query, _as_int(args.get("limit"), 15, 1, 100))
    if name == "cppgraph_callers":
        return q.callers(
            symbol,
            _as_int(args.get("depth"), 1, 1, 8),
            _as_int(args.get("limit"), 25, 1, 200), **opts,
        )
    if name == "cppgraph_callees":
        return q.callees(
            symbol,
            _as_int(args.get("depth"), 1, 1, 8),
            _as_int(args.get("limit"), 25, 1, 200), **opts,
        )
    if name == "cppgraph_call_tree":
        return q.call_tree(
            symbol,
            str(args.get("direction", "callees")),
            _as_int(args.get("depth"), 3, 1, 8),
            _as_int(args.get("max_nodes"), 120, 10, 1000),
            _as_int(args.get("max_children"), 25, 1, 500), **opts,
        )
    if name == "cppgraph_path":
        src = str(args.get("from", "")).strip()
        dst = str(args.get("to", "")).strip()
        if not src or not dst:
            return (
                "cppgraph_path needs both 'from' and 'to' (caller -> callee). "
                "For a single symbol's calls use cppgraph_callees or "
                "cppgraph_call_tree (direction=callees); for its callers use "
                "cppgraph_callers."
            )
        return q.path(
            src,
            dst,
            _as_int(args.get("max_paths"), 3, 1, 10),
            _as_int(args.get("max_depth"), 8, 1, 20),
        )
    if name == "cppgraph_impact":
        return q.impact(
            symbol,
            _as_int(args.get("depth"), 2, 1, 8),
            _as_int(args.get("limit"), 30, 1, 200),
        )
    if name == "cppgraph_implementations":
        return q.implementations(symbol)
    if name == "cppgraph_change_impact":
        from .change_impact import ChangeImpactError, analyze_change_report, load_diff_report

        diff = str(args.get("diff", "")).strip()
        if not diff:
            raise ValueError("cppgraph_change_impact needs a non-empty diff JSON report path.")
        report_path = diff if os.path.isabs(diff) else os.path.join(q.project or os.getcwd(), diff)
        try:
            report = load_diff_report(report_path)
            result = analyze_change_report(
                report, project=q.project or None, db_path=q.db_path,
                depth=_as_int(args.get("depth"), 2, 0, 8),
                limit=_as_int(args.get("limit"), 30, 1, 200),
                max_symbols=_as_int(args.get("max_symbols"), 100, 1, 1000),
            )
        except ChangeImpactError as exc:
            raise ValueError(str(exc))
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if name == "cppgraph_affected":
        files = args.get("files") or []
        if isinstance(files, str):
            files = [files]
        return q.affected([str(f) for f in files] or None, bool(args.get("tests_only")))
    if name == "cppgraph_cycles":
        return q.cycles(_as_int(args.get("limit"), 50, 1, 500))
    if name == "cppgraph_context":
        return q.context(
            str(args.get("query", "")),
            _as_int(args.get("max_files"), 6, 1, 20),
            _as_int(args.get("max_tokens"), 12000, 1000, 60000),
            max_chars=args.get("max_chars", 12000),
        )
    if name == "cppgraph_references":
        symbol = str(args.get("symbol", "")).strip()
        if not symbol:
            return "cppgraph_references needs a non-empty 'symbol' argument."
        return q.references(
            symbol,
            limit=_as_int(args.get("limit"), 50, 1, 500), **opts,
        )
    if name == "cppgraph_ast":
        symbol = str(args.get("symbol", "")).strip() or None
        file = str(args.get("file", "")).strip() or None
        line = _as_int(args["line"], 1, 1, 10_000_000) if args.get("line") is not None else None
        column = _as_int(args["column"], 1, 1, 10_000_000) if args.get("column") is not None else None
        return q.ast(
            symbol, file=file, line=line, column=column,
            depth=_as_int(args.get("depth"), 2, 0, 12),
            limit=_as_int(args.get("limit"), 80, 1, 1000), **opts,
        )
    if name == "cppgraph_declarations":
        symbol = str(args.get("symbol", "")).strip()
        if not symbol:
            return "cppgraph_declarations needs a non-empty 'symbol' argument."
        return q.declarations(symbol, **opts)
    if name == "cppgraph_type_definition":
        symbol = str(args.get("symbol", "")).strip()
        if not symbol:
            return "cppgraph_type_definition needs a non-empty 'symbol' argument."
        return q.type_definition(symbol, **opts)
    if name == "cppgraph_type_hierarchy":
        symbol = str(args.get("symbol", "")).strip()
        if not symbol:
            return "cppgraph_type_hierarchy needs a non-empty 'symbol' argument."
        return q.type_hierarchy(
            symbol, depth=_as_int(args.get("depth"), 4, 1, 12),
            limit=_as_int(args.get("limit"), 100, 1, 1000), **opts,
        )
    if name == "cppgraph_status":
        if "detail" not in args:
            opts = dict(opts, detail="summary")
        return q.status(**opts)
    if name == "cppgraph_diagnostics":
        return q.diagnostics(limit=_as_int(args.get("limit"), 50, 1, 1000), **opts)
    if name == "cppgraph_unresolved":
        tu = str(args.get("tu", "")).strip() or None
        file = str(args.get("file", "")).strip() or None
        return q.unresolved(_as_int(args.get("limit"), 100, 1, 1000), tu, file, **opts)
    raise ValueError(f"unknown tool: {name}")


def _write(msg: dict[str, Any]) -> None:
    sys.stdout.buffer.write(json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _handle(q: Query, msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    if method is None:
        return None
    if "id" not in msg:  # notification
        return None
    try:
        if method == "initialize":
            params = msg.get("params") or {}
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            if isinstance(q, ProjectHub):
                q.on_initialize(params if isinstance(params, dict) else {})
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": requested or "2024-11-05",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "cppgraph", "version": __version__},
                    "instructions": (
                        "Read-only C/C++ navigation. Check cppgraph_status for index mode, "
                        "coverage and stale files. Mode basic provides graph queries, standard adds "
                        "unresolved-call evidence and C++ details. Use cppgraph_references for Find All References. "
                        "Missing analysis or partial parses can leave gaps. Use cppgraph_help "
                        "for CLI commands, modes, performance (--jobs, --memory-limit, --timeout, --log), recovery and troubleshooting "
                        "(language=cn for Chinese). Indexing requires the CLI. Prefer cppgraph_* tools "
                        "over reading files when tracing call chains. Tool choice: "
                        "cppgraph_path (requires from + to) for 'how does A reach B'; "
                        "cppgraph_callers for 'who calls X'; cppgraph_callees for "
                        "'what does X call'; cppgraph_call_tree for a one-symbol "
                        "up/down tree (direction=callees|callers); cppgraph_context "
                        "to load an area. An empty callees/tree for a leaf function "
                        "is a valid answer, not an error. Callback/task edges are "
                        "tagged [registered]. Truncated trees say so; use "
                        "cppgraph_callees for a flat list. Use cppgraph_unresolved "
                        "to audit unresolved call sites. Use cppgraph_references to find every "
                        "indexed use site of a symbol (fields and locals included). "
                        "Use cppgraph_ast to inspect the Clang AST for a symbol or a file/line "
                        "(depth-limited; the TU is reparsed on demand). Use cppgraph_declarations "
                        "for declaration/prototype sites, cppgraph_type_definition for a "
                        "symbol's type definition, and cppgraph_type_hierarchy for "
                        "base/derived types. Use cppgraph_diagnostics to inspect related TUs. "
                        "Use cppgraph_change_impact with a CodeDiff JSON report (value of the diff argument) to map changed lines to symbols and get impact candidates. "
                        "Each project tool accepts an optional projectPath; omit it to use the MCP workspace root/default project. "
                        "If no default project is found, pass projectPath as the project directory or file path."
                    ),
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        if method == "logging/setLevel":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
        if method == "tools/call":
            params = msg.get("params") or {}
            name = params.get("name") if isinstance(params, dict) else None
            arguments = params.get("arguments") if isinstance(params, dict) else None
            if not isinstance(arguments, dict):
                arguments = {}
            try:
                if name == "cppgraph_help":
                    text = call_tool(None, str(name), arguments)
                    incomplete = 0
                else:
                    call_q = q
                    if isinstance(q, ProjectHub):
                        try:
                            call_q = q.resolve(arguments.get("projectPath"))
                        except ValueError as exc:
                            from .store import IndexVersionError
                            if name == "cppgraph_change_impact" or isinstance(exc, IndexVersionError):
                                raise
                            text = str(exc)
                            return {
                                "jsonrpc": "2.0",
                                "id": msg_id,
                                "result": {
                                    "content": [{"type": "text", "text": text}],
                                    "isError": False,
                                },
                            }
                    text = call_tool(call_q, str(name), arguments)
                    incomplete = int(call_q.store.meta_get("incomplete_units") or 0)
                if (incomplete and name != "cppgraph_change_impact"
                        and name.removeprefix("cppgraph_") not in OPTIONS
                        and "Scope: indexed" not in text):
                    text += (
                        f"\nWarning: index has {incomplete} partial or failed translation unit(s). "
                        "Results may be incomplete or stale. See cppgraph_status."
                    )
                    text = bounded(text, arguments.get("max_chars", 12000))
                result_payload = {
                    "content": [{"type": "text", "text": text}],
                    "isError": False,
                }
                if name == "cppgraph_change_impact":
                    try:
                        structured = json.loads(text)
                    except (TypeError, ValueError):
                        structured = None
                    if isinstance(structured, dict):
                        result_payload["structuredContent"] = structured
                return {"jsonrpc": "2.0", "id": msg_id, "result": result_payload}
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": f"cppgraph error: {type(exc).__name__}: {exc}"}
                        ],
                        "isError": True,
                    },
                }
        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": []}}
        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"prompts": []}}
        if method in {"notifications/initialized", "initialized"}:
            return None
        return _error(msg_id, -32601, f"Method not found: {method}")
    except Exception as exc:
        return _error(msg_id, -32603, f"{type(exc).__name__}: {exc}")


def _discover_db(project: str | None = None) -> tuple[str, str]:
    from .project import find_project_root, load_config

    root = os.path.abspath(project) if project else find_project_root()
    if project and not os.path.isdir(root):
        raise ValueError(f"cppgraph: project path not found: {root}")
    cfg = load_config(root)
    db = cfg.get("db_path") or os.path.join(root, ".cppgraph", "graph.db")
    db = os.path.abspath(db)
    if not os.path.isfile(db):
        raise ValueError(
            f"No cppgraph index found for {root}. "
            "Run cppgraph init and cppgraph index in the project."
        )
    return db, root


def _uri_to_path(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = urlparse(text)
        if parsed.scheme == "file":
            path = unquote(parsed.path or "")
            if os.name == "nt" and len(path) > 2 and path[0] == "/" and path[2] == ":":
                path = path[1:]
            return os.path.normpath(path)
        if parsed.scheme:
            return None
        return os.path.abspath(text)
    except Exception:
        return None


def _root_hint_from_initialize(params: dict[str, Any]) -> str | None:
    path = _uri_to_path(params.get("rootUri"))
    if path:
        return path
    folders = params.get("workspaceFolders")
    if isinstance(folders, list):
        for item in folders:
            uri = item.get("uri") if isinstance(item, dict) else item
            path = _uri_to_path(uri)
            if path:
                return path
    return None


class ProjectHub:
    """Per-connection project resolver for default roots and optional projectPath calls."""

    def __init__(self, db_path: str | None = None, project: str | None = None):
        self._queries: dict[str, Query] = {}
        self._default: Query | None = None
        self._root_hint = os.path.abspath(project) if project else None
        self._roots_wanted = False
        self._awaiting_roots = False
        if db_path:
            q = Query(db_path, project=project)
            self._queries[os.path.normcase(q.db_path)] = q
            self._default = q
            if not self._root_hint:
                self._root_hint = q.project or None
        elif project:
            self._try_default(project)

    def _try_default(self, path: str) -> bool:
        try:
            q = self._open_project(path)
        except Exception:
            return False
        self._default = q
        return True

    def _open_project(self, path: str) -> Query:
        target = os.path.abspath(os.path.expanduser(os.fspath(path)))
        if os.path.isfile(target):
            target = os.path.dirname(target)
        if not os.path.isdir(target):
            raise ValueError(f"cppgraph: project path not found: {target}")
        db, root = _discover_db(target)
        key = os.path.normcase(os.path.abspath(db))
        q = self._queries.get(key)
        if q is None:
            q = Query(db, project=root)
            self._queries[key] = q
        return q

    def on_initialize(self, params: dict[str, Any]) -> None:
        if self._default is not None:
            return
        hint = _root_hint_from_initialize(params)
        if hint:
            self._root_hint = os.path.abspath(hint)
            if self._try_default(hint):
                return
        caps = params.get("capabilities") if isinstance(params, dict) else {}
        if hint is None and isinstance(caps, dict) and "roots" in caps:
            self._roots_wanted = True
            return
        self._try_default(os.getcwd())

    def take_roots_request(self) -> str | None:
        if self._roots_wanted:
            self._roots_wanted = False
            self._awaiting_roots = True
            return "cppgraph-roots-1"
        return None

    def accept_roots(self, result: Any) -> None:
        roots = result.get("roots") if isinstance(result, dict) else None
        if isinstance(roots, list):
            for item in roots:
                uri = item.get("uri") if isinstance(item, dict) else item
                path = _uri_to_path(uri)
                if path and self._try_default(path):
                    break
        if self._default is None:
            self._try_default(os.getcwd())
        self._awaiting_roots = False

    def resolve(self, project_path: Any = None) -> Query:
        if project_path is not None and str(project_path).strip():
            path = str(project_path).strip()
            if not os.path.isabs(path):
                base = (self._default.project if self._default and self._default.project
                        else self._root_hint or os.getcwd())
                path = os.path.join(base, path)
            return self._open_project(path)
        if self._default is not None:
            return self._default
        if self._awaiting_roots:
            raise ValueError(
                "No default cppgraph project yet while waiting for MCP workspace roots. "
                "Pass projectPath to the cppgraph tool call."
            )
        if self._try_default(os.getcwd()):
            return self._default
        raise ValueError(
            "No default cppgraph project found. Pass projectPath to the cppgraph tool call, "
            "for example projectPath: D:/your/project, then run cppgraph init and cppgraph index if needed."
        )

    def close(self) -> None:
        for q in list(self._queries.values()):
            try:
                q.close()
            except Exception:
                pass
        self._queries.clear()
        self._default = None


def run_server(db_path: str | None = None, project: str | None = None) -> None:
    hub = ProjectHub(db_path=db_path, project=project)
    roots_id: str | None = None
    try:
        while True:
            line = sys.stdin.buffer.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                _write(_error(None, -32700, "Parse error"))
                continue
            if not isinstance(msg, dict):
                _write(_error(None, -32600, "Invalid Request"))
                continue
            if roots_id is not None and msg.get("id") == roots_id and "method" not in msg:
                hub.accept_roots(msg.get("result"))
                roots_id = None
                continue
            response = _handle(hub, msg)
            if response is not None:
                _write(response)
            if msg.get("method") == "initialize":
                roots_id = hub.take_roots_request()
                if roots_id:
                    _write({"jsonrpc": "2.0", "id": roots_id, "method": "roots/list"})
    finally:
        hub.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="cppgraph MCP stdio server")
    parser.add_argument("--db", default=None, help="Optional pinned database; omit to resolve the current project dynamically")
    parser.add_argument("--project", default=None, help="Optional project root; projectPath per tool call can override it")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args(argv)
    if args.version:
        print(f"cppgraph {__version__}")
        return 0
    try:
        run_server(args.db, args.project)
    except KeyboardInterrupt:
        return 0
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
