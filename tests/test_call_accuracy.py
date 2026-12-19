"""Labeled positive and negative cases for static relations, not runtime frequencies."""
import json
import re

from cppgraph.indexer import index_project
from cppgraph.query import Query


SOURCES = {
    "dispatch.cpp": """struct I {
 virtual int send(int) = 0;
 virtual int send(double) = 0;
 virtual int send(int) const = 0;
};
struct Impl: I {
 int send(int) override {return 1;}
 int send(double) override {return 2;}
 int send(int) const override {return 3;}
};
int via_int(I& b){return b.send(1);}
int via_double(I& b){return b.send(1.5);}
int via_const(const I& b){return b.send(2);}
""",
    "templates.cpp": """template<class F> void apply(F f){f();}
template<class F> void other(F f){f();}
void log_one(){}
void log_two(){}
void skip(){}
void use(){apply(log_one);apply(log_two);other(skip);}
""",
    "ptr.c": """typedef void (*Fn)(void);
void one(void){}
void two(void){}
void unused(void){}
void invoke(Fn cb){cb();}
void alt(Fn cb){cb();}
void setup(int b){invoke(one);invoke(two);alt(unused);}
""",
}


def score(root):
    commands = []
    for name, code in SOURCES.items():
        (root / name).write_text(code)
        flags = ["g++", "-std=c++17"] if name.endswith(".cpp") else ["gcc", "-std=c11"]
        commands.append(dict(file=name, arguments=[*flags, "-c", name], directory=str(root)))
    (root / "compile_commands.json").write_text(json.dumps(commands))
    result = index_project(str(root), jobs=1, quiet=True, mode="standard")
    assert result["success"] == 3, result
    q = Query(result["db"])
    try:
        measures = {}
        for cls in ("virtual", "template", "pointer"):
            expected, actual = set(), set()
            if cls == "virtual":
                methods = sorted(q.store.resolve("Impl::send"), key=lambda n: n["line"])
                assert len(methods) == 3
                for method, caller in zip(methods, ("via_int", "via_double", "via_const")):
                    expected.add((method["line"], caller))
                    levels = q.store.bfs([method["id"]], relation="virtual")
                    actual.update((method["line"], row["node"]["name"]) for row in levels[0])
            else:
                truth = ({"apply": {"log_one", "log_two"}, "other": {"skip"}} if cls == "template"
                         else {"invoke": {"one", "two"}, "alt": {"unused"}})
                for caller, targets in truth.items():
                    expected.update((caller, target) for target in targets)
                    selector = caller
                    if cls == "template":
                        template = next(n for n in q.store.resolve(caller) if n["kind"] == "function_template")
                        selector = "id:" + template["id"]
                    text = q.callees(selector, relation="candidate", detail="full")
                    actual.update((caller, n) for n in re.findall(r"candidate (\w+) \[", text))
                    assert "[direct]" not in q.callees(selector, relation="direct")
            measures[cls] = (len(expected & actual), len(actual - expected), len(expected - actual))
        return measures
    finally:
        q.close()


def test_labeled_call_sets(tmp_path):
    assert score(tmp_path) == {kind: (3, 0, 0) for kind in ("virtual", "template", "pointer")}
