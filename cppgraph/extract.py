from __future__ import annotations

import os
import time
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


def _get_index() -> Any:
    global _INDEX
    if ci is None:
        raise RuntimeError("libclang Python bindings are not installed")
    if _INDEX is None:
        _INDEX = ci.Index.create()
    return _INDEX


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


# Compiler/CMSIS intrinsics are frequently reached through macros such as
# POSITION_VAL(VAL) -> __CLZ(__RBIT(VAL)).  They are not useful call-graph
# edges: their "definition" is a macro expansion site, not project code.
_INTRINSIC_NAMES = {
    "__CLZ",
    "__RBIT",
    "__REV",
    "__REV16",
    "__REVSH",
    "__SSAT",
    "__USAT",
    "__NOP",
    "__WFI",
    "__WFE",
    "__SEV",
    "__ISB",
    "__DSB",
    "__DMB",
    "__enable_irq",
    "__disable_irq",
    "__get_PRIMASK",
    "__set_PRIMASK",
    "__get_CONTROL",
    "__set_CONTROL",
    "__get_IPSR",
    "__get_MSP",
    "__set_MSP",
    "__get_PSP",
    "__set_PSP",
    "__get_FPSCR",
    "__set_FPSCR",
}


def _is_intrinsic_name(name: str) -> bool:
    name = (name or "").strip()
    return (
        name.startswith("__builtin_")
        or name.startswith("__cmsis_")
        or name in _INTRINSIC_NAMES
    )


def _is_intrinsic(target: Any, call: Any) -> bool:
    try:
        name = target.spelling or ""
    except Exception:
        name = ""
    if _is_intrinsic_name(name):
        return True
    try:
        if call.location.is_macro_expansion() and name.startswith("__"):
            return True
    except Exception:
        pass
    return False


def _arg_function(arg: Any) -> Any:
    """Return a function referenced by a call argument (callback/task entry)."""
    try:
        ref = arg.referenced
    except Exception:
        ref = None
    if ref is not None and ref.kind in CALLABLE_KINDS:
        return ref
    try:
        children = list(arg.get_children())
    except Exception:
        children = []
    for child in children:
        if child.kind in CALL_KINDS:
            # Do not treat foo(bar()) as passing bar as a callback.
            continue
        found = _arg_function(child)
        if found is not None:
            return found
    return None


def _nid(cur: Any) -> str:
    try:
        usr = cur.get_usr()
    except Exception:
        usr = ""
    if usr:
        return usr
    loc = cur.location
    f = loc.file.name if loc.file else ""
    return f"{f}:{loc.line}:{loc.column}:{cur.kind.name}:{cur.spelling}"


