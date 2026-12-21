"""Common CLI/MCP report options. Values are optional unless supplied by a caller."""

DISPLAY = {
    "detail": (["summary", "normal", "full"], "Output detail"),
    "max_chars": (int, "Character budget (minimum 256)"),
}
PAGED = {**DISPLAY, "cursor": (int, "Next record offset from a previous page")}
RELATED = {"include_diagnostics": (bool, "Include related translation unit diagnostics")}
RELATIONS = {
    **DISPLAY, **RELATED,
    "relation": (["default", "direct", "virtual", "registered", "indirect", "all"],
                 "Filter by indexed relation. Virtual selects calls to virtual methods"),
    "site_limit": (int, "Call sites shown per symbol (default 3, 0 = all)"),
}
OPTIONS = {
    "callers": {**RELATIONS, "caller": (str, "Drill down to one caller: qualified name or id:<USR>")},
    "callees": {**RELATIONS, "callee": (str, "Drill down to one callee: qualified name or id:<USR>")},
    "status": DISPLAY,
    "node": {**RELATED, "max_chars": DISPLAY["max_chars"]},
    "call_tree": {**RELATED, "max_chars": DISPLAY["max_chars"]},
    "references": {
        **PAGED,
    },
    "ast": {"max_chars": DISPLAY["max_chars"]},
    "declarations": {"max_chars": DISPLAY["max_chars"]},
    "type_definition": {"max_chars": DISPLAY["max_chars"]},
    "type_hierarchy": {"max_chars": DISPLAY["max_chars"]},
    "unresolved": {
        "category": (["external", "builtin", "indirect", "ambiguous", "unknown"], "Filter by call classification"),
        **PAGED, **RELATED,
        "reason": (["dependent_member", "overloaded_reference", "callable_parameter", "lambda",
                    "functor", "dependent_callable", "function_pointer", "unclassified"],
                   "Filter calls by AST evidence"),
        "group_by": (["evidence", "none", "category", "function", "file", "declaration", "reason", "location"],
                     "Merge identical evidence across TUs (default), none for raw TU rows, location for call sites"),
        "function": (str, "Restrict to calls from this function"),
    },
    "diagnostics": {
        **PAGED,
        "group_by": (["message", "none", "file", "tu", "severity", "cause", "origin"], "Group repeated diagnostics by location and message by default"),
        "severity": (["note", "warning", "error", "fatal"], "Compiler severity"),
        "origin": (["project", "toolchain", "all"], "Diagnostic origin (default: project)"),
        "function": (str, "All translation units containing the function"),
        "message": (str, "Message substring"),
        "file": (str, "Diagnostic file path or suffix"),
        "tu": (str, "Translation unit path or suffix"),
    },
}


def options(command, values, mcp=False):
    result = {}
    specs = OPTIONS.get(command, {"max_chars": DISPLAY["max_chars"]})
    for name, (kind, _) in specs.items():
        value = values.get(name)
        if value is None and (not mcp or name not in values):
            continue
        if isinstance(kind, list):
            if value not in kind:
                raise ValueError(f"Invalid {name}: {value}")
        elif type(value) is not kind:
            raise ValueError(f"Invalid type for {name}")
        if name == "cursor" and not 0 <= value <= 2**63 - 1:
            raise ValueError("Invalid cursor")
        if name == "max_chars" and value < 256:
            raise ValueError("max_chars must be at least 256")
        result[name] = value
    if mcp and command in OPTIONS:
        result.setdefault("max_chars", 12000)
        if "detail" in OPTIONS[command]:
            result.setdefault("detail", "normal")
    return result
