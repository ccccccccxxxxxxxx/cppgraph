"""On-demand Clang AST views for the ast command and cppgraph_ast MCP tool.

The index stores derived facts, not the AST. This module reparses one TU with
libclang using the same compilation-database flags and prints a bounded cursor
tree. It is read-only and never changes the index.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def _norm(path: str | None) -> str:
    return os.path.normcase(os.path.abspath(path)) if path else ""


def _load_entries(query):
    from .extra_sources import global_macro_config, source_set_config
    from .indexer import _load_entries
    from .project import load_config

    project = query.project or query.store.meta_get("project") or ""
    cfg = load_config(project) if project else {}
    compile_db = cfg.get("compile_db") or cfg.get("compile_dbs")
    output_glob = None
    gcc_driver = None
    if query.store.meta_get("build_target"):
        import json
        try:
            inputs = json.loads(query.store.meta_get("target_inputs") or "{}")
        except Exception:
            inputs = {}
        compile_db = inputs.get("compile_db") or compile_db
        output_glob = inputs.get("output_glob")
        gcc_driver = inputs.get("gcc_driver")
    entries, _roots, _warnings = _load_entries(
        project,
        compile_db,
        cfg.get("excludes") or [],
        source_set_config(cfg, project),
        global_macro_config(cfg),
        output_glob=output_glob,
        gcc_driver=gcc_driver,
    )
    return entries


def _entry_for(query, entries, wanted: str):
    """Return (entry, translation-unit path) that contains wanted."""
    by_file = {_norm(e.file): e for e in entries}
    key = _norm(wanted)
    if key in by_file:
        return by_file[key], by_file[key].file
    for tu in query.store.tus_including(wanted):
        e = by_file.get(_norm(tu))
        if e is not None:
            return e, e.file
    return None, None


def _unsaved_for(path: str, source_encoding: str):
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return [(path, raw.decode("utf-16").encode("utf-8"))]
        except UnicodeError:
            return None
    if source_encoding and b"\x00" not in raw[:65536]:
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            try:
                return [(path, raw.decode(source_encoding).encode("utf-8"))]
            except (LookupError, UnicodeError):
                return None
    return None


def _parse(query, entry, tu_path: str, wanted: str):
    from .config import setup_libclang

    setup_libclang()
    import clang.cindex as ci

    args = list(entry.args) + ["-ferror-limit=0"]
    enc = (query.store.meta_get("source_encoding") or "").strip().lower()
    unsaved = None
    if enc and enc not in ("auto", "utf-8", "utf8", "utf_8", "utf-8-sig"):
        unsaved = _unsaved_for(wanted, enc)
    index = ci.Index.create()
    tu = index.parse(
        tu_path, args=args, unsaved_files=unsaved,
        options=ci.TranslationUnit.PARSE_INCOMPLETE,
    )
    return tu


def _cursor_file(cur: Any) -> str:
    try:
        f = cur.location.file
        return os.path.normpath(f.name) if f else ""
    except Exception:
        return ""


def _span(cur: Any) -> int:
    try:
        return max(1, int(cur.extent.end.offset) - int(cur.extent.start.offset))
    except Exception:
        return 1


def _find_nodes(tu: Any, wanted: str, line: int | None, column: int | None):
    """Find the best cursor(s) at a source location, or top-level nodes for a file."""
    norm = _norm(wanted)
    found: list[Any] = []
    top: list[Any] = []

    def walk(cur: Any, depth: int) -> None:
        f = _cursor_file(cur)
        if f and _norm(f) == norm:
            loc = cur.location
            if line is None and depth == 1:
                top.append(cur)
            if line is not None and int(loc.line or 0) == int(line):
                if column is None or int(loc.column or 0) == int(column):
                    found.append(cur)
        try:
            children = list(cur.get_children())
        except Exception:
            children = []
        for child in children:
            walk(child, depth + 1)

    walk(tu.cursor, 0)
    if line is None:
        return top
    if found:
        found.sort(key=_span, reverse=True)
        return found
    # A cursor location may be at a slightly different column; retry by line.
    if column is not None:
        return _find_nodes(tu, wanted, line, None)
    return []


def _node_line(query, cur: Any) -> str:
    kind = getattr(cur.kind, "name", str(cur.kind))
    name = cur.spelling or ""
    try:
        typ = cur.type.spelling or ""
    except Exception:
        typ = ""
    if name and typ and name not in typ and len(typ) <= 120:
        text = f"{kind} {name}: {typ}"
    elif name:
        text = f"{kind} {name}"
    else:
        text = kind
    loc = cur.location
    where = ""
    try:
        if loc.file and loc.line:
            where = f"  {query._rel(os.path.abspath(loc.file.name))}:{loc.line}:{loc.column}"
    except Exception:
        pass
    return text[:300] + where


def _symbol_cursor(query, symbol: str):
    """Resolve an indexed symbol and return its largest AST cursor."""
    nodes, err = query._resolve(symbol)
    if err:
        return None, None, err
    node = next((n for n in nodes if n.get("is_def")), nodes[0])
    file = node.get("file") or ""
    line = int(node.get("line") or 0)
    column = int(node.get("col") or 0)
    if not file or not line:
        return None, node, f"Symbol {symbol!r} has no source location."
    if not os.path.isabs(file) and query.project:
        file = os.path.join(query.project, file)
    try:
        entries = _load_entries(query)
    except Exception as exc:
        return None, node, f"cannot load the compile database for AST query: {exc}"
    entry, tu_path = _entry_for(query, entries, file)
    if entry is None:
        return None, node, (
            f"{file} is not a translation unit in the compile database and no indexed TU includes it."
        )
    try:
        tu = _parse(query, entry, tu_path, file)
    except Exception as exc:
        return None, node, f"AST parse failed: {type(exc).__name__}: {exc}"
    candidates = _find_nodes(tu, file, line, column)
    if not candidates:
        return None, node, f"No AST node at {file}:{line}:{column} in the indexed TU."
    return candidates[0], node, None


def _reference_target_cursor(query, target: dict):
    """Resolve a reference target (including locals) to its declaration cursor."""
    from .extract import _nid

    tid = str(target.get("id") or "")
    rows = query.store.symbol_refs_for([tid], limit=1) if tid else []
    if not rows:
        return None, f"No indexed reference site for reference target {tid!r}."
    row = rows[0]
    try:
        entries = _load_entries(query)
    except Exception as exc:
        return None, f"cannot load the compile database for local declaration query: {exc}"
    entry = next((e for e in entries if _norm(e.file) == _norm(row.get("tu"))), None)
    if entry is None:
        return None, f"translation unit {row.get('tu')!r} is not in the compile database."
    try:
        tu = _parse(query, entry, entry.file, str(row.get("file") or ""))
    except Exception as exc:
        return None, f"AST parse failed: {type(exc).__name__}: {exc}"
    file = str(row.get("file") or "")
    line = int(row.get("line") or 0)
    column = int(row.get("col") or 0)
    candidates = _find_nodes(tu, file, line, column)
    if not candidates:
        candidates = _find_nodes(tu, file, line, None)
    found = None
    for cur in candidates:
        try:
            ref = cur.referenced
            if ref is None:
                continue
            if (ref.get_usr() or "") == tid or _nid(ref) == tid:
                found = ref
                break
        except Exception:
            continue
    if found is None:
        return None, f"No AST declaration found for reference target {tid!r} at {file}:{line}:{column}."
    return found, None


def type_definition_query(query, symbol: str, *, max_chars: int = 0) -> str:
    """Go to Type Definition for a symbol's declared (possibly pointer/array) type."""
    from .reports import bounded

    cur, node, err = _symbol_cursor(query, symbol)
    target = None
    if err:
        if err.startswith("No "):
            rts = query.store.find_ref_targets(symbol, 20)
            if len(rts) > 1:
                lines = [f"{symbol!r} matches {len(rts)} reference targets:"]
                for t in rts:
                    qn = t.get("qualified") or t.get("name") or t.get("id")
                    lines.append(
                        f"- {qn} [{t.get('kind') or 'variable'}]  "
                        f"{t.get('refs', 0)} reference(s)  id:{t['id']}"
                    )
                lines.append("Use a qualified name or id:<...> to select one.")
                return bounded("\n".join(lines), max_chars)
            if rts:
                target = rts[0]
                cur, err = _reference_target_cursor(query, target)
        if err:
            return bounded(err, max_chars)
    try:
        typ = cur.type
        spelling = typ.spelling or ""
    except Exception as exc:
        return bounded(f"cannot inspect type: {type(exc).__name__}: {exc}", max_chars)
    label = query._label(node) if node else (
        f"{target.get('qualified') or target.get('name') or symbol} "
        f"[{target.get('kind') or 'variable'}]"
    )
    lines = [f"Type definition for {label}", f"  declared type: {spelling}"]
    try:
        kind = typ.kind.name
        # Go to the pointee/element type for pointer, reference and array types.
        while kind in {"POINTER", "LVALUE_REFERENCE", "RVALUE_REFERENCE",
                      "LVALUEREFERENCE", "RVALUEREFERENCE"}:
            typ = typ.get_pointee()
            kind = typ.kind.name
        while "ARRAY" in kind or kind == "VECTOR":
            typ = typ.element_type
            kind = typ.kind.name
        canonical = typ.get_canonical()
        decl = canonical.get_declaration()
    except Exception as exc:
        return bounded("\n".join(lines + [f"  no usable type declaration: {exc}"]), max_chars)
    lines.append(f"  type: {typ.spelling or spelling}")
    if decl is None:
        lines.append("  (builtin or opaque type; no source type definition)")
        return bounded("\n".join(lines), max_chars)
    dk = getattr(getattr(decl, "kind", None), "name", "")
    if dk in {"TRANSLATION_UNIT", "NO_DECL_FOUND"}:
        lines.append("  (builtin or opaque type; no source type definition)")
        return bounded("\n".join(lines), max_chars)
    try:
        loc = decl.location
        df = loc.file.name if loc.file else ""
    except Exception:
        df = ""
    if not df:
        lines.append("  (no source location for the type declaration)")
        return bounded("\n".join(lines), max_chars)
    lines.append(
        f"  type definition: {decl.spelling} [{dk.lower()}]  "
        f"{query._rel(os.path.abspath(df))}:{loc.line}:{loc.column}"
    )
    if decl.is_definition() is False:
        lines.append("  (this is a declaration; no complete type definition was found)")
    return bounded("\n".join(lines), max_chars)


