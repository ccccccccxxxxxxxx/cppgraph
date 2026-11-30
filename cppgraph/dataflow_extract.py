from __future__ import annotations

import os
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


@dataclass
class Src:
    var: str
    name: str = ""
    tag: str = "value"
    confidence: float = 1.0


def _file(cur: Any) -> str | None:
    try:
        return cur.location.file.name if cur.location.file else None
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
        tokens = [t.spelling for t in list(cur.get_tokens())[:24]]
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
        for token in list(cur.get_tokens())[:64]:
            if token.spelling in ASSIGN_OPS or token.spelling in INCDEC_OPS:
                return token.spelling
            if token.spelling in {"&", "*"}:
                return token.spelling
    except Exception:
        pass
    return ""


def _is_unevaluated(cur: Any) -> bool:
    if cur.kind not in {UNEXPOSED_EXPR, _kind("UNARY_OPERATOR")}:
        return False
    try:
        tokens = list(cur.get_tokens())[:4]
    except Exception:
        return False
    return bool(tokens and tokens[0].spelling in UNEVAL_PREFIXES)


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
        self.events: list[dict[str, Any]] = []
        self.flows: list[dict[str, Any]] = []
        self.event_keys: set[tuple[Any, ...]] = set()
        self.flow_keys: set[tuple[Any, ...]] = set()
        self.names: dict[str, str] = {}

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
                "name": name,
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
                self.visit_children(cur, ctx)
                if self._is_arrow(cur):
                    for src in self._base_sources(cur, ctx):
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
            for src in self.visit_children(cur, ctx):
                self.event(
                    src.var,
                    self.names.get(src.var, src.var),
                    "local",
                    "unresolved",
                    cur,
                    ctx,
                    expr="array element identity unknown",
                    confidence=0.5,
                )
            return None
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

    def _is_arrow(self, cur: Any) -> bool:
        try:
            return any(t.spelling == "->" for t in list(cur.get_tokens())[:8])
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

    # ------------------------------------------------------------------ visitor
    def visit(self, cur: Any, ctx: Ctx, role: str = "read") -> list[Src]:
        path = _file(cur)
        if path is not None and not ex._included(path):
            return []
        if _is_unevaluated(cur):
            return []
        kind = cur.kind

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
            sources = self.visit_children(cur, ctx)
            for src in sources:
                self.event(
                    src.var,
                    self.names.get(src.var, src.var),
                    "local",
                    "unresolved",
                    cur,
                    ctx,
                    expr="array element identity unknown",
                    confidence=0.5,
                )
            return sources

        if kind == _kind("INIT_LIST_EXPR"):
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
            expr=_expr_text(cur),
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
            child_sources = self.visit(child, ctx, "read")
            sources.extend(child_sources)
            self.event(
                vid, name, scope, "init", cur, ctx,
                expr=_expr_text(child),
            )
            if child_sources:
                for src in child_sources:
                    kind = "address" if src.tag == "address" else (
                        "call_result" if src.var.startswith("r:") else "init"
                    )
                    self.flow(src, vid, name, kind, cur, ctx)
            else:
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
        self.event(vid, name, "field", "declare", cur, ctx, is_def=1, expr=_expr_text(cur))
        return []

    def visit_ref(self, cur: Any, ctx: Ctx, role: str) -> list[Src]:
        try:
            ref = cur.referenced
        except Exception:
            ref = None
        vid = self.id_for(ref, ctx) if ref is not None else None
        if ref is None or vid is None:
            return []
        name = self.decl_name(ref)
        kind = "read" if role not in {"write", "readwrite", "address"} else role
        self.event(
            vid, name, self.scope(ref), kind, cur, ctx,
            expr=_expr_text(cur),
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
            expr=_expr_text(cur),
        )
        if self._is_arrow(cur):
            for src in base_sources:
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
        return [Src(vid, name, "field")] + base_sources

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
        lhs_src = self.lvalue(lhs, ctx, mode, _expr_text(rhs))
        if lhs_src is None:
            return rhs_sources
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
        else:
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
            return [Src(lhs.var, lhs.name, "value")] if lhs is not None else []
        return self.visit_children(cur, ctx)

    def visit_call(self, cur: Any, ctx: Ctx) -> list[Src]:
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
        for idx, arg in enumerate(args):
            sources = self.visit(arg, ctx, "read")
            if idx >= len(params):
                continue
            pid = f"p:{callee_id}#{idx}"
            pname = self.decl_name(params[idx]) or getattr(params[idx], "spelling", "") or f"arg{idx}"
            self.names[pid] = pname
            self.event(
                pid, pname, "parameter", "arg", cur, ctx,
                expr=_expr_text(arg),
                confidence=0.65,
            )
            if sources:
                for src in sources:
                    self.flow(src, pid, pname, "arg", cur, ctx, 0.65)
            else:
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
        if target is not None and callee_id and not _void_result(target):
            ret_id = "r:" + callee_id
            self.names[ret_id] = f"<return of {callee_q or callee_id}>"
            return [Src(ret_id, self.names[ret_id], "return", 0.8)]
        return []

    def run(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        self.visit(self.tu.cursor, Ctx())
        return self.events, self.flows


def extract_dataflow(
    tu: Any, tu_path: str, project: str, excludes: list[str] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return DataflowExtractor(tu, tu_path, project, list(excludes or [])).run()
