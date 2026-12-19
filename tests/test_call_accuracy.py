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



def _index_sources(tmp_path, sources):
    """Index a small C/C++ truth-set project in standard mode."""
    root = tmp_path / "accuracy"
    root.mkdir()
    commands = []
    for name, code in sources.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
        if name.endswith((".h", ".hpp")):
            continue
        compiler = ["clang++", "-std=c++17"] if name.endswith(".cpp") else ["clang", "-std=c11"]
        commands.append({
            "directory": str(root),
            "file": name,
            "arguments": [*compiler, "-c", name],
        })
    (root / "compile_commands.json").write_text(json.dumps(commands), encoding="utf-8")
    result = index_project(str(root), jobs=1, quiet=True, mode="standard")
    assert result["success"] == len(commands)
    assert result["partial"] == result["failed"] == 0
    return Query(result["db"], project=str(root))


def test_virtual_override_truth_with_multiple_inheritance(tmp_path):
    q = _index_sources(tmp_path, {"mi.cpp": """struct A {
    virtual ~A() {}
    virtual void f() {}
    void same() {}
};
struct B {
    virtual ~B() {}
    virtual void f() {}
    void same() {}
};
struct C : A, B {
    ~C() override {}
    void f() override {}
    void same() {}
};
void useA(A* p) { p->f(); }
void useB(B* p) { p->f(); }
void direct(C* p) { p->f(); }
"""})
    try:
        def family(symbol):
            nodes = q.store.resolve(symbol)
            assert len(nodes) == 1, symbol
            return {q.store.get_node(i)["qualified"] for i in q.store.family([nodes[0]["id"]])}

        assert family("C::f") == {"A::f", "B::f", "C::f"}
        assert family("C::~C") == {"A::~A", "B::~B", "C::~C"}
        assert family("C::same") == {"C::same"}
        assert family("A::same") == {"A::same"}

        callers = q.callers("C::f", max_chars=4000)
        for name in ("useA", "useB", "direct"):
            assert "- " + name + " " in callers, callers
        assert "runtime target uncertain" in callers
        assert "inferred virtual family" in callers
    finally:
        q.close()


def test_call_argument_registers_all_conditional_candidates(tmp_path):
    q = _index_sources(tmp_path, {
        "callback.h": """typedef void (*Fn)();
void one();
void two();
void three();
void invoke(Fn f);
extern Fn g;
Fn make(void);
""",
        "a.cpp": """#include "callback.h"
void one() {}
void two() {}
void three() {}
void invoke(Fn f) { f(); }
Fn make(void) { return one; }
""",
        "b.cpp": """#include "callback.h"
Fn g = one;
void setup() { g = two; invoke(g); }
Fn table[] = { one, three };
void via_table() { table[1](); }
void via_cond(int b) { invoke(b ? one : two); }
int get_count() { return 1; }
void consume_int(int n) { (void)n; }
void negative() { consume_int(get_count()); }
void via_return() { invoke(make()); }
""",
    })
    try:
        one_reg = q.callers("one", relation="registered")
        two_reg = q.callers("two", relation="registered")
        assert "via_cond" in one_reg and "via_cond" in two_reg
        assert "via_cond" not in q.callers("get_count", relation="registered")

        text = q.unresolved(category="indirect", detail="full")
        blocks = text.split("- [indirect]")[1:]
        invoke_block = next(b for b in blocks if "invoke -> f" in b)
        table_block = next(b for b in blocks if "via_table" in b)
        assert "candidate one" in invoke_block
        assert "candidate two" in invoke_block
        assert "candidate three" in table_block
        assert "candidate one" not in table_block
        assert "candidate two" not in table_block
        assert "candidate get_count" not in text
    finally:
        q.close()


def test_template_specialization_pointer_candidate(tmp_path):
    q = _index_sources(tmp_path, {"tmpl.cpp": """template<class T> void apply(T f) { f(); }
template<> void apply<void(*)(void)>(void(*f)(void)) { f(); }
void one() {}
void two() {}
void use() { apply(one); }
"""})
    try:
        text = q.unresolved(category="indirect", detail="full")
        assert "candidate one" in text
        assert "candidate two" not in text
    finally:
        q.close()
