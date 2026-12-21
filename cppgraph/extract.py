from __future__ import annotations

import os
import json
import re
import time
from ctypes import addressof
from functools import lru_cache
from typing import Any, Iterable

from .compdb import is_excluded, is_excluded_for_extra
from .config import is_under

try:  # Keep the package importable when libclang is not installed yet.
    import clang.cindex as ci  # type: ignore
except Exception:  # pragma: no cover - depends on the machine
    ci = None


def _try_kind(name: str) -> Any:
    if ci is None:
        return None
    return getattr(ci.CursorKind, name, None)


if ci is not None:
    KIND_MAP: dict[Any, str] = {}
    for _name, _label in (
        ("NAMESPACE", "namespace"),
        ("CLASS_DECL", "class"),
        ("STRUCT_DECL", "struct"),
        ("UNION_DECL", "union"),
        ("ENUM_DECL", "enum"),
        ("CLASS_TEMPLATE", "class_template"),
        ("CLASS_TEMPLATE_PARTIAL_SPECIALIZATION", "class_template"),
        ("FUNCTION_TEMPLATE", "function_template"),
        ("FUNCTION_DECL", "function"),
        ("CXX_METHOD", "method"),
        ("CONSTRUCTOR", "constructor"),
        ("DESTRUCTOR", "destructor"),
        ("CONVERSION_FUNCTION", "method"),
        ("FIELD_DECL", "field"),
        ("VAR_DECL", "variable"),
        ("TYPEDEF_DECL", "typedef"),
        ("TYPE_ALIAS_DECL", "alias"),
        ("MACRO_DEFINITION", "macro"),
        ("LAMBDA_EXPR", "lambda"),
    ):
        _k = _try_kind(_name)
        if _k is not None:
            KIND_MAP[_k] = _label

    CALLABLE_KINDS = {
        _k
        for _k in (
            _try_kind("FUNCTION_DECL"),
            _try_kind("FUNCTION_TEMPLATE"),
            _try_kind("CXX_METHOD"),
            _try_kind("CONSTRUCTOR"),
            _try_kind("DESTRUCTOR"),
            _try_kind("CONVERSION_FUNCTION"),
            _try_kind("LAMBDA_EXPR"),
        )
        if _k is not None
    }
    CALL_KINDS = {
        _k
        for _k in (
            _try_kind("CALL_EXPR"),
            _try_kind("CXX_OPERATOR_CALL_EXPR"),
            _try_kind("CXX_CONSTRUCT_EXPR"),
            _try_kind("CXX_NEW_EXPR"),
            _try_kind("CXX_DELETE_EXPR"),
        )
        if _k is not None
    }
    OVERRIDE_KINDS = {
        _k
        for _k in (
            _try_kind("CXX_METHOD"),
            _try_kind("DESTRUCTOR"),
            _try_kind("CONVERSION_FUNCTION"),
        )
        if _k is not None
    }
    CLASS_KINDS = {
        _k
        for _k in (
            _try_kind("CLASS_DECL"),
            _try_kind("STRUCT_DECL"),
            _try_kind("UNION_DECL"),
            _try_kind("CLASS_TEMPLATE"),
            _try_kind("CLASS_TEMPLATE_PARTIAL_SPECIALIZATION"),
        )
        if _k is not None
    }
else:  # pragma: no cover
    KIND_MAP = {}
    CALLABLE_KINDS = set()
    CALL_KINDS = set()
    OVERRIDE_KINDS = set()
    CLASS_KINDS = set()


_INDEX: Any = None
_PROJECT = ""
_EXCLUDES: list[str] = []
_EXTRA_ROOTS: list[str] = []
_MAX_BYTES = 2 * 1024 * 1024
_NO_TRANSCODE = {
    "", "auto", "utf-8", "utf8", "utf_8", "ascii", "us-ascii",
    "utf-8-sig", "utf8-sig", "utf_8_sig",
}


