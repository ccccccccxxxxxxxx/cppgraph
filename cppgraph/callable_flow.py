from __future__ import annotations

import ctypes
import os
from itertools import islice
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import extract as ex


def _kind(name: str) -> Any:
    return getattr(ex.ci.CursorKind, name, None) if ex.ci is not None else None


PARM_DECL = _kind("PARM_DECL")
ARRAY_SUBSCRIPT_EXPR = _kind("ARRAY_SUBSCRIPT_EXPR")
UNEXPOSED_EXPR = _kind("UNEXPOSED_EXPR")
PAREN_EXPR = _kind("PAREN_EXPR")
MEMBER_CALL = _kind("CXX_MEMBER_CALL_EXPR")
BINARY_OPERATOR = _kind("BINARY_OPERATOR")
COMPOUND_ASSIGNMENT_OPERATOR = _kind("COMPOUND_ASSIGNMENT_OPERATOR")
TYPE_REF = _kind("TYPE_REF")
NAMESPACE = _kind("NAMESPACE")

ASSIGN_OPS = {"=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="}
INCDEC_OPS = {"++", "--"}
UNEVAL_PREFIXES = ("sizeof", "alignof", "decltype", "typeid", "noexcept")


@dataclass
class Ctx:
    func: str = ""
    func_q: str = ""
    cls: str = ""
    cls_q: str = ""
    params: dict[str, str] = field(default_factory=dict)
    # Immutable values allow branch snapshots to share unmodified definitions.
    definitions: dict[str, tuple[Definition, ...]] = field(default_factory=dict)
    # Vars whose reaching writes crossed a loop/switch boundary. Kept apart
    # from definitions: clearing alone left the post-loop read looking definite.
    loop_unknown: set[str] = field(default_factory=set)

    def define(self, var: str, sources: list[Src], cur: Any) -> None:
        self.loop_unknown.discard(var)
        if var.startswith(("l:", "p:")):
            if len(sources) == 1:
                previous = self.definitions.get(sources[0].var)
                if previous and sources[0].tag == "value" and all(
                    values and all(s.tag == "function" for s in values)
                    for _, _, _, values in previous
                ):
                    sources = [s for _, _, _, values in previous for s in values]
            self.definitions[var] = ((_file(cur) or "", _line(cur), _col(cur), tuple(sources)),)

    def pointee(self, var: str) -> Src | None:
        defs = self.definitions.get(var, ())
        if len(defs) == 1:
            sources = defs[0][3]
            if len(sources) == 1 and sources[0].tag == "address":
                return sources[0]
        return None

    def merge(self, other: dict[str, tuple[Definition, ...]]) -> None:
        """At a branch join, a missing path represents an unknown value."""
        for var in other.keys() | self.definitions.keys():
            left, right = other.get(var, ()), self.definitions.get(var, ())
            if left != right:
                joined = left + tuple(d for d in right if d not in left)
                if (not left or not right) and UNKNOWN not in joined:
                    joined += (UNKNOWN,)
                self.definitions[var] = joined


@dataclass
class Src:
    var: str
    name: str = ""
    tag: str = "value"
    confidence: float = 1.0


Definition = tuple[str, int, int, tuple[Src, ...]]
UNKNOWN: Definition = ("", 0, 0, ())


def _exits(cur: Any) -> bool:
    if cur.kind == _kind("COMPOUND_STMT"):
        statements = list(cur.get_children())
        return bool(statements) and _exits(statements[-1])
    return cur.kind in {_kind("RETURN_STMT"), _kind("CXX_THROW_EXPR")}


def _file(cur: Any) -> str | None:
    try:
        return ex.source_path(cur.location.file.name) if cur.location.file else None
    except Exception:
        return None


def _line(cur: Any) -> int:
    try:
        return int(cur.location.line or 0)
    except Exception:
        return 0


def _col(cur: Any) -> int:
    try:
        return int(cur.location.column or 0)
    except Exception:
        return 0


