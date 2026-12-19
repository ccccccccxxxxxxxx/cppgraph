import json
from contextlib import contextmanager

import pytest

from cppgraph.indexer import index_project
from cppgraph.mcp_server import call_tool
from cppgraph.query import Query


@contextmanager
def indexed(root, files, mode="full"):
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


@pytest.mark.parametrize("ext", ["c", "cpp"])
def test_branch_overwrites_and_table(tmp_path, ext):
    code = """typedef void (*Handler)(void);
void stale(void) {}
void alpha(void) {}
void beta(void) {}
void dispatch(int flag) {
    Handler p = stale;
    if (flag) p = alpha; else p = &beta;
    p();
}
Handler table[] = {alpha, beta};
void fixed(void) {table[1]();}
void dynamic(int i) {table[i]();}
"""
    with indexed(tmp_path, {"test." + ext: code}) as q:
        text = call_tool(q, "cppgraph_unresolved", {"category": "indirect"})
        assert "indirect=3" in text and "candidate stale" not in text
        branch, fixed, dynamic = text.split("- [indirect]")[1:]
        assert "candidate alpha" in branch and "candidate beta" in branch
        assert "test." + ext + ":7:" in branch
        assert "candidate beta" in fixed and "candidate alpha" not in fixed
        assert "candidate alpha" in dynamic and "candidate beta" in dynamic
        assert "candidate" not in q.callees("dispatch")
        assert "unresolved pointee" not in q.dataflow("i", "dynamic")


@pytest.mark.parametrize("mode", ["standard", "full"])
def test_cross_file_parameter_field_return_and_incremental(tmp_path, mode):
    files = {"a.c": """
typedef void (*Action)(void);
struct Box { Action run; };
void set(struct Box *box, Action action){box->run=action;}
void invoke(struct Box *box){Action copy=box->run; (*copy)();}
""", "b.c": """
struct Box;
void set(struct Box *, void (*action)(void));
void first(void){}
typedef void (*Action)(void);
Action select_action(void){return first;}
void setup(struct Box *box){set(box,select_action());}
"""}
    with indexed(tmp_path, files, mode) as q:
        text = q.unresolved(category="indirect")
        assert "candidate first" in text and "a.c:" in text and "b.c:" in text
        assert "registered" not in q.callers("select_action")
    files["b.c"] = files["b.c"].replace("first", "secondAction")
    with indexed(tmp_path, files, mode) as q:
        text = q.unresolved(category="indirect")
        assert "candidate secondAction" in text and "candidate first" not in text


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
        assert "memory_copy" in q.dataflow("to", "copy")
        assert "*p pointee unknown" in q.status()


def test_local_reaching_writes(tmp_path):
    with indexed(tmp_path, {"flow.c": """int flow(int condition){
    int value=0;
    if(condition) value=1;
    else value=2;
    int save=value;
    value=4;
    return value+save;
}"""}) as q:
        reads = [r["expr"] for r in q.store.variable_events_for(
            q.store.resolve_variable("value", "flow")[0]["var"]) if r["kind"] == "read"]
        assert "3:" in reads[0] and "4:" in reads[0] and "2:" not in reads[0]
        assert "6:" in reads[1] and "3:" not in reads[1]


def test_callback_initializers_and_exiting_branch(tmp_path):
    code = """typedef void (*Action)(void);
void keep(void){}
void skip(void){}
struct Ops { Action first; Action second; };
struct Ops ops={keep,skip};
void via_field(void){ops.second();}
void via_local(int flag){
    Action p=keep;
    if(flag){p=skip; return;}
    p();
}
Action table[3];
void via_slot(void){table[2]=keep; table[2]();}
"""
    with indexed(tmp_path, {"ops.c": code}) as q:
        field, local, slot = q.unresolved(category="indirect").split("- [indirect]")[1:]
        assert "candidate skip" in field and "candidate keep" not in field
        assert "candidate keep" in local and "candidate skip" not in local
        assert "candidate keep" in slot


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
        assert "No concrete target" in report and "configure::fn" in report
        assert "__CLZ" in q.callees("use")
        assert "candidate" not in report