def init_worker(
    libclang_path: str | None,
    project: str,
    excludes: list[str] | None,
    max_file_mb: float,
    extra_roots: list[str] | None = None,
) -> None:
    """Initializer for ProcessPoolExecutor workers (also used by doctor)."""
    global _INDEX, _PROJECT, _EXCLUDES, _EXTRA_ROOTS, _MAX_BYTES
    if ci is None:
        raise RuntimeError("libclang Python bindings are not installed")
    if not getattr(ci.Config, "loaded", False):
        ci.Config.set_compatibility_check(False)
        if libclang_path:
            lp = libclang_path
            if os.path.isdir(lp):
                for name in ("libclang.dll", "libclang.so", "libclang.dylib"):
                    cand = os.path.join(lp, name)
                    if os.path.isfile(cand):
                        lp = cand
                        break
            ci.Config.set_library_file(lp)
    _INDEX = ci.Index.create()
    _PROJECT = os.path.abspath(project)
    _EXCLUDES = list(excludes or [])
    _EXTRA_ROOTS = [
        os.path.abspath(os.path.normpath(p)) for p in (extra_roots or []) if p
    ]
    _MAX_BYTES = int(max_file_mb * 1024 * 1024)
    _included.cache_clear()


def _get_index() -> Any:
    global _INDEX
    if ci is None:
        raise RuntimeError("libclang Python bindings are not installed")
    if _INDEX is None:
        _INDEX = ci.Index.create()
    return _INDEX


@lru_cache(maxsize=8192)
def source_path(path: str) -> str:
    """Normalize Clang's mixed include separators before building IDs and rows."""
    return os.path.normpath(path) if path else ""


@lru_cache(maxsize=8192)
def _included(path: str | None) -> bool:
    if not path:
        return False
    under_project = is_under(path, _PROJECT)
    under_extra = any(is_under(path, root) for root in _EXTRA_ROOTS)
    if not under_project and not under_extra:
        return False
    if under_extra:
        return not is_excluded_for_extra(path, _PROJECT, _EXCLUDES)
    return not is_excluded(path, _PROJECT, _EXCLUDES)


def _builtin(ref: Any) -> bool:
    # A user definition always takes precedence over reserved-name heuristics.
    return bool(ref and ref.kind in CALLABLE_KINDS and not ref.is_definition()
                and (ref.spelling or "").startswith("__builtin_"))


def _child_reader(tu):
    """Reuse one ctypes visitor for the whole TU, preserving child order."""
    visitor_type = getattr(ci, "callbacks", {}).get("cursor_visit")
    if visitor_type is None or not hasattr(ci.conf.lib, "clang_visitChildren"):
        return lambda cursor: list(cursor.get_children())

    @visitor_type
    def visit(child, parent, children):
        # Mirror cindex.Cursor.get_children(): hold the TU while cursors live.
        child._tu = tu
        children.append(child)
        return 1  # CXChildVisit_Continue

    def children(cursor):
        items = []
        try:
            ci.conf.lib.clang_visitChildren(cursor, visit, items)
        except (TypeError, AttributeError):
            return list(cursor.get_children())
        return items

    return children


def _file_lookup():
    """One lookup per CXFile per TU. Native handles may be reused by the next TU."""
    names = {}

    def lookup(file):
        if not file:
            return ""
        try:
            key = addressof(file.obj.contents)
        except (AttributeError, TypeError, ValueError):
            return source_path(file.name)
        if key not in names:
            names[key] = source_path(file.name)
        return names[key]

    return lookup


def _call_target(call: Any, file_name):
    ref = call.referenced
    if _builtin(ref):
        return "builtin", ref
    if ref and ref.kind in CALLABLE_KINDS:
        target = ref.get_definition() or ref
        loc = target.location
        if loc.file and _included(file_name(loc.file)):
            return "direct", target
        return ("external" if loc.file else "unknown"), target
    if ref and ref.kind == ci.CursorKind.OVERLOADED_DECL_REF:
        return "ambiguous", ref
    callee = next(iter(call.get_children()), None)
    if callee is not None:
        typ = callee.type.get_canonical()
        if typ.kind in (ci.TypeKind.POINTER, ci.TypeKind.MEMBERPOINTER):
            typ = typ.get_pointee().get_canonical()
        if typ.kind in (ci.TypeKind.FUNCTIONPROTO, ci.TypeKind.FUNCTIONNOPROTO):
            return "indirect", ref
    return "unknown", ref


