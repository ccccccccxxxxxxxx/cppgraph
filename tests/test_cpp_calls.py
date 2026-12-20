"""Dependent C++ calls, candidate evidence and source identity regression tests."""
import json
import os
from contextlib import contextmanager

import pytest

from cppgraph.indexer import index_project
from cppgraph.mcp_server import TOOLS, call_tool
from cppgraph.query import Query


@contextmanager
def indexed(root, sources, mode="standard"):
    entries = []
    for file, source in sources.items():
        path = root / file
        path.parent.mkdir(exist_ok=True)
        path.write_text(source, encoding="utf8")
        if path.suffix == ".cpp":
            entries.append(dict(file=file, directory=str(root), arguments=[
                "clang++", "-std=c++17", "-fno-delayed-template-parsing", "-c", file]))
    (root / "compile_commands.json").write_text(json.dumps(entries))
    result = index_project(str(root), jobs=1, quiet=True, mode=mode)
    assert not result["partial"] and not result["failed"], result
    query = Query(result["db"])
    try:
        yield query
    finally:
        query.close()


def test_overload_sets_and_callee_only(tmp_path):
    source = """int adapt(int); int adapt(double);
void single(int);
template<class T> void send(T v) {
  adapt(v);
  single(v);
  v.take(adapt(v));
}
"""
    with indexed(tmp_path, {"first.cpp": source}) as q:
        rows = list(q.store.con.execute(
            "select ref_name,details from unresolved_calls where category='ambiguous' order by line"))
        assert [r[0] for r in rows] == ["adapt", "single", "adapt"]
        assert [json.loads(r[1])["candidate_count"] for r in rows] == [2, 1, 2]
        text = call_tool(q, "cppgraph_unresolved",
                         dict(reason="overloaded_reference", detail="full"))
        assert "adapt(int)" in text and "adapt(double)" in text and "first.cpp:1:" in text
        assert "1 visible overload(s), target unresolved" in text
        assert "take" in q.unresolved(reason="dependent_member")
        assert "adapt" not in q.callees("send")
        assert "single" not in q.callees("send")


def test_members_preserve_receiver_and_nested_names(tmp_path):
    source = """template<class X, class Y> struct Pair;
template<class T> void test(T& v, T* p) {
  v.reserve(7);
  p->template make<2>(1);
  v.child().send();
  T::make_default();
  Pair<T, int>::convert(v);
}
"""
    with indexed(tmp_path, {"second.cpp": source}) as q:
        rows = dict(q.store.con.execute(
            "select ref_name,details from unresolved_calls where reason='dependent_member'"))
        assert {"reserve", "make", "send", "child", "make_default", "convert"} <= set(rows)
        assert json.loads(rows["reserve"])["receiver"] == "v"
        assert json.loads(rows["make"])["argument_types"] == ["int"]
        assert "receiver: v (T)" in q.unresolved(reason="dependent_member")
        assert "[unknown] dependent_member" in q.unresolved(group_by="reason")


def test_dependent_objects_and_template_bindings(tmp_path):
    source = """struct Task {int operator()(int v) const {return v;}};
int process(int v) { return v+1; }
template<class F> int run(F fn,int v){return fn(v);}
template<class T> int local(T v) {
 auto increment=[](T x){return x+1;};
 Task job;
 return increment(v)+job(v);
}
int start(){
 Task job;
 auto action=[](int v){return v;};
 return run(process,1)+run(job,2)+run(action,3);
}
"""
    with indexed(tmp_path, {"callback.cpp": source}) as q:
        result = q.unresolved(reason="callable_parameter")
        for label in ("candidate process", "candidate Task::operator()", "candidate <lambda@"):
            assert label in result
        assert "callable type: F" in result
        assert "Task::operator()" in q.unresolved(reason="functor")
        assert "candidate <lambda@" in q.unresolved(reason="lambda")
        assert "process" not in q.callees("run", relation="direct")
        assert "candidate caller run" in q.callers("process", relation="candidate")


def test_group_locations_preserves_tu_records(tmp_path):
    header = """template<class T> void apply(T& obj) {
 obj.start();
 obj.stop();
}
"""
    with indexed(tmp_path, {"lib/api.h": header, "a.cpp": '#include "lib/api.h"',
                            "b.cpp": '#include "./lib/api.h"'}) as q:
        report = call_tool(q, "cppgraph_unresolved", dict(
            reason="dependent_member", group_by="location", limit=1))
        assert "2 locations" in report and "2 records, 2 TUs" in report
        assert "Next cursor: 1" in report and "start" in report
        assert "stop" in q.unresolved(group_by="location", cursor=1)
        assert "2 matching" in q.unresolved(tu="a.cpp", file="lib/api.h")
        for (path,) in q.store.con.execute(
                "SELECT DISTINCT f.value FROM symbol_refs r JOIN text_ids f ON f.id=r.file_id"):
            assert not path or os.path.normpath(path) == path
        for table in ("unresolved_calls", "nodes", "edges"):
            for (path,) in q.store.con.execute(f"select distinct file from {table}"):
                assert not path or os.path.normpath(path) == path


def test_large_results_use_default_budget():
    class Many:
        def implementations(self, symbol):
            return "derived\n" * 2200
    opts = {"symbol": "Base"}
    result = call_tool(Many(), "cppgraph_implementations", opts)
    assert len(result) <= 12000 and "truncated" in result
    assert len(call_tool(Many(), "cppgraph_implementations", dict(opts,max_chars=20000))) > 12000
    assert all(t["inputSchema"]["properties"]["max_chars"]["default"] == 12000 for t in TOOLS)