def _expr_text(cur: Any) -> str:
    try:
        tokens = [t.spelling for t in islice(cur.get_tokens(), 24)]
    except Exception:
        tokens = []
    if tokens:
        return " ".join(tokens)[:120]
    for attr in ("displayname", "spelling"):
        try:
            value = getattr(cur, attr, "") or ""
        except Exception:
            value = ""
        value = value.replace("\n", " ").strip()
        if value:
            return value[:120]
    path = _file(cur)
    line = _line(cur)
    if path and line:
        try:
            raw = Path(path).read_bytes()
            text = None
            for enc in ("utf-8-sig", "gb18030", "latin-1"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text:
                lines = text.splitlines()
                if 0 < line <= len(lines):
                    return lines[line - 1].strip()[:120]
        except Exception:
            pass
    return cur.kind.name


def _operator_text(cur: Any) -> str:
    if cur.kind in (BINARY_OPERATOR, COMPOUND_ASSIGNMENT_OPERATOR):
        op = _binary_operator_text(cur)
        if op is not None:
            return op
    for attr in ("spelling", "displayname"):
        try:
            value = getattr(cur, attr, "") or ""
        except Exception:
            value = ""
        if value in ASSIGN_OPS or value in INCDEC_OPS or value in {"&", "*"}:
            return value
        if value.startswith("operator"):
            value = value[len("operator") :].strip()
            if value in ASSIGN_OPS or value in INCDEC_OPS:
                return value
    try:
        if cur.kind == _kind("BINARY_OPERATOR"):
            # Ignore operators nested in either operand, e.g. *p = a * b.
            lhs, rhs = list(cur.get_children())[:2]
            start, end = lhs.extent.end.offset, rhs.extent.start.offset
            for token in cur.get_tokens():
                if token.location.offset >= start:
                    return token.spelling if token.location.offset < end else ""
            return ""
        for token in islice(cur.get_tokens(), 64):
            spelling = token.spelling
            if spelling in ASSIGN_OPS or spelling in INCDEC_OPS or spelling in {"&", "*"}:
                return spelling
    except Exception:
        pass
    return ""


_BINARY_OP_KIND_FN: Any = None
_BINARY_OP_SPELLING_FN: Any = None
_BINARY_OP_TEXT: dict[int, str] = {}


def _binary_operator_text(cur: Any) -> str | None:
    """Return the operator spelling via libclang, without scanning tokens.

    clang_getCursorBinaryOperatorKind() and clang_getBinaryOperatorKindSpelling()
    are C API functions not exposed by clang.cindex's function table, so bind
    them once with ctypes. Fall back to the old token scan if unavailable.
    """
    global _BINARY_OP_KIND_FN, _BINARY_OP_SPELLING_FN
    if _BINARY_OP_KIND_FN is None:
        try:
            lib = ex.ci.conf.lib
            kind_fn = getattr(lib, "clang_getCursorBinaryOperatorKind", None)
            spelling_fn = getattr(lib, "clang_getBinaryOperatorKindSpelling", None)
            if kind_fn is None or spelling_fn is None:
                _BINARY_OP_KIND_FN = False
                return None
            kind_fn.argtypes = [type(cur)]
            kind_fn.restype = ctypes.c_int
            spelling_fn.argtypes = [ctypes.c_int]
            spelling_fn.restype = ex.ci._CXString
            _BINARY_OP_KIND_FN = kind_fn
            _BINARY_OP_SPELLING_FN = spelling_fn
        except Exception:
            _BINARY_OP_KIND_FN = False
            return None
    if not _BINARY_OP_KIND_FN:
        return None
    try:
        kind = int(_BINARY_OP_KIND_FN(cur))
        if not kind:
            return None
        text = _BINARY_OP_TEXT.get(kind)
        if text is None:
            raw = _BINARY_OP_SPELLING_FN(kind)
            text = ex.ci._CXString.from_result(raw)
            try:
                ex.ci.conf.lib.clang_disposeString(raw)
            except Exception:
                pass
            _BINARY_OP_TEXT[kind] = text
        return text
    except Exception:
        return None


def _is_unevaluated(cur: Any) -> bool:
    if cur.kind not in {UNEXPOSED_EXPR, _kind("UNARY_OPERATOR")}:
        return False
    try:
        first = next(iter(cur.get_tokens()), None)
        return first is not None and first.spelling in UNEVAL_PREFIXES
    except Exception:
        return False


def _void_result(func: Any) -> bool:
    try:
        result = func.result_type
        return result.kind == ex.ci.TypeKind.VOID
    except Exception:
        return False


def _norm(path: str | None) -> str:
    return os.path.normcase(os.path.normpath(path or ""))


class DataflowExtractor:
    def __init__(self, tu: Any, tu_path: str, project: str, excludes: list[str]):
        self.tu = tu
        self.tu_path = os.path.normpath(tu_path)
        self.project = project
        self.excludes = excludes
        self.pointers_only = False
        self.events: list[dict[str, Any]] = []
        self.flows: list[dict[str, Any]] = []
        self.event_keys: set[tuple[Any, ...]] = set()
        self.flow_keys: set[tuple[Any, ...]] = set()
        self.names: dict[str, str] = {}
        self.indirect = {}
        self.specializations = {}

    # ------------------------------------------------------------------ writes
    def event(
        self,
        var: str,
        name: str,
        scope: str,
        kind: str,
        cur: Any,
        ctx: Ctx,
        *,
        is_def: int = 0,
        expr: str = "",
        confidence: float = 1.0,
        file: str | None = None,
    ) -> None:
        if self.pointers_only:
            self.names.setdefault(var, name)
            return
        path = file or _file(cur)
        if not path or not ex._included(path):
            return
        if var not in self.names:
            self.names[var] = name
        key = (var, kind, path, _line(cur), _col(cur))
        if key in self.event_keys:
            return
        self.event_keys.add(key)
        self.events.append(
            {
                "var": var,
                "name": name.rsplit("::", 1)[-1],
                "qualified": name,
                "scope": scope,
                "kind": kind,
                "func": ctx.func,
                "cls": ctx.cls,
                "file": path,
                "line": _line(cur),
                "col": _col(cur),
                "is_def": is_def,
                "expr": expr,
                "confidence": confidence,
                "tu": self.tu_path,
            }
        )

    def flow(
        self,
        src: Src,
        dst_var: str,
        dst_name: str,
        kind: str,
        cur: Any,
        ctx: Ctx,
        confidence: float | None = None,
    ) -> None:
        if not dst_var or src.var == dst_var:
            return
        path = _file(cur) or ""
        if not path or not ex._included(path):
            return
        conf = src.confidence if confidence is None else confidence
        key = (src.var, dst_var, kind, path, _line(cur), _col(cur))
        if key in self.flow_keys:
            return
        self.flow_keys.add(key)
        self.flows.append(
            {
                "src": src.var,
                "dst": dst_var,
                "src_name": src.name or self.names.get(src.var, src.var),
                "dst_name": dst_name or self.names.get(dst_var, dst_var),
                "kind": kind,
                "file": path,
                "line": _line(cur),
                "col": _col(cur),
                "confidence": conf,
                "tu": self.tu_path,
            }
        )

    def id_for(self, decl: Any, ctx: Ctx) -> str | None:
        if decl is None:
            return None
        kind = decl.kind
        if kind == _kind("FIELD_DECL"):
            return "f:" + ex._nid(decl)
        if kind == PARM_DECL:
            nid = ex._nid(decl)
            if nid in ctx.params:
                return ctx.params[nid]
            return "p:" + nid
        if kind == _kind("VAR_DECL"):
            if ex._is_local(decl):
                path = _file(decl) or ""
                return "l:%s:%d:%d:%s" % (
                    _norm(path),
                    _line(decl),
                    _col(decl),
                    decl.spelling or "?",
                )
            return "g:" + ex._nid(decl)
        return None

    def decl_name(self, decl: Any) -> str:
        try:
            q = ex._qualified(decl)
        except Exception:
            q = ""
        return q or getattr(decl, "spelling", "") or "<anonymous>"

    # ------------------------------------------------------------------ lvalue
    def lvalue(self, cur: Any, ctx: Ctx, mode: str, expr_text: str = "") -> Src | None:
        if cur is None:
            return None
        while cur.kind in {PAREN_EXPR, UNEXPOSED_EXPR}:
            try:
                children = list(cur.get_children())
            except Exception:
                children = []
            if len(children) != 1:
                break
            cur = children[0]
        if cur.kind == _kind("DECL_REF_EXPR"):
            try:
                ref = cur.referenced
            except Exception:
                ref = None
            vid = self.id_for(ref, ctx)
            if ref is not None and vid:
                name = self.decl_name(ref)
                self.event(vid, name, self.scope(ref), mode, cur, ctx, expr=expr_text)
                return Src(vid, name, "value")
            return None
        if cur.kind == _kind("MEMBER_REF_EXPR"):
            try:
                ref = cur.referenced
            except Exception:
                ref = None
            vid = self.id_for(ref, ctx)
            if ref is not None and vid:
                name = self.decl_name(ref)
                self.event(vid, name, "field", mode, cur, ctx, expr=expr_text)
                bases = self._base_sources(cur, ctx)
                if self._is_arrow(cur):
                    for src in bases:
                        if ctx.pointee(src.var):
                            continue
                        self.event(
                            src.var,
                            self.names.get(src.var, src.var),
                            "field",
                            "unresolved",
                            cur,
                            ctx,
                            expr="pointee through ->",
                            confidence=0.5,
                        )
                return Src(vid, name, "field")
            return None
        if cur.kind == _kind("UNARY_OPERATOR") and _operator_text(cur) == "*":
            for src in self.visit_children(cur, ctx):
                dest = ctx.pointee(src.var)
                if dest:
                    self.event(dest.var, dest.name, "global" if dest.var.startswith("g:") else "local",
                               mode, cur, ctx, expr=expr_text, confidence=0.8)
                    return Src(dest.var, dest.name, "value", 0.8)
                self.event(
                    src.var,
                    self.names.get(src.var, src.var),
                    "local",
                    "unresolved",
                    cur,
                    ctx,
                    expr="*p pointee unknown",
                    confidence=0.5,
                )
            return None
        if cur.kind == ARRAY_SUBSCRIPT_EXPR:
            bases = self.array_base(cur, ctx, mode)
            return bases[0] if len(bases) == 1 else None
        self.visit(cur, ctx, "read")
        return None

    def scope(self, decl: Any) -> str:
        if decl.kind == PARM_DECL:
            return "parameter"
        if decl.kind == _kind("FIELD_DECL"):
            return "field"
        if decl.kind == _kind("VAR_DECL") and not ex._is_local(decl):
            return "global"
        return "local"

    @staticmethod
    def pointer_alias(ctx: Ctx, sources: list[Src]) -> list[Src]:
        """Carry a simple local pointer alias through a value copy.

        ``int *q = p`` reads p as a value, but *q must still resolve to what p
        points at. Only a single unambiguous address binding is propagated;
        branches, unknown pointees and unrelated value copies stay unchanged.
        """
        if len(sources) != 1 or sources[0].tag != "value":
            return sources
        dest = ctx.pointee(sources[0].var)
        return [dest] if dest is not None else sources

    def _is_arrow(self, cur: Any) -> bool:
        try:
            return any(t.spelling == "->" for t in islice(cur.get_tokens(), 8))
        except Exception:
            return False

    def _base_sources(self, cur: Any, ctx: Ctx) -> list[Src]:
        try:
            children = list(cur.get_children())
        except Exception:
            children = []
        if not children:
            return []
        return self.visit(children[0], ctx, "read")

    def visit_children(self, cur: Any, ctx: Ctx) -> list[Src]:
        sources: list[Src] = []
        try:
            children = list(cur.get_children())
        except Exception:
            children = []
        for child in children:
            sources.extend(self.visit(child, ctx, "read"))
        return sources

    def array_base(self, cur, ctx, role="read"):
        children = list(cur.get_children())
        if not children:
            return []
        base = self.visit(children[0], ctx)
        for index in children[1:]:
            self.visit(index, ctx)
        index = _expr_text(children[1]) if len(children) > 1 else "?"
        for src in base:
            if role != "read":
                self.event(src.var, src.name, "array", role, cur, ctx,
                           expr=f"element [{index}]", confidence=0.7)
            if not index.isdecimal():
                self.event(src.var, src.name, "array", "unresolved", cur, ctx,
                           expr="dynamic array index", confidence=0.5)
        return base

    # ------------------------------------------------------------------ visitor
    def visit(self, cur: Any, ctx: Ctx, role: str = "read") -> list[Src]:
        path = _file(cur)
        if path is not None and not ex._included(path):
            return []
        if _is_unevaluated(cur):
            return []
        kind = cur.kind

        if kind in {_kind("IF_STMT"), _kind("CONDITIONAL_OPERATOR")}:
            children = list(cur.get_children())
            if len(children) in (2, 3):
                self.visit(children[0], ctx)
                before = ctx.definitions.copy()
                sources = self.visit(children[1], ctx)
                then = ctx.definitions
                ctx.definitions = before
                if len(children) == 3:
                    sources += self.visit(children[2], ctx)
                if len(children) == 3 and _exits(children[2]):
                    ctx.definitions = then
                elif not _exits(children[1]):
                    ctx.merge(then)
                return sources if kind == _kind("CONDITIONAL_OPERATOR") else []
        if kind in {_kind("FOR_STMT"), _kind("WHILE_STMT"), _kind("DO_STMT"),
                    _kind("SWITCH_STMT"), _kind("CXX_FOR_RANGE_STMT")}:
            before = set(ctx.definitions)
            ctx.definitions.clear()
            self.visit_children(cur, ctx)
            ctx.loop_unknown.update(before | set(ctx.definitions))
            ctx.definitions.clear()
            return []

        if kind in ex.CALLABLE_KINDS:
            return self.visit_callable(cur, ctx)
        if kind in ex.CLASS_KINDS:
            return self.visit_class(cur, ctx)
        if kind == _kind("NAMESPACE"):
            self.visit_children(cur, ctx)
            return []

        if kind == PARM_DECL:
            return []

        if kind == _kind("VAR_DECL"):
            return self.visit_var_decl(cur, ctx)
        if kind == _kind("FIELD_DECL"):
            return self.visit_field_decl(cur, ctx)

        if kind == _kind("BINARY_OPERATOR"):
            op = _operator_text(cur)
            if op in ASSIGN_OPS:
                return self.visit_assignment(cur, ctx, op)
        if kind == _kind("COMPOUND_ASSIGNMENT_OPERATOR"):
            op = _operator_text(cur) or "="
            return self.visit_assignment(cur, ctx, op or "=")

        if kind == _kind("UNARY_OPERATOR"):
            return self.visit_unary(cur, ctx)

        if kind in ex.CALL_KINDS or (MEMBER_CALL is not None and kind == MEMBER_CALL):
            return self.visit_call(cur, ctx)

        if kind == _kind("RETURN_STMT"):
            children = list(cur.get_children()) if hasattr(cur, "get_children") else []
            sources: list[Src] = []
            for child in children:
                sources.extend(self.visit(child, ctx, "read"))
            if ctx.func:
                ret_id = "r:" + ctx.func
                ret_name = f"<return of {ctx.func_q or ctx.func}>"
                self.names[ret_id] = ret_name
                self.event(
                    ret_id, ret_name, "return", "return", cur, ctx,
                    expr=sources[0].name if sources else "",
                )
                if sources:
                    for src in sources:
                        self.flow(src, ret_id, ret_name, "return", cur, ctx, 0.8)
                else:
                    expr_id = f"expr:{_norm(_file(cur))}:{_line(cur)}:{_col(cur)}:return"
                    self.flow(
                        Src(expr_id, "literal/unknown return", "value", 0.6),
                        ret_id, ret_name, "return", cur, ctx, 0.6,
                    )
            return sources

        if kind == _kind("DECL_REF_EXPR"):
            return self.visit_ref(cur, ctx, role)

        if kind == _kind("MEMBER_REF_EXPR"):
            return self.visit_member(cur, ctx, role)

        if kind == ARRAY_SUBSCRIPT_EXPR:
            return self.array_base(cur, ctx)

        if kind == _kind("INIT_LIST_EXPR"):
            canonical = cur.type.get_canonical()
            if canonical.kind == ex.ci.TypeKind.RECORD:
                fields = list(canonical.get_fields())
                sources = []
                for i, child in enumerate(cur.get_children()):
                    values = self.visit(child, ctx)
                    sources.extend(values)
                    if i < len(fields):
                        field = fields[i]
                        for part in child.get_children():
                            if part.kind == _kind("MEMBER_REF") and part.referenced:
                                field = part.referenced
                                break
                        for value in values:
                            if value.tag == "function":
                                self.flow(value, self.id_for(field, ctx), self.decl_name(field),
                                          "field_init", child, ctx, 0.6)
                return sources
            return self.visit_children(cur, ctx)

        return self.visit_children(cur, ctx)

    def visit_callable(self, cur: Any, outer: Ctx) -> list[Src]:
        func_id = ex._nid(cur)
        func_q = ex._qualified(cur)
        cls_id = outer.cls
        cls_q = outer.cls_q
        try:
            parent = cur.semantic_parent
            if parent is not None and parent.kind in ex.CLASS_KINDS:
                cls_id = ex._nid(parent)
                cls_q = ex._qualified(parent)
        except Exception:
            pass
        params: dict[str, str] = {}
        try:
            args = list(cur.get_arguments())
        except Exception:
            args = []
        if not args and cur.kind in (_kind("FUNCTION_TEMPLATE"), _kind("LAMBDA_EXPR")):
            args = [child for child in cur.get_children() if child.kind == PARM_DECL]
        for idx, parm in enumerate(args):
            pid = f"p:{func_id}#{idx}"
            params[ex._nid(parm)] = pid
            self.names[pid] = self.decl_name(parm) or getattr(parm, "spelling", "") or f"arg{idx}"
            self.event(
                pid,
                self.names[pid],
                "parameter",
                "declare",
                parm,
                Ctx(func_id, func_q, cls_id, cls_q),
                is_def=1,
                expr="parameter",
            )
        if not _void_result(cur):
            ret_id = "r:" + func_id
            self.names[ret_id] = f"<return of {func_q or func_id}>"
            self.event(
                ret_id,
                self.names[ret_id],
                "return",
                "declare",
                cur,
                Ctx(func_id, func_q, cls_id, cls_q),
                is_def=int(bool(cur.is_definition())),
                expr="return value",
            )
        ctx = Ctx(func_id, func_q, cls_id, cls_q, params)
        try:
            children = list(cur.get_children())
        except Exception:
            children = []
        for child in children:
            if child.kind == PARM_DECL:
                continue
            self.visit(child, ctx)
        if cur.kind == _kind("LAMBDA_EXPR"):
            return [Src("fn:" + func_id, "<lambda>", "function")]
        return []

    def visit_class(self, cur: Any, ctx: Ctx) -> list[Src]:
        cls_id = ex._nid(cur)
        cls_q = ex._qualified(cur)
        child = Ctx(ctx.func, ctx.func_q, cls_id, cls_q, dict(ctx.params))
        for c in cur.get_children():
            self.visit(c, child)
        return []

    def visit_var_decl(self, cur: Any, ctx: Ctx) -> list[Src]:
        vid = self.id_for(cur, ctx)
        if not vid:
            return []
        name = self.decl_name(cur)
        scope = self.scope(cur)
        self.names[vid] = name
        source_ext = os.path.splitext(_file(cur) or "")[1].lower()
        is_def = int(
            bool(cur.is_definition())
            or scope in {"local", "parameter"}
            or (scope == "global" and source_ext not in {".h", ".hh", ".hpp", ".hxx", ".inl"})
        )
        self.event(
            vid, name, scope, "declare", cur, ctx,
            is_def=is_def,
            expr="" if self.pointers_only else _expr_text(cur),
        )
        try:
            children = list(cur.get_children())
        except Exception:
            children = []
        sources: list[Src] = []
        for child in children:
            if child.kind in {TYPE_REF, PARM_DECL}:
                continue
            # Initializer expression(s).
            if (child.kind == _kind("INIT_LIST_EXPR")
                    and cur.type.get_canonical().kind == ex.ci.TypeKind.CONSTANTARRAY):
                child_sources = []
                for index, element in enumerate(child.get_children()):
                    values = self.visit(element, ctx)
                    child_sources.extend(values)
                    for value in values:
                        if value.tag == "function":
                            self.flow(value, f"slot:{vid}:{index}", f"{name}[{index}]",
                                      "element_init", element, ctx, 0.8)
            else:
                child_sources = self.visit(child, ctx, "read")
            ctx.define(vid, self.pointer_alias(ctx, child_sources), cur)
            sources.extend(child_sources)
            self.event(
                vid, name, scope, "init", cur, ctx,
                expr="" if self.pointers_only else _expr_text(child),
            )
            if child_sources:
                for src in child_sources:
                    kind = "address" if src.tag == "address" else (
                        "call_result" if src.var.startswith("r:") else "init"
                    )
                    self.flow(src, vid, name, kind, cur, ctx)
            elif not self.pointers_only:
                expr_id = f"expr:{_norm(_file(cur))}:{_line(cur)}:{_col(cur)}:init"
                self.flow(
                    Src(expr_id, f"literal/expr {_expr_text(child)}", "value", 0.6),
                    vid, name, "init", cur, ctx, 0.6,
                )
        if not children:
            return []
        return [Src(vid, name, "value")]

    def visit_field_decl(self, cur: Any, ctx: Ctx) -> list[Src]:
        vid = self.id_for(cur, ctx)
        if not vid:
            return []
        name = self.decl_name(cur)
        self.names[vid] = name
        self.event(vid, name, "field", "declare", cur, ctx, is_def=1, expr="" if self.pointers_only else _expr_text(cur))
        return []

    def visit_ref(self, cur: Any, ctx: Ctx, role: str) -> list[Src]:
        try:
            ref = cur.referenced
        except Exception:
            ref = None
        if ref is not None and ref.kind in ex.CALLABLE_KINDS:
            return [Src("fn:" + ex._nid(ref), ex._qualified(ref), "function")]
        vid = self.id_for(ref, ctx) if ref is not None else None
        if ref is None or vid is None:
            return []
        name = self.decl_name(ref)
        kind = "read" if role not in {"write", "readwrite", "address"} else role
        expr = "" if self.pointers_only else _expr_text(cur)
        if not self.pointers_only and kind == "read":
            if vid in ctx.loop_unknown:
                expr = "after loop/switch boundary; reaching writes unknown | " + expr
            elif vid in ctx.definitions:
                sites = [f"{line}:{col}" if line else "unknown" for _, line, col, _ in ctx.definitions[vid]]
                expr = "reaching writes: " + ", ".join(sites) + " | " + expr
        self.event(
            vid, name, self.scope(ref), kind, cur, ctx,
            expr=expr,
        )
        return [Src(vid, name, "address" if kind == "address" else "value")]

    def visit_member(self, cur: Any, ctx: Ctx, role: str) -> list[Src]:
        try:
            ref = cur.referenced
        except Exception:
            ref = None
        if ref is not None and ref.kind in ex.CALLABLE_KINDS:
            return []
        base_sources = self._base_sources(cur, ctx)
        vid = self.id_for(ref, ctx) if ref is not None else None
        if vid is None:
            return base_sources
        name = self.decl_name(ref)
        kind = "read" if role not in {"write", "readwrite", "address"} else role
        self.event(
            vid, name, "field", kind, cur, ctx,
            expr="" if self.pointers_only else _expr_text(cur),
        )
        if self._is_arrow(cur):
            for src in base_sources:
                if ctx.pointee(src.var):
                    continue
                self.event(
                    src.var,
                    self.names.get(src.var, src.var),
                    "field",
                    "unresolved",
                    cur,
                    ctx,
                    expr="pointee through ->",
                    confidence=0.5,
                )
        return [Src(vid, name, "field")]

    def visit_assignment(self, cur: Any, ctx: Ctx, op: str) -> list[Src]:
        try:
            children = list(cur.get_children())
        except Exception:
            children = []
        if len(children) < 2:
            return self.visit_children(cur, ctx)
        lhs, rhs = children[0], children[1]
        rhs_sources = self.visit(rhs, ctx, "read")
        mode = "write" if op == "=" else "readwrite"
        lhs_src = self.lvalue(lhs, ctx, mode, "" if self.pointers_only else _expr_text(rhs))
        if lhs_src is None:
            return rhs_sources
        if lhs.kind != ARRAY_SUBSCRIPT_EXPR:
            stored = self.pointer_alias(ctx, rhs_sources) if op == "=" else []
            ctx.define(lhs_src.var, stored, cur)
        else:
            parts = list(lhs.get_children())
            index = _expr_text(parts[1]) if len(parts) == 2 else ""
            if index.isdecimal():
                key = f"slot:{lhs_src.var}:{index}"
                for source in rhs_sources:
                    self.flow(source, key, f"{lhs_src.name}[{index}]", "element_write", cur, ctx, 0.7)
        if rhs_sources:
            for src in rhs_sources:
                if src.var.startswith("r:"):
                    kind = "call_result"
                elif src.tag == "address":
                    kind = "address"
                elif lhs_src.tag == "field":
                    kind = "field"
                else:
                    kind = "assign"
                self.flow(src, lhs_src.var, lhs_src.name, kind, cur, ctx)
        elif not self.pointers_only:
            expr_id = f"expr:{_norm(_file(cur))}:{_line(cur)}:{_col(cur)}:assign"
            self.flow(
                Src(expr_id, f"literal/expr {_expr_text(rhs)}", "value", 0.6),
                lhs_src.var, lhs_src.name, "assign", cur, ctx, 0.6,
            )
        return [lhs_src]

    def visit_unary(self, cur: Any, ctx: Ctx) -> list[Src]:
        op = _operator_text(cur)
        try:
            children = list(cur.get_children())
        except Exception:
            children = []
        if op == "&" and children:
            lhs = self.lvalue(children[0], ctx, "address")
            return (
                [Src(lhs.var, lhs.name, "address", 0.8)]
                if lhs is not None
                else self.visit(children[0], ctx, "read")
            )
        if op == "*" and children:
            sources = self.visit(children[0], ctx, "read")
            for src in sources:
                dest = ctx.pointee(src.var)
                if dest:
                    self.event(dest.var, dest.name, "global" if dest.var.startswith("g:") else "local",
                               "read", cur, ctx, expr="" if self.pointers_only else _expr_text(cur), confidence=0.8)
                    return [Src(dest.var, dest.name, "value", 0.8)]
                self.event(
                    src.var,
                    self.names.get(src.var, src.var),
                    "local",
                    "unresolved",
                    cur,
                    ctx,
                    expr="*p pointee unknown",
                    confidence=0.5,
                )
            return []
        if op in INCDEC_OPS and children:
            lhs = self.lvalue(children[0], ctx, "readwrite")
            if lhs:
                ctx.define(lhs.var, [], cur)
            return [Src(lhs.var, lhs.name, "value")] if lhs is not None else []
        return self.visit_children(cur, ctx)

    def visit_call(self, cur: Any, ctx: Ctx) -> list[Src]:
        site = self.indirect.get(cur.hash) if self.indirect else None
        if site is not None and not site.get("roots"):
            callee = next(iter(cur.get_children()), None)
            while callee and callee.kind in (UNEXPOSED_EXPR, PAREN_EXPR, _kind("UNARY_OPERATOR")):
                callee = next(iter(callee.get_children()), None)
            roots = []
            if callee:
                for src in self.visit(callee, ctx):
                    defs = ctx.definitions.get(src.var)
                    if callee.kind == ARRAY_SUBSCRIPT_EXPR:
                        parts = list(callee.get_children())
                        index = _expr_text(parts[1]) if len(parts) == 2 else ""
                        key = f"slot:{src.var}:{index}" if index.isdecimal() else src.var
                        roots.append((key, "", 0, 0))
                    elif defs:
                        for path, line, col, values in defs:
                            roots.extend((v.var, path, line, col) for v in values)
                    else:
                        roots.append((src.var, "", 0, 0))
                    if site["ref_name"] == "?":
                        site["ref_name"] = src.name
            site["roots"] = roots
        try:
            ref = cur.referenced
        except Exception:
            ref = None
        target = None
        if ref is not None:
            try:
                target = ref.get_definition() or ref
            except Exception:
                target = ref
        if target is not None and target.kind not in ex.CALLABLE_KINDS:
            target = None
        callee_id = ex._nid(target) if target is not None else ""
        callee_q = ex._qualified(target) if target is not None else ""
        params: list[Any] = []
        if target is not None and callee_id:
            try:
                params = list(target.get_arguments())
            except Exception:
                params = []
        try:
            args = list(cur.get_arguments())
        except Exception:
            args = []
        copy = (target is not None and len(args) == 3 and len(params) == 3
                and target.spelling in {"memcpy", "memmove"}
                and not target.is_definition() and not ex._included(_file(target))
                and target.result_type.get_canonical().kind == ex.ci.TypeKind.POINTER
                and all(p.type.get_canonical().kind == ex.ci.TypeKind.POINTER for p in params[:2]))
        # Template bodies own the dependent parameter; a concrete call refers
        # to a specialization with a different USR. Bridge only callable values.
        template_id = None
        if args and len(args) == len(params) and target and target.kind in (
                _kind("FUNCTION_DECL"), _kind("CXX_METHOD")):
            if callee_id not in self.specializations:
                template = ex.ci.conf.lib.clang_getSpecializedCursorTemplate(target)
                self.specializations[callee_id] = (
                    ex._nid(template) if template and template.kind == _kind("FUNCTION_TEMPLATE")
                    and ex._included(_file(template)) else None)
            template_id = self.specializations[callee_id]
        objects = []
        for idx, arg in enumerate(args):
            sources = self.visit(arg, ctx, "read")
            if template_id and idx < len(params):
                from .call_details import argument_targets

                values = [s for s in sources if s.tag == "function"]
                if not values and arg.type.get_canonical().kind == ex.ci.TypeKind.RECORD:
                    values = [Src("fn:" + key, name, "function")
                              for key, name in argument_targets(arg)]
                for value in values:
                    self.flow(value, f"p:{template_id}#{idx}", self.decl_name(params[idx]),
                              "callable_argument", cur, ctx, 0.6)
            if not copy:
                for source in sources:
                    if source.tag == "address":
                        ctx.definitions.pop(source.var, None)
            if copy and idx < 2:
                obj = None
                if len(sources) == 1:
                    src = sources[0]
                    obj = src if src.tag == "address" else ctx.pointee(src.var)
                    base = arg
                    while base.kind in (PAREN_EXPR, UNEXPOSED_EXPR):
                        inner = next(iter(base.get_children()), None)
                        if not inner:
                            break
                        base = inner
                    if base.type.get_canonical().kind == ex.ci.TypeKind.CONSTANTARRAY:
                        obj = src
                    if obj:
                        self.event(obj.var, obj.name, "global" if obj.var.startswith("g:") else "local",
                                   "write" if idx == 0 else "read", cur, ctx,
                                   expr=target.spelling, confidence=0.7)
                    else:
                        self.event(src.var, src.name, "pointer", "unresolved", cur, ctx,
                                   expr="memory copy pointee unknown", confidence=0.5)
                objects.append(obj)
            if idx >= len(params):
                continue
            pid = f"p:{callee_id}#{idx}"
            pname = self.decl_name(params[idx]) or getattr(params[idx], "spelling", "") or f"arg{idx}"
            self.names[pid] = pname
            self.event(
                pid, pname, "parameter", "arg", cur, ctx,
                expr="" if self.pointers_only else _expr_text(arg),
                confidence=0.65,
            )
            if sources:
                for src in sources:
                    self.flow(src, pid, pname, "arg", cur, ctx, 0.65)
            elif not self.pointers_only:
                expr_id = f"expr:{_norm(_file(cur))}:{_line(cur)}:{_col(cur)}:{idx}"
                self.flow(
                    Src(expr_id, f"literal/expr {_expr_text(arg)}", "value", 0.6),
                    pid,
                    pname,
                    "arg",
                    cur,
                    ctx,
                    0.6,
                )
        if copy and all(objects):
            dest, source = objects
            self.flow(source, dest.var, dest.name, "memory_copy", cur, ctx, 0.7)
            ctx.define(dest.var, [Src(source.var, source.name)], cur)
        if target is not None and callee_id and not _void_result(target):
            ret_id = "r:" + callee_id
            self.names[ret_id] = f"<return of {callee_q or callee_id}>"
            return [Src(ret_id, self.names[ret_id], "return", 0.8)]
        return []

    def run(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        self.visit(self.tu.cursor, Ctx())
        return self.events, self.flows


def extract_callable_flows(
    tu: Any, tu_path: str, project: str, excludes: list[str] | None = None, calls=(),
) -> list[dict[str, Any]]:
    """Return the pointer-only flow evidence needed to resolve indirect callable targets.

    Standard mode keeps only paths that lead to indirect call sites or start
    at callable values. General variable dataflow is not part of the index.
    """
    extractor = DataflowExtractor(tu, tu_path, project, list(excludes or []))
    extractor.indirect = {r.pop("cursor_hash"): r for r in calls if "cursor_hash" in r}
    extractor.pointers_only = True
    _events, flows = extractor.run()
    # Preserve the paths to indirect calls and from callable values.
    # Keep cross-unit forwarding between parameters, returns and globals.
    incoming, outgoing = {}, {}
    for edge in flows:
        src, dst = edge["src"], edge["dst"]
        if not src.startswith("expr:"):
            incoming.setdefault(dst, []).append(src)
            outgoing.setdefault(src, []).append(dst)

    def reach(graph, seeds):
        seen = set(seeds)
        todo = list(seen)
        while todo:
            for neighbor in graph.get(todo.pop(), ()):
                if neighbor not in seen:
                    seen.add(neighbor)
                    todo.append(neighbor)
        return seen

    targets = reach(incoming, (root[0] for r in calls for root in r.get("roots", ())))
    sources = reach(outgoing, (v for v in outgoing if v.startswith("fn:")))
    boundary = ("g:", "p:", "r:", "f:")
    through = reach(outgoing, (v for v in outgoing if v.startswith(boundary)))
    exits = reach(incoming, (v for v in incoming if v.startswith(boundary)))
    return [e for e in flows if not e["src"].startswith("expr:") and
            (e["src"] in sources or e["dst"] in targets or
             (e["src"] in through and e["dst"] in exits))]