def _arg_functions(arg: Any, read_children):
    """Yield functions referenced by a call argument (callback/task entry).

    A conditional or initializer-list expression can name more than one
    callback. Yield all candidates instead of stopping at the first child.
    """
    if arg.kind in CALL_KINDS:
        return
    try:
        ref = arg.referenced
    except Exception:
        ref = None
    if ref is not None and ref.kind in CALLABLE_KINDS:
        yield ref
        return
    try:
        children = read_children(arg)
    except Exception:
        children = []
    for child in children:
        if child.kind in CALL_KINDS:
            # Do not treat foo(bar()) as passing bar as a callback.
            continue
        yield from _arg_functions(child, read_children)


def _overridden_methods(cursor):
    """Read immediate overrides from the same libclang that owns the TU."""
    if hasattr(cursor, "get_overridden_cursors"):
        return list(cursor.get_overridden_cursors() or ())
    # The libclang wheel exports these C functions but does not wrap them
    # in cindex.Cursor. Copy the CXCursor values before releasing the array.
    from ctypes import POINTER, byref, c_uint
    array_type = POINTER(ci.Cursor)
    get = ci.conf.lib.clang_getOverriddenCursors
    dispose = ci.conf.lib.clang_disposeOverriddenCursors
    get.argtypes = [ci.Cursor, POINTER(array_type), POINTER(c_uint)]
    get.restype = None
    dispose.argtypes = [array_type]
    dispose.restype = None
    array = array_type()
    count = c_uint()
    get(cursor, byref(array), byref(count))
    result = []
    try:
        for i in range(count.value):
            base = ci.Cursor.from_buffer_copy(array[i])
            base._tu = cursor.translation_unit
            result.append(base)
    finally:
        if array:
            dispose(array)
    return result


def _nid(cur: Any) -> str:
    try:
        usr = cur.get_usr()
    except Exception:
        usr = ""
    if usr:
        return usr
    loc = cur.location
    f = source_path(loc.file.name) if loc.file else ""
    return f"{f}:{loc.line}:{loc.column}:{cur.kind.name}:{cur.spelling}"


def _qualified(cur: Any) -> str:
    parts: list[str] = []
    p = cur
    seen = 0
    while p is not None and seen < 64:
        seen += 1
        if p.kind != ci.CursorKind.TRANSLATION_UNIT:
            spelling = p.spelling
            if spelling:
                parts.append(spelling)
        p = p.semantic_parent
    return "::".join(reversed(parts))


def _is_local(cur: Any) -> bool:
    p = cur.semantic_parent
    depth = 0
    while p is not None and p.kind != ci.CursorKind.TRANSLATION_UNIT and depth < 64:
        depth += 1
        if p.kind in CALLABLE_KINDS:
            return True
        p = p.semantic_parent
    return False


def _signature(cur: Any) -> str:
    for attr in ("displayname", "spelling"):
        try:
            value = getattr(cur, attr, "") or ""
        except Exception:
            value = ""
        if value:
            return value[:400]
    try:
        return (cur.type.spelling or "")[:400]
    except Exception:
        return ""


def _diag_path(loc: Any) -> str:
    try:
        return source_path(loc.file.name) if loc.file else ""
    except Exception:
        return ""


