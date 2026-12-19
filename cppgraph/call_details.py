"""Evidence for unresolved C++ expressions. Never creates a direct call edge."""
from __future__ import annotations

from itertools import islice

from . import extract as ex


def _tokens(cursor):
    # Tokenizing a macro with endpoints in different buffers can span a header.
    extent = cursor.extent
    start, end = extent.start, extent.end
    if not (0 < end.offset - start.offset <= 2048 and start.file and end.file
            and start.file.name == end.file.name):
        return []
    return [t.spelling for t in islice(cursor.get_tokens(), 96)]


def _member(member):
    tokens = _tokens(member)
    # Clang can return tokens from the rest of a macro definition as well.
    # Stop at the first expression boundary outside nested arguments.
    nesting = 0
    for i, token in enumerate(tokens):
        if token in ("(", "["):
            nesting += 1
        elif token in (")", "]") and nesting:
            nesting -= 1
        elif not nesting and token in (";", "{", "}", ")", "]"):
            tokens = tokens[:i]
            break
    receiver = next(iter(member.get_children()), None)
    name = member.spelling or ""
    # Strip any explicit template arguments after the last member name.
    depth = 0
    split = -1
    for i in range(len(tokens) - 1, -1, -1):
        token = tokens[i]
        if token in (">", ">>"):
            depth += len(token)
        elif token == "<" and depth:
            depth -= 1
        elif not depth and token in (".", "->", "::"):
            split = i
            break
    if split >= 0:
        tail = tokens[split + 1:]
        if tail and tail[0] == "template":
            tail = tail[1:]
        if not name and tail and tail[0].isidentifier():
            name = tail[0]
    context = {}
    if receiver:
        context["receiver"] = (" ".join(tokens[:split]) if split >= 0 else receiver.spelling)[:200]
        context["receiver_type"] = (receiver.type.spelling or context["receiver"])[:200]
    return name, context


def _candidate(decl):
    loc = decl.location
    return {"name": ex._qualified(decl) or decl.spelling,
            "signature": ex._signature(decl),
            "file": ex.source_path(loc.file.name) if loc.file else "",
            "line": loc.line, "col": loc.column}


def _callable(ref, info):
    """Track the declared object, leaving actual target selection to dataflow."""
    k = ex.ci.CursorKind
    info["object_type"] = ref.type.spelling[:200]
    if ref.kind == k.VAR_DECL:
        for child in ref.get_children():
            if child.kind == k.LAMBDA_EXPR and child.location.file:
                return "lambda", [("fn:" + ex._nid(child), ex.source_path(child.location.file.name),
                                    child.location.line, child.location.column)]
    typ = ref.type.get_canonical()
    if typ.kind in (ex.ci.TypeKind.LVALUEREFERENCE, ex.ci.TypeKind.RVALUEREFERENCE):
        typ = typ.get_pointee()
    if typ.kind == ex.ci.TypeKind.RECORD and (decl := typ.get_declaration()):
        operators = [c for c in decl.get_children()
                     if c.kind in ex.CALLABLE_KINDS and c.spelling == "operator()"]
        if operators:
            return "functor", [("fn:" + ex._nid(c), ex.source_path(c.location.file.name),
                                 c.location.line, c.location.column)
                                for c in operators if c.location.file and ex._included(c.location.file.name)]
    return ("callable_parameter" if ref.kind == k.PARM_DECL else "dependent_callable"), []


def argument_targets(arg):
    """Look through a value-preserving wrapper, never through a factory call."""
    k = ex.ci.CursorKind
    while arg:
        if arg.kind == k.LAMBDA_EXPR:
            yield ex._nid(arg), "<lambda>"
            return
        if arg.kind == k.DECL_REF_EXPR:
            ref = arg.referenced
            if ref and ref.kind in (k.VAR_DECL, k.PARM_DECL):
                _, roots = _callable(ref, {})
                for ident, _, _, _ in roots:
                    yield ident[3:], ref.spelling
            return
        if arg.kind == k.CALL_EXPR:
            ctor = arg.referenced
            if not ctor or ctor.kind != k.CONSTRUCTOR:
                return
            if not (ctor.is_copy_constructor() or ctor.is_move_constructor()):
                return
        elif arg.kind not in (k.PAREN_EXPR, k.UNEXPOSED_EXPR):
            return
        arg = next(iter(arg.get_children()), None)


def enrich(call, ref, row):
    """Only inspect the callee, never an overload or lambda in an argument."""
    k = ex.ci.CursorKind
    if call.kind != k.CALL_EXPR:
        return
    if row["category"] == "indirect":
        row["reason"] = "function_pointer"
        return
    if row["category"] not in ("unknown", "ambiguous"):
        return
    callee = next(iter(call.get_children()), None)
    if not callee:
        return
    info = {}
    overload = ref if ref and ref.kind == k.OVERLOADED_DECL_REF else None
    if callee.kind in (k.MEMBER_REF_EXPR, k.DECL_REF_EXPR):
        child_ref = callee.referenced
        if child_ref and child_ref.kind == k.OVERLOADED_DECL_REF:
            overload = child_ref
    # A dependent qualified-id (T::member) may be a DECL_REF_EXPR
    # rather than a MEMBER_REF_EXPR in a non-member function.
    if callee.kind == k.MEMBER_REF_EXPR or (
            callee.kind == k.DECL_REF_EXPR and not overload and not ref
            and any(c.kind in (k.TYPE_REF, k.TEMPLATE_REF) for c in callee.get_children())):
        name, info = _member(callee)
        if name:
            row["ref_name"] = name[:200]
        if name or callee.kind == k.MEMBER_REF_EXPR:
            row["reason"] = "dependent_member"
    if overload:
        lib = ex.ci.conf.lib
        count = lib.clang_getNumOverloadedDecls(overload)
        info["candidate_count"] = count
        info["candidates"] = [_candidate(lib.clang_getOverloadedDecl(overload, i))
                              for i in range(min(count, 32))]
        row["ref_name"] = overload.spelling or row["ref_name"]
        row["reason"] = "overloaded_reference"
        # Even a single visible declaration may change on instantiation.
        row["category"] = "ambiguous" if count else "unknown"
    elif ref and ref.kind in (k.VAR_DECL, k.PARM_DECL, k.FIELD_DECL) and callee.kind in (
            k.DECL_REF_EXPR, k.MEMBER_REF_EXPR):
        row["reason"], row["roots"] = _callable(ref, info)
        row["category"] = "indirect"
    if info or row.get("reason"):
        info["argument_types"] = [a.type.spelling[:100] for a in call.get_arguments()]
        row["details"] = info
