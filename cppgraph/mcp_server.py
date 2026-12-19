from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from typing import Any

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
            "Who calls this symbol (upstream). Follows virtual overrides. Use "
            "before changing a function to see every call site. To ask what a "
            "symbol calls, use cppgraph_callees or cppgraph_call_tree."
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
            "What this symbol calls (downstream), with call-site locations. "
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
            "to collapse repeated sites. Indirect calls include candidate targets and "
            "evidence when available. Candidates are estimates."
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
                           "sources add", "sources list", "sources remove"],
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

_add_report_options()


def _as_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except Exception:
        return default
    return max(lo, min(hi, n))


def call_tool(q: Query, name: str, args: dict[str, Any]) -> str:
    command = name.removeprefix("cppgraph_")
    opts = options(command, args, mcp=True)
    text = _dispatch(q, name, args, opts)
    return bounded(text, args.get("max_chars", 12000))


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
                        "indirect candidates and C++ evidence. Use cppgraph_references for Find All References. "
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
                        "base/derived types. Use cppgraph_diagnostics to inspect related TUs."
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
                text = call_tool(q, str(name), arguments)
                incomplete = 0 if name == "cppgraph_help" else int(q.store.meta_get("incomplete_units") or 0)
                if incomplete and name.removeprefix("cppgraph_") not in OPTIONS and "Scope: indexed" not in text:
                    text += (
                        f"\nWarning: index has {incomplete} partial or failed translation unit(s). "
                        "Results may be incomplete or stale. See cppgraph_status."
                    )
                    text = bounded(text, arguments.get("max_chars", 12000))
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": text}],
                        "isError": False,
                    },
                }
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
    cfg = load_config(root)
    db = cfg.get("db_path") or os.path.join(root, ".cppgraph", "graph.db")
    db = os.path.abspath(db)
    if not os.path.isfile(db):
        raise SystemExit(
            f"No cppgraph index found for {root}. "
            "Run `cppgraph init` and `cppgraph index` in the project."
        )
    return db, root


def run_server(db_path: str | None = None, project: str | None = None) -> None:
    root = os.path.abspath(project) if project else None
    if not db_path:
        db_path, root = _discover_db(project)
    q = Query(db_path, project=root)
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
            response = _handle(q, msg)
            if response is not None:
                _write(response)
    finally:
        q.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="cppgraph MCP stdio server")
    parser.add_argument("--db", default=None, help="Path to .cppgraph/graph.db; omit to auto-discover from the current project")
    parser.add_argument("--project", default=None, help="Project root (defaults to index metadata)")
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