def _diag_extra(diag: Any) -> str:
    """Serialize optional libclang diagnostic detail as one JSON column."""
    out: dict[str, Any] = {}
    try:
        category = diag.category_name or ""
        if category:
            out["category"] = category
    except Exception:
        pass
    try:
        option = diag.option or ""
        if option:
            out["option"] = option
    except Exception:
        pass
    try:
        ranges = []
        for r in diag.ranges:
            s, e = r.start, r.end
            ranges.append([_diag_path(s), int(s.line or 0), int(s.column or 0),
                           _diag_path(e), int(e.line or 0), int(e.column or 0)])
        if ranges:
            out["ranges"] = ranges
    except Exception:
        pass
    try:
        notes = []
        for child in diag.children:
            loc = child.location
            notes.append({
                "severity": {1: "note", 2: "warning", 3: "error", 4: "fatal"}.get(
                    int(child.severity or 0), "unknown"),
                "file": _diag_path(loc), "line": int(loc.line or 0),
                "col": int(loc.column or 0), "message": child.spelling or "",
            })
        if notes:
            out["notes"] = notes
    except Exception:
        pass
    try:
        fixits = []
        for fix in diag.fixits:
            s, e = fix.range.start, fix.range.end
            fixits.append({
                "file": _diag_path(s), "line": int(s.line or 0),
                "col": int(s.column or 0), "end_file": _diag_path(e),
                "end_line": int(e.line or 0), "end_col": int(e.column or 0),
                "value": fix.value,
            })
        if fixits:
            out["fixits"] = fixits
    except Exception:
        pass
    return json.dumps(out, ensure_ascii=False, separators=(",", ":")) if out else ""


def _diag_origin(diag: Any, message: str) -> str:
    """Return project or toolchain for one libclang diagnostic."""
    try:
        if getattr(getattr(diag, "location", None), "is_in_system_header", False):
            return "toolchain"
    except Exception:
        pass
    # A reserved identifier alone is not evidence of a compiler intrinsic.
    if re.search(r"\b(?:unknown builtin|use of unknown builtin|undeclared (?:function|identifier)) '__builtin_\w+'", message, re.I):
        return "toolchain"
    # GCC/Clang also expose instruction intrinsics under names such as
    # __dmb/__wfi that are reached through compiler-conditional macros in CMSIS.
    # Require the macro-expansion note to name the same intrinsic rather than
    # downgrading every ordinary reserved identifier.
    intrinsic = re.search(
        r"(?:use of undeclared identifier|call to undeclared function) '(__[A-Za-z_][A-Za-z0-9_]*)'",
        message, re.I,
    )
    if intrinsic:
        name = intrinsic.group(1).lower()
        try:
            for note in getattr(diag, "children", ()):
                expansion = re.search(
                    r"expanded from macro '(__[A-Za-z_][A-Za-z0-9_]*)'",
                    getattr(note, "spelling", "") or "", re.I,
                )
                if expansion and expansion.group(1).lower() == name:
                    return "toolchain"
        except Exception:
            pass
    return "project"


def _node_record(cur: Any, path: str, kind: str) -> dict[str, Any] | None:
    loc = cur.location
    if not loc.file or loc.line <= 0:
        return None
    line = int(loc.line)
    col = int(loc.column or 0)
    try:
        end_line = int(cur.extent.end.line or line)
    except Exception:
        end_line = line
    name = cur.spelling or "<anonymous>"
    qualified = _qualified(cur)
    if cur.kind == ci.CursorKind.LAMBDA_EXPR:
        name = "<lambda>"
        qualified = f"<lambda@{path}:{line}>"
    try:
        is_def = int(bool(cur.is_definition()))
    except Exception:
        is_def = 1 if kind in {"macro", "lambda"} else 0
    if kind in {"macro", "lambda", "namespace", "class_template"} and not is_def:
        # Macro definitions and lambdas are their own definition; namespaces and
        # class templates may report false for forward declarations.
        if kind in {"macro", "lambda"}:
            is_def = 1
    is_virtual = 0
    if kind in {"method", "destructor"}:
        try:
            is_virtual = int(bool(cur.is_virtual_method()))
        except Exception:
            is_virtual = 0
    return {
        "id": _nid(cur),
        "kind": kind,
        "name": name,
        "qualified": qualified,
        "file": path,
        "line": line,
        "col": col,
        "end_line": max(line, end_line),
        "sig": _signature(cur),
        "is_def": is_def,
        "is_virtual": is_virtual,
    }


