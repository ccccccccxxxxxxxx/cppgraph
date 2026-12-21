"""Callers/callees report call-site counts and offer all-site drill-down."""

from cppgraph.mcp_server import call_tool
from test_reports import build


SOURCE = """
void target(void) {}
void heavy(void) {
    target(); target();
    target();
    target();
}
void light(void) { target(); }
void unused(void) {}
"""


def test_callers_counts_call_sites_and_previews_three(tmp_path):
    with build(tmp_path, {"a.c": SOURCE}) as q:
        text = q.callers("target")
        assert "[depth 1] 2 symbol(s), 5 call site(s)" in text
        assert "heavy [function]" in text and "4 call site(s)" in text
        assert "light [function]" in text and "1 call site(s)" in text
        assert text.count("via call at") == 4  # three from heavy + one from light
        assert "1 more call site(s) not shown" in text
        assert "--site-limit 0" in text

        heavy = q.callers("target", caller="heavy", site_limit=0)
        assert heavy.count("via call at") == 4
        assert "more call site(s) not shown" not in heavy
        assert "[depth 1] 1 symbol(s), 4 call site(s)" in heavy

        summary = q.callers("target", detail="summary")
        assert "via call at" not in summary
        assert "5 call site(s)" in summary
        assert "2 symbol(s)" in summary

        missing = q.callers("target", caller="does_not_exist")
        assert "No caller matches" in missing


def test_callees_and_node_use_the_same_counts_and_preview(tmp_path):
    with build(tmp_path, {"a.c": SOURCE}) as q:
        text = q.callees("heavy")
        assert "[depth 1] 1 symbol(s), 4 call site(s)" in text
        assert text.count("via call at") == 3
        assert "1 more call site(s) not shown" in text

        full = q.callees("heavy", callee="target", site_limit=0)
        assert full.count("via call at") == 4
        assert "more call site(s) not shown" not in full

        node = q.node("target")
        assert "callers: 2 symbol(s), 5 call site(s)" in node
        assert "4 call site(s)" in node
        assert "1 more call site(s) not shown" in node


def test_mcp_callers_options_reach_call_site_drilldown(tmp_path):
    with build(tmp_path, {"a.c": SOURCE}) as q:
        text = call_tool(q, "cppgraph_callers", {
            "symbol": "target", "caller": "heavy", "site_limit": 0,
        })
        assert text.count("via call at") == 4


def test_depth_two_and_limit_keep_full_site_counts(tmp_path):
    source = """
void leaf(void) {}
void middle(void) { leaf(); leaf(); }
void top(void) { middle(); }
"""
    with build(tmp_path, {"a.c": source}) as q:
        text = q.callers("leaf", depth=2)
        assert "[depth 1] 1 symbol(s), 2 call site(s)" in text
        assert "[depth 2] 1 symbol(s), 1 call site(s)" in text
        assert "middle [function]" in text and "2 call site(s)" in text

    two = tmp_path / "two"
    two.mkdir()
    with build(two, {"a.c": SOURCE}) as q:
        text = q.callers("target", limit=1)
        assert "[depth 1] 2 symbol(s), 5 call site(s)" in text
        assert "1 more symbol(s) not shown" in text
        assert "--caller" in text
