import json
from contextlib import contextmanager


from cppgraph.indexer import index_project
from cppgraph.mcp_server import call_tool
from cppgraph.query import Query


@contextmanager
def indexed(root, files, mode="standard"):
    project = root / "src"
    project.mkdir(exist_ok=True)
    entries = []
    for name, body in files.items():
        (project / name).write_text(body, encoding="utf8")
        compiler = "clang++" if name.endswith(".cpp") else "clang"
        entries.append(dict(directory=str(project), file=name,
                            arguments=[compiler, "-I", str(root), "-c", name]))
    (project / "compile_commands.json").write_text(json.dumps(entries))
    summary = index_project(str(project), quiet=True, jobs=1, mode=mode)
    assert not summary["failed"] and not summary["partial"], summary
    q = Query(summary["db"], project=str(project))
    try:
        yield q
    finally:
        q.close()


def test_declaration_origin_and_memory_copy(tmp_path):
    (tmp_path / "public.h").write_text(
        "extern void *memcpy(void *, const void *, __SIZE_TYPE__);\nextern void outside(void);")
    code = """#include <public.h>
void inside(void){}
void copy(int *unknown) {
    int from=4, to=0;
    memcpy(&to, &from, sizeof(to));
    *unknown=to;
    outside(); inside();
    (void)__builtin_clz(1u);
}
"""
    with indexed(tmp_path, {"copy.c": code}) as q:
        external = q.unresolved(category="external")
        assert "outside" in external and "public.h" in external and "inside" not in external
        assert "__builtin_clz" in q.unresolved(category="builtin")


def test_missing_registration_and_same_named_project_function(tmp_path):
    code = """typedef void (*Callback)(void);
struct Record { Callback handler; };
void configure(struct Record *r, Callback fn){r->handler=fn;}
void invoke(struct Record *r){Callback p=r->handler; p();}
void __CLZ(void){}
void use(void){__CLZ();}
"""
    with indexed(tmp_path, {"test.c": code}) as q:
        report = q.unresolved(category="indirect")
        assert "invoke -> p" in report and "function_pointer" in report
        assert "candidate" not in report
        assert "__CLZ" in q.callees("use")