def _qualified(cur: Any) -> str:
    parts: list[str] = []
    p = cur
    seen = 0
    while p is not None and seen < 64:
        seen += 1
        if p.kind != ci.CursorKind.TRANSLATION_UNIT and p.spelling:
            parts.append(p.spelling)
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
    args = list(task.get("args") or [])
    source_encoding = str(task.get("source_encoding") or "").strip().lower()
    result: dict[str, Any] = {
        "tu": tu_path,
        "nodes": [],
        "edges": [],
        "includes": [],
        "unresolved": [],
        "variable_events": [],
        "variable_flows": [],
        "files": [],
        "errors": [],
        "error_count": 0,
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

        index = _get_index()
        parse_options = ci.TranslationUnit.PARSE_INCOMPLETE
        tu = index.parse(
            tu_path, args=args, unsaved_files=unsaved, options=parse_options
        )

        nodes_by_id: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        includes: list[dict[str, Any]] = []
        seen_files: set[str] = {os.path.normpath(tu_path)}

        def add_node(rec: dict[str, Any] | None) -> None:
            if not rec:
                return
            nid = rec["id"]
            cur = nodes_by_id.get(nid)
            if cur is None or (rec["is_def"] and not cur["is_def"]):
                nodes_by_id[nid] = rec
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
                "file": tf,
                "line": int(loc.line or 0),
                "col": int(loc.column or 0),
                "end_line": max(int(loc.line or 0), end_line),
                "sig": _signature(target),
                "is_def": is_def,
                "is_virtual": is_virtual,
            }

        def walk(cur: Any, caller: str | None, enclosing_class: str | None) -> None:
            try:
                f = cur.location.file.name if cur.location.file else None
            except Exception:
                f = None

            # Do not descend into system or third-party headers.  The TU root
            # has no file and must be traversed.
            if f is not None and not _included(f):
                return

            kind = KIND_MAP.get(cur.kind)
            me: str | None = None
            if kind is not None:
                if kind == "variable" and _is_local(cur):
                    kind = None
                elif kind == "namespace" and not cur.spelling:
                    kind = "namespace"
                if kind is not None and f:
                    rec = _node_record(cur, os.path.normpath(f), kind)
                    if rec:
                        me = rec["id"]
                        add_node(rec)

            if cur.kind in CALL_KINDS:
                try:
                    ref = cur.referenced
                except Exception:
                    ref = None
                if ref is not None and _is_intrinsic(ref, cur):
                    # Macro-expanded compiler/CMSIS intrinsic; not a project call.
                    ref = None
                    intrinsic = True
                else:
                    intrinsic = False
                if not intrinsic:
                    if ref is None:
                        name = (cur.displayname or cur.spelling or "?")[:200]
                        if caller and not _is_intrinsic_name(name):
                            unresolved.append(
                                {
                                    "src": caller,
                                    "ref_name": name,
                                    "file": f or "",
                                    "line": int(cur.location.line or 0),
                                    "tu": os.path.normpath(tu_path),
                                }
                            )
                    else:
                        try:
                            target = ref.get_definition() or ref
                        except Exception:
                            target = ref
                        try:
                            tf = target.location.file.name if target.location.file else None
                        except Exception:
                            tf = None
                        if caller and tf and _included(tf):
                            target_id = _nid(target)
                            if target_id not in nodes_by_id:
                                add_node(stub_for(target))
                            edges.append(
                                {
                                    "src": caller,
                                    "dst": target_id,
                                    "kind": "calls",
                                    "file": f or "",
                                    "line": int(cur.location.line or 0),
                                    "col": int(cur.location.column or 0),
                                    "confidence": 1.0,
                                    "tu": os.path.normpath(tu_path),
                                }
                            )
                            seen_files.add(os.path.normpath(tf))
                        elif caller:
                            unresolved.append(
                                {
                                    "src": caller,
                                    "ref_name": (cur.displayname or cur.spelling or "?")[:200],
                                    "file": f or "",
                                    "line": int(cur.location.line or 0),
                                    "tu": os.path.normpath(tu_path),
                                }
                            )

                # A function passed as an argument is a callback/task entry.
                # This is how RTOS projects create tasks: OSTaskCreate(task_entry, ...)
                # has no syntactic call edge to task_entry otherwise.
                if caller:
                    try:
                        call_args = list(cur.get_arguments())
                    except Exception:
                        call_args = []
                    for arg in call_args:
                        fn = _arg_function(arg)
                        if fn is None or _is_intrinsic(fn, cur):
                            continue
                        try:
                            ff = fn.location.file.name if fn.location.file else None
                        except Exception:
                            ff = None
                        if not ff or not _included(ff):
                            continue
                        target_id = _nid(fn)
                        if target_id == caller:
                            continue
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
                                "tu": os.path.normpath(tu_path),
                            }
                        )
                        seen_files.add(os.path.normpath(ff))

            if cur.kind in OVERRIDE_KINDS and me and hasattr(cur, "get_overridden_cursors"):
                try:
                    bases = cur.get_overridden_cursors() or []
                except Exception:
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
                                "tu": os.path.normpath(tu_path),
                            }
                        )

            if cur.kind == ci.CursorKind.CXX_BASE_SPECIFIER:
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
                            "file": edge_file or bf,
                            "line": int(cur.location.line or 0),
                            "col": int(cur.location.column or 0),
                            "confidence": 1.0,
                            "tu": os.path.normpath(tu_path),
                        }
                    )

            next_caller = me if cur.kind in CALLABLE_KINDS else caller
            next_class = me if cur.kind in CLASS_KINDS else enclosing_class
            try:
                children = list(cur.get_children())
            except Exception:
                children = []
            for child in children:
                walk(child, next_caller, next_class)

        walk(tu.cursor, None, None)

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
        except Exception:
            pass

        errors: list[str] = []
        error_count = 0
        try:
            for diag in tu.diagnostics:
                sev = int(getattr(diag, "severity", 0) or 0)
                if sev >= 3:
                    error_count += 1
                    if len(errors) < 5:
                        loc = getattr(diag, "location", None)
                        where = ""
                        if loc is not None and getattr(loc, "file", None):
                            where = f"{loc.file.name}:{getattr(loc, 'line', 0)}: "
                        errors.append(where + (getattr(diag, "spelling", "") or "")[:300])
        except Exception:
            pass

        result["nodes"] = list(nodes_by_id.values())
        result["edges"] = edges
        result["includes"] = includes
        result["unresolved"] = unresolved
        result["files"] = sorted(seen_files)
        result["errors"] = errors
        result["error_count"] = error_count
        try:
            from .dataflow_extract import extract_dataflow

            result["variable_events"], result["variable_flows"] = extract_dataflow(
                tu, tu_path, _PROJECT, _EXCLUDES
            )
        except Exception as exc:  # dataflow must not break call-graph extraction
            result["errors"].append(f"dataflow extraction failed: {type(exc).__name__}: {exc}")
    except Exception as exc:  # never let one TU kill the batch
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["error_count"] = 1
    result["elapsed"] = round(time.time() - started, 3)
    return result
