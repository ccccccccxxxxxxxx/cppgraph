"""Common CLI/MCP report options. Values are optional unless supplied by a caller."""

DISPLAY = {
    "detail": (["summary", "normal", "full"], "Output detail"),
    "max_chars": (int, "Character budget (minimum 256)"),
}
PAGED = {**DISPLAY, "cursor": (int, "Next record offset from a previous page")}
RELATED = {"include_diagnostics": (bool, "Include related translation unit diagnostics")}
RELATIONS = {
    **DISPLAY, **RELATED,
    "relation": (["default", "direct", "virtual", "registered", "indirect", "candidate", "all"],
                 "Filter by indexed relation. Virtual selects calls to virtual methods"),
    "include_candidates": (bool, "Add possible indirect targets separately at the root"),
}
OPTIONS = {
    "callers": RELATIONS,
    "callees": RELATIONS,
    "status": DISPLAY,
    "node": {**RELATED, "max_chars": DISPLAY["max_chars"]},
    "call_tree": {**RELATED, "max_chars": DISPLAY["max_chars"]},
    "dataflow": {
        **PAGED, **RELATED,
        "access": (["all", "read", "write", "init", "address"], "Filter events (readwrite counts for both)"),
        "scope": (["local", "parameter", "global", "field", "array", "return", "pointer"], "Filter by variable scope"),
        "direction": (["both", "upstream", "downstream"], "Direction for a variable trace"),
        "shared": (bool, "Find globals or fields accessed in multiple functions"),
        "group_by": (["none", "function", "file", "variable"], "Group access events"),
    },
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