def parse_and_extract(task: dict[str, Any]) -> dict[str, Any]:
    """Parse one translation unit and return plain dicts (picklable)."""
    started = time.time()
    tu_path = task["tu"]
    mode = task.get("mode", "standard")
    args = list(task.get("args") or [])
    # Do not let the default 20-error limit stop parsing the rest of a TU:
    # compiler-header diagnostics are classified as toolchain warnings below.
    args.append("-ferror-limit=0")
    source_encoding = str(task.get("source_encoding") or "").strip().lower()
    result: dict[str, Any] = {
        "tu": tu_path,
        "nodes": [],
        "edges": [],
        "includes": [],
        "unresolved": [],
        "symbol_refs": [],
        "ref_targets": {},
        "files": [],
        "errors": [],
        "error_count": 0,
        "toolchain_count": 0,
        "elapsed": 0.0,
    }
    try:
        if ci is None:
            raise RuntimeError("libclang Python bindings are not installed")
        if _INDEX is None:
            raise RuntimeError("worker not initialised")
        try:
            size = os.path.getsize(tu_path)
        except OSError as exc:
            result["errors"].append(f"cannot stat {tu_path}: {exc}")
            result["error_count"] = 1
            return result
        if size > _MAX_BYTES:
            result["errors"].append(f"file too large ({size} > {_MAX_BYTES} bytes)")
            result["error_count"] = 1
            return result
        unsaved: list[tuple[str, bytes]] | None = None
        try:
            with open(tu_path, "rb") as fh:
                head = fh.read(min(size, 65536))
            if head.startswith((b"\xff\xfe", b"\xfe\xff")):
                # UTF-16 sources (legacy Keil projects often have them) contain
                # NULs and would otherwise look like ciphertext.  libclang wants
                # UTF-8, so feed it an unsaved-file overlay at the same path:
                # locations, USRs and snippets still refer to the real file.
                try:
                    with open(tu_path, "rb") as fh:
                        raw = fh.read()
                    text = raw.decode("utf-16")
                    unsaved = [(tu_path, text.encode("utf-8"))]
                except (OSError, UnicodeError) as exc:
                    result["errors"].append(f"cannot decode UTF-16 source: {exc}")
                    result["error_count"] = 1
                    return result
            elif b"\x00" in head:
                result["errors"].append(
                    "file contains NUL bytes; it looks encrypted or binary, not source"
                )
                result["error_count"] = 1
                return result
            elif (
                source_encoding not in _NO_TRANSCODE
                and not head.startswith(b"\xef\xbb\xbf")
            ):
                # A project/compile-DB encoding (e.g. GBK) is transcoded in
                # memory to UTF-8 for libclang.  Never write a plaintext temp
                # file: keeps the DLP boundary intact.
                try:
                    with open(tu_path, "rb") as fh:
                        raw = fh.read()
                    # Mixed legacy projects often contain both UTF-8 and GBK
                    # files.  Never transcode a file that is already valid
                    # UTF-8; only files that fail UTF-8 use the configured
                    # legacy encoding.  Keeps UTF-8 files byte-identical for
                    # libclang and avoids needless work on large repositories.
                    try:
                        raw.decode("utf-8")
                        is_utf8 = True
                    except UnicodeDecodeError:
                        is_utf8 = False
                    if not is_utf8:
                        text = raw.decode(source_encoding)
                        unsaved = [(tu_path, text.encode("utf-8"))]
                except (LookupError, UnicodeError, OSError) as exc:
                    result["errors"].append(
                        f"cannot decode source as {source_encoding}: {exc}"
                    )
                    result["error_count"] = 1
                    return result
        except OSError as exc:
            result["errors"].append(f"cannot read {tu_path}: {exc}")
            result["error_count"] = 1
            return result

        from .call_details import enrich

        index = _get_index()
        parse_options = ci.TranslationUnit.PARSE_INCOMPLETE
        tu = index.parse(
            tu_path, args=args, unsaved_files=unsaved, options=parse_options
        )
        nodes_by_id: dict[str, dict[str, Any]] = {}
        node_records: dict[tuple[str, str, int, int, int], dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        includes: list[dict[str, Any]] = []
        seen_files: set[str] = {os.path.normpath(tu_path)}
        ref_seen: set[tuple[str, str, int, int]] = set()

        read_children = _child_reader(tu)
        file_name = _file_lookup()
        normalized_tu = os.path.normpath(tu_path)

        @lru_cache(maxsize=4096)
        def reference_info(ref):
            # Cursor equality checks collisions. Cache only target metadata,
            # never the location of the individual use.
            try:
                path = file_name(ref.location.file)
            except Exception:
                return None
            if not path or not _included(path):
                return None
            return path, _nid(ref)

        def add_node(rec: dict[str, Any] | None) -> None:
            if not rec:
                return
            nid = rec["id"]
            cur = nodes_by_id.get(nid)
            if cur is None or (rec["is_def"] and not cur["is_def"]):
                nodes_by_id[nid] = rec
            # Keep separate declaration/definition records for one USR so
            # declarations remain queryable even inside the same TU.
            node_records[(nid, rec["file"], int(rec["line"]), int(rec["col"]),
                          int(rec["is_def"]))] = rec
            seen_files.add(os.path.normpath(rec["file"]))

        def stub_for(target: Any) -> dict[str, Any] | None:
            try:
                tf = target.location.file.name if target.location.file else None
            except Exception:
                tf = None
            if not tf or not _included(tf):
                return None
            loc = target.location
            try:
                end_line = int(target.extent.end.line or loc.line)
            except Exception:
                end_line = int(loc.line or 0)
            try:
                is_def = int(bool(target.is_definition()))
            except Exception:
                is_def = 0
            is_virtual = 0
            if target.kind in OVERRIDE_KINDS:
                try:
                    is_virtual = int(bool(target.is_virtual_method()))
                except Exception:
                    is_virtual = 0
            return {
                "id": _nid(target),
                "kind": KIND_MAP.get(target.kind, "symbol"),
                "name": target.spelling or "<anonymous>",
                "qualified": _qualified(target),
                "file": source_path(tf),
                "line": int(loc.line or 0),
                "col": int(loc.column or 0),
                "end_line": max(int(loc.line or 0), end_line),
                "sig": _signature(target),
                "is_def": is_def,
                "is_virtual": is_virtual,
            }

        def walk(cur: Any, caller: str | None, enclosing_class: str | None) -> None:
            try:
                f = file_name(cur.location.file) or None
            except Exception:
                f = None

            # Do not descend into system or third-party headers.  The TU root
            # has no file and must be traversed.
            if f is not None and not _included(f):
                return

            # Real (non-self) cursor references power Find All References.
            # Declarations report themselves via .referenced; skip those.
            try:
                referenced = cur.referenced
            except Exception:
                referenced = None
            if referenced is not None and f:
                try:
                    is_self = referenced.hash == cur.hash
                except Exception:
                    is_self = True
                if not is_self:
                    info = reference_info(referenced)
                    if info:
                        rf, target = info
                        line = int(cur.location.line or 0)
                        col = int(cur.location.column or 0)
                        key = (target, f, line, col)
                        if line and key not in ref_seen:
                            ref_seen.add(key)
                            result["symbol_refs"].append({
                                "target": target, "file": f, "line": line, "col": col,
                                "tu": normalized_tu,
                            })
                            if target not in result["ref_targets"]:
                                rloc = referenced.location
                                result["ref_targets"][target] = {
                                    "name": referenced.spelling or "",
                                    "qualified": _qualified(referenced),
                                    "kind": KIND_MAP.get(referenced.kind, "symbol"),
                                    "file": rf,
                                    "line": int(rloc.line or 0),
                                    "col": int(rloc.column or 0),
                                }

            cursor_kind = cur.kind
            kind = KIND_MAP.get(cursor_kind)
            me: str | None = None
            if kind is not None:
                if kind == "variable" and _is_local(cur):
                    kind = None
                elif kind == "namespace" and not cur.spelling:
                    kind = "namespace"
                if kind is not None and f:
                    rec = _node_record(cur, f, kind)
                    if rec:
                        me = rec["id"]
                        add_node(rec)

            if cursor_kind in CALL_KINDS:
                if caller:
                    category, target = _call_target(cur, file_name)
                    loc = target.location if target else None
                    tf = file_name(loc.file) if loc else ""
                    site = dict(src=caller, file=f or "", line=int(cur.location.line or 0),
                                col=int(cur.location.column or 0), tu=normalized_tu)
                    if category == "direct":
                        target_id = _nid(target)
                        if target_id not in nodes_by_id:
                            add_node(stub_for(target))
                        edges.append(dict(site, dst=target_id, kind="calls", confidence=1.0))
                        seen_files.add(tf)
                    else:
                        name = (target.spelling if target else "") or cur.spelling or cur.displayname or "?"
                        row = dict(site, ref_name=name[:200], category=category,
                                   declaration=f"{tf}:{loc.line}" if tf else "")
                        if mode != "basic":
                            enrich(cur, target, row)
                        if row["category"] == "indirect":
                            # Distinct nested calls may share a macro expansion site.
                            row["cursor_hash"] = cur.hash
                        unresolved.append(row)

                # A function passed as an argument is a callback/task entry.
                # This is how RTOS projects create tasks: OSTaskCreate(task_entry, ...)
                # has no syntactic call edge to task_entry otherwise.
                if caller:
                    try:
                        call_args = list(cur.get_arguments())
                    except Exception:
                        call_args = []
                    registered: set[str] = set()
                    for arg in call_args:
                        for fn in _arg_functions(arg, read_children):
                            if fn is None or _builtin(fn):
                                continue
                            try:
                                ff = fn.location.file.name if fn.location.file else None
                            except Exception:
                                ff = None
                            if not ff or not _included(ff):
                                continue
                            target_id = _nid(fn)
                            if target_id == caller or target_id in registered:
                                continue
                            registered.add(target_id)
                            if target_id not in nodes_by_id:
                                rec = stub_for(fn)
                                if rec is None:
                                    continue
                                add_node(rec)
                            edges.append(
                                {
                                    "src": caller,
                                    "dst": target_id,
                                    "kind": "registers",
                                    "file": f or "",
                                    "line": int(cur.location.line or 0),
                                    "col": int(cur.location.column or 0),
                                    "confidence": 0.75,
                                    "tu": normalized_tu,
                                }
                            )
                            seen_files.add(os.path.normpath(ff))

            if cursor_kind in OVERRIDE_KINDS and me and rec["is_virtual"]:
                try:
                    bases = _overridden_methods(cur)
                except Exception as exc:
                    if not errors:
                        errors.append(f"override extraction failed: {exc}")
                    bases = []
                for base in bases:
                    try:
                        bf = base.location.file.name if base.location.file else None
                    except Exception:
                        bf = None
                    if bf and _included(bf):
                        bid = _nid(base)
                        if bid not in nodes_by_id:
                            add_node(stub_for(base))
                        edges.append(
                            {
                                "src": me,
                                "dst": bid,
                                "kind": "overrides",
                                "file": f or "",
                                "line": int(cur.location.line or 0),
                                "col": int(cur.location.column or 0),
                                "confidence": 1.0,
                                "tu": normalized_tu,
                            }
                        )

            if cursor_kind == ci.CursorKind.CXX_BASE_SPECIFIER:
                try:
                    base = cur.referenced
                except Exception:
                    base = None
                # `semantic_parent` is None for CXX_BASE_SPECIFIER in the PyPI
                # bindings, so track the enclosing class while walking.
                pid = enclosing_class
                if pid is None:
                    parent = cur.semantic_parent
                    if parent is not None:
                        try:
                            pf0 = parent.location.file.name if parent.location.file else None
                        except Exception:
                            pf0 = None
                        if pf0 and _included(pf0):
                            pid = _nid(parent)
                try:
                    bf = base.location.file.name if base and base.location.file else None
                except Exception:
                    bf = None
                if base is not None and pid and bf and _included(bf):
                    bid = _nid(base)
                    if bid not in nodes_by_id:
                        add_node(stub_for(base))
                    try:
                        edge_file = cur.location.file.name if cur.location.file else bf
                    except Exception:
                        edge_file = bf
                    edges.append(
                        {
                            "src": pid,
                            "dst": bid,
                            "kind": "inherits",
                            "file": source_path(edge_file or bf),
                            "line": int(cur.location.line or 0),
                            "col": int(cur.location.column or 0),
                            "confidence": 1.0,
                            "tu": normalized_tu,
                        }
                    )

            next_caller = me if cursor_kind in CALLABLE_KINDS else caller
            next_class = me if cursor_kind in CLASS_KINDS else enclosing_class
            try:
                children = read_children(cur)
            except Exception:
                children = []
            for child in children:
                walk(child, next_caller, next_class)

        errors: list[str] = []
        try:
            walk(tu.cursor, None, None)
        finally:
            reference_info.cache_clear()
            # Break the recursive walker closure before the next TU.
            del walk, read_children

        # Include graph (project files only).  Used for header-change impact.
        try:
            for inc in tu.get_includes():
                src = inc.source.name if getattr(inc, "source", None) else None
                dst = inc.include.name if getattr(inc, "include", None) else None
                if not src or not dst:
                    continue
                src = os.path.normpath(src)
                dst = os.path.normpath(dst)
                if not (_included(src) and _included(dst)):
                    continue
                loc = getattr(inc, "location", None)
                includes.append(
                    {
                        "src_file": src,
                        "dst_file": dst,
                        "line": int(getattr(loc, "line", 0) or 0),
                        "tu": os.path.normpath(tu_path),
                    }
                )
                seen_files.add(src)
                seen_files.add(dst)
        except Exception as exc:
            errors.append(f"include extraction failed: {exc}")

        result["diagnostics"] = []
        error_count = 0
        try:
            for diag in tu.diagnostics:
                sev = int(getattr(diag, "severity", 0) or 0)
                if sev:
                    loc = getattr(diag, "location", None)
                    message = getattr(diag, "spelling", "") or ""
                    origin = _diag_origin(diag, message)
                    result["diagnostics"].append((
                        {1: "note", 2: "warning", 3: "error", 4: "fatal"}.get(sev, "unknown"),
                        source_path(loc.file.name) if getattr(loc, "file", None) else "",
                        getattr(loc, "line", 0), getattr(loc, "column", 0),
                        message,
                        _diag_extra(diag),
                        origin,
                    ))
                    if origin == "toolchain":
                        result["toolchain_count"] += 1
                    elif sev >= 3:
                        error_count += 1
                        if len(errors) < 5:
                            where = ""
                            if loc is not None and getattr(loc, "file", None):
                                where = f"{source_path(loc.file.name)}:{getattr(loc, 'line', 0)}: "
                            errors.append(where + message[:300])
        except Exception as exc:
            errors.append(f"diagnostic extraction failed: {exc}")

        result["nodes"] = list(nodes_by_id.values())
        result["node_records"] = list(node_records.values())
        result["edges"] = edges
        result["includes"] = includes
        result["unresolved"] = unresolved
        result["files"] = sorted(seen_files)
        result["errors"] = errors
        result["error_count"] = error_count
    except Exception as exc:  # never let one TU kill the batch
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["error_count"] = 1
    result["elapsed"] = round(time.time() - started, 3)
    return result
