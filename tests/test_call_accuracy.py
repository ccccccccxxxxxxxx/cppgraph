"""Labeled positive and negative cases for static relations, not runtime frequencies."""
import json

from cppgraph.indexer import index_project
from cppgraph.query import Query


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