def local_declaration_query(query, target: dict, *, max_chars: int = 0) -> str:
    """List the declaration site of a local-variable reference target."""
    from .reports import bounded

    found, err = _reference_target_cursor(query, target)
    if err:
        return bounded(err, max_chars)
    loc = found.location
    lf = loc.file.name if loc.file else ""
    tid = str(target.get("id") or "")
    label = target.get("qualified") or target.get("name") or tid
    kind = target.get("kind") or "variable"
    lines = [f"Declarations of {label} [{kind}]: 1 declaration(s)"]
    lines.append(
        f"  declaration: {query._rel(os.path.abspath(lf)) if lf else '?'}:"
        f"{loc.line}:{loc.column}  {getattr(found.kind, 'name', str(found.kind)).lower()}"
    )
    lines.append(f"  id:{tid}")
    return bounded("\n".join(lines), max_chars)


def ast_query(
    query, symbol: str | None = None, *, file: str | None = None,
    line: int | None = None, column: int | None = None,
    depth: int = 2, limit: int = 80, max_chars: int = 0,
) -> str:
    from .reports import bounded

    if symbol:
        nodes, err = query._resolve(symbol)
        if err:
            return bounded(err, max_chars)
        node = next((n for n in nodes if n.get("is_def")), nodes[0])
        file = node.get("file") or file
        line = int(node.get("line") or 0) or line
        column = int(node.get("col") or 0) or column
        heading = f"AST for {query._label(node)}"
    elif file:
        heading = f"AST for {file}"
    else:
        return bounded("ast needs a symbol, or --file plus optional --line/--column.", max_chars)

    project = query.project or ""
    if file and not os.path.isabs(file):
        base = project or os.getcwd()
        if os.path.exists(os.path.join(base, file)):
            file = os.path.join(base, file)
    if not file or not os.path.isfile(file):
        return bounded(f"source file not found: {file!r}", max_chars)

    try:
        entries = _load_entries(query)
    except Exception as exc:
        return bounded(f"cannot load the compile database for AST query: {exc}", max_chars)
    entry, tu_path = _entry_for(query, entries, file)
    if entry is None:
        return bounded(
            f"{file} is not a translation unit in the compile database and no indexed TU includes it. "
            "AST query repares a TU from compile commands; add it to the index first.",
            max_chars,
        )
    try:
        tu = _parse(query, entry, tu_path, file)
    except Exception as exc:
        return bounded(f"AST parse failed: {type(exc).__name__}: {exc}", max_chars)

    candidates = _find_nodes(tu, file, line, column)
    if not candidates:
        return bounded(f"No AST node at {file}:{line}:{column} in the indexed TU.", max_chars)

    depth = max(0, min(int(depth), 12))
    limit = max(1, min(int(limit), 1000))
    lines = [heading + f"  ({query._rel(tu_path)}), depth={depth}, limit={limit}"]
    state = {"shown": 0, "limit_hit": False, "depth_cut": False}

    def render(cur: Any, level: int) -> None:
        if state["shown"] >= limit:
            state["limit_hit"] = True
            return
        state["shown"] += 1
        lines.append("  " * level + _node_line(query, cur))
        if level >= depth:
            try:
                if next(cur.get_children(), None) is not None:
                    state["depth_cut"] = True
            except Exception:
                pass
            return
        try:
            children = list(cur.get_children())
        except Exception:
            children = []
        for child in children:
            render(child, level + 1)

    # Several cursors can share one coordinate (for example a call and its
    # callee reference); show the largest one only to avoid duplicate trees.
    # Without a line number, candidates are the file's top-level declarations.
    roots = candidates if line is None else candidates[:1]
    for root in roots:
        render(root, 0)
    if state["limit_hit"]:
        lines.append(f"... node limit {limit} reached (raise --limit for more)")
    if state["depth_cut"]:
        lines.append(f"... children below depth {depth} omitted (raise --depth for more)")
    diag_errors = sum(
        1 for d in tu.diagnostics
        if int(getattr(d, "severity", 0) or 0) >= 3
    )
    if diag_errors:
        lines.append(f"note: parse produced {diag_errors} error diagnostic(s); "
                     "run cppgraph diagnostics for details.")
    return bounded("\n".join(lines), max_chars)
