"""MCP inputSchema must stay inside the JSON Schema subset PTC can render."""

from cppgraph.mcp_server import TOOLS


# The DeepSeek Harness PTC jsonSchemaToTs renderer accepts this subset only;
# one unsupported keyword makes the entire tool argument type fall back to
# `unknown`. Keep it in sync if the renderer gains new supported keywords.
_PTC_SUBSET = {
    "type", "oneOf", "properties", "required", "additionalProperties",
    "items", "enum", "const", "description", "title", "default", "examples",
}


def _schema_nodes(node):
    yield node
    for child in (node.get("properties") or {}).values():
        yield from _schema_nodes(child)
    if isinstance(node.get("items"), dict):
        yield from _schema_nodes(node["items"])
    for child in node.get("oneOf", []):
        yield from _schema_nodes(child)


def test_input_schemas_stay_in_ptc_json_schema_subset():
    for tool in TOOLS:
        for node in _schema_nodes(tool["inputSchema"]):
            extra = set(node) - _PTC_SUBSET
            assert not extra, (tool["name"], sorted(extra))


def test_numeric_bounds_move_to_descriptions():
    by_name = {tool["name"]: tool for tool in TOOLS}
    diagnostics = by_name["cppgraph_diagnostics"]["inputSchema"]["properties"]
    assert "minimum 1" in diagnostics["limit"]["description"]
    assert "maximum 1000" in diagnostics["limit"]["description"]
    assert diagnostics["limit"]["default"] == 50

    node = by_name["cppgraph_node"]["inputSchema"]["properties"]
    assert "minimum 1" in node["start"]["description"]
    change = by_name["cppgraph_change_impact"]["inputSchema"]
    assert change["required"] == ["diff"]
    assert "enum" in by_name["cppgraph_diagnostics"]["inputSchema"]["properties"]["severity"]


def test_no_numeric_bound_keywords_remain():
    for tool in TOOLS:
        for node in _schema_nodes(tool["inputSchema"]):
            assert "minimum" not in node and "maximum" not in node, tool["name"]
