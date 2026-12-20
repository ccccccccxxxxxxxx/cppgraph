"""End-to-end fixtures using GCC-style compile databases, parsed with libclang."""
import json
import re
from contextlib import contextmanager

from cppgraph.compdb import load_compile_db
from cppgraph.indexer import index_project
from cppgraph.mcp_server import call_tool
from cppgraph.query import Query
from cppgraph.store import Store


@contextmanager
def indexed(root, entries):
    commands = [dict(directory=str(root), file=file,
                     arguments=["g++" if file.endswith(".cpp") else "gcc", *args, "-c", file])
                for file, args in entries]
    (root / "compile_commands.json").write_text(json.dumps(commands))
    result = index_project(str(root), jobs=1, quiet=True, mode="standard")
    q = Query(result["db"])
    try:
        yield q
    finally:
        q.close()


def test_shared_evidence_and_incremental_removal(tmp_path):
    (tmp_path / "common.h").write_text("inline void fire(void (*cb)()){ cb(); cb(); }\n")
    entries = [("a.cpp", []), ("b.cpp", [])]
    for file, _ in entries:
        (tmp_path / file).write_text('#include "common.h"\n')
    with indexed(tmp_path, entries) as q:
        text = call_tool(q, "cppgraph_unresolved", {"limit": 1, "file": "common.h"})
        assert "4 matching" in text and "2 distinct evidence" in text
        assert "Next cursor: 1" in text and "2 records, 2 TUs" in text
        second = q.unresolved(cursor=1, limit=1)
        assert "Next cursor" not in second
        assert re.findall(r"common.h:1:\d+", second) != re.findall(r"common.h:1:\d+", text)
        raw = q.unresolved(group_by="none")
        assert raw.count("[TU a.cpp]") == raw.count("[TU b.cpp]") == 2
        assert "2 matching" in q.unresolved(tu="b.cpp")
        assert "2 locations" in q.unresolved(group_by="location", category="indirect")
        assert "4 matching" in q.unresolved(group_by="reason")
    with indexed(tmp_path, entries[:1]) as q:
        assert "2 matching" in q.unresolved() and "b.cpp" not in q.unresolved()
        assert "1 TUs" in q.unresolved(group_by="location")
        assert "2 matching" in q.unresolved(group_by="none")


def test_distinct_evidence_same_location_and_legacy(tmp_path):
    db = tmp_path / "graph.db"
    with Store(db, create=True) as store:
        for tu, category in [("a.c", "unknown"), ("a.c", "external"), ("b.c", "unknown")]:
            store.insert_unresolved(dict(src="f", file="shared.h", line=1, col=1,
                                         ref_name="hook", category=category, tu=tu))
        store.commit()
    for upgrade in (False, True):
        if upgrade:
            with Store(db, create=True) as store:
                store.refresh_call_reports()
                store.commit()
        q = Query(db)
        try:
            assert "2 distinct evidence" in q.unresolved()
            assert "3 records, 2 TUs" in q.unresolved(group_by="location")
            assert "2 records, 2 TUs" in q.unresolved(group_by="location", category="unknown")
            assert "3 matching" in q.unresolved(reason="unclassified")
            assert "2 groups" in q.unresolved(group_by="category", cursor=2)
        finally:
            q.close()


def test_signature_and_identity_across_queries(tmp_path):
    (tmp_path / "lib.cpp").write_text("""namespace lib {
void pick(int) {}
void pick(double) {}
void first(){pick(1);}
void second(){pick(1.5);}
}""")
    with indexed(tmp_path, [("lib.cpp", ["-std=c++17"])]) as q:
        candidates = call_tool(q, "cppgraph_node", {"symbol": "lib::pick"})
        ids = re.findall(r"  (id:\S+)", candidates)
        assert len(set(ids)) == 2
        for selector, name, other in zip(ids, ["first", "second"], ["second", "first"]):
            result = q.callers(selector)
            assert name in result and other not in result
            assert name in q.impact(selector) and other not in q.impact(selector)
        assert q.callers("lib::pick( int )") == q.callers(ids[0])
        assert not q.store.resolve("lib::pick(char)")
        assert "matches 2" in q.impact("lib::pick")
        assert "lib.cpp:4" in q.path("lib::first", ids[0])
        assert "do not rule out impact" in q.path("lib::first", ids[1])


def test_conditional_include_evidence_does_not_mix_tus(tmp_path):
    (tmp_path / "nested.h").write_text("void f(void);\n")
    (tmp_path / "switch.h").write_text('#if USE_FEATURE\n#include "nested.h"\n#endif\n')
    for file in ("a.c", "b.c"):
        (tmp_path / file).write_text('#include "switch.h"\n')
    with indexed(tmp_path, [("a.c", ["-DUSE_FEATURE=1"]), ("b.c", ["-DUSE_FEATURE=0"])]) as q:
        text = q.affected(["nested.h"])
        assert "a.c:1 -> switch.h:2 -> nested.h" in text and "b.c" not in text
        assert "macro_sets=2" in q.status()
        assert "do not rule out impact" in q.affected(["absent.h"])


def test_new_generated_header_then_macro_change(tmp_path):
    (tmp_path / "a.c").write_text(
        '#include "created.h"\n#if ENABLE\nvoid run(void){ fn(); }\n#endif\n')
    entries = [("a.c", ["-Igen", "-DENABLE=1"]), ("missing.c", [])]
    with indexed(tmp_path, entries) as q:
        assert "missing_header" in q.diagnostics(group_by="cause")
        assert "missing compile path" in q.status() and "Missing selected TUs: 1" in q.status()
    (tmp_path / "gen").mkdir()
    (tmp_path / "gen/created.h").write_text("void fn(void){}\n")
    with indexed(tmp_path, entries + [("a.c", ["-DENABLE=0"])]) as q:
        assert "multiple compile configurations" in q.status()
        assert "run" in q.callers("fn") and "1 missing TUs" in q.impact("fn")
        assert "0 results" in q.diagnostics()
    with indexed(tmp_path, [("a.c", ["-Igen", "-DENABLE=0"])]) as q:
        assert "run" not in q.callers("fn")
        assert "do not rule out impact" in q.impact("fn")


def test_explicit_target_and_sysroot_override_driver(tmp_path):
    db = tmp_path / "compile_commands.json"
    args = ["alpha-vendor-elf-gcc", "-target", "arm-none-eabi", "--sysroot", "sdk",
            "-O2", "-D", "FEATURE=1", "-c", "a.c"]
    db.write_text(json.dumps([dict(directory=str(tmp_path), file="a.c", arguments=args)]))
    entry = load_compile_db(db)[0]
    assert entry.target == "arm-none-eabi"
    assert "--sysroot=" + str(tmp_path / "sdk") in entry.args
    assert "-O2" in entry.args and "FEATURE=1" in entry.args
    assert "overrides compiler prefix" in str(entry.warnings)


def test_virtual_family_and_indirect_edges_are_not_direct(tmp_path):
    (tmp_path / "events.cpp").write_text("""struct Base { virtual void send() {} };
struct Child : Base { void send() override {} };
void trigger(Base& b) { b.send(); }
void later(void (*callback)()) { callback(); }
void work() {}
void setup() { later(work); }
""")
    with indexed(tmp_path, [("events.cpp", ["-std=c++17"])]) as q:
        for text in (q.callers("Child::send"), q.impact("Child::send"),
                     q.call_tree("Child::send", direction="callers")):
            assert "trigger" in text and "[inferred virtual family]" in text
            assert "events.cpp:3" in text
        assert "trigger" not in q.callers("Child::send", relation="direct")
        assert "runtime target uncertain" in q.callees("trigger")
        assert "work" not in q.callees("later", relation="direct")
        assert "candidate relation was removed" in q.callees("later", relation="candidate")
        assert "candidate work" not in q.unresolved(category="indirect")
        assert "[registered]" in q.path("setup", "work")
        assert "No call path" in q.path("later", "work")


def test_preprocessor_inputs_and_optimization_macro(tmp_path):
    (tmp_path / "flags.c").write_text("""#if ENABLE && defined(__OPTIMIZE__)
int selected(void) { return 1; }
#else
#error wrong configuration
#endif
""")
    with indexed(tmp_path, [("flags.c", ["-O2", "-Wp,-DENABLE=1"])]) as q:
        assert "0 results" in q.diagnostics() and q.store.resolve("selected")
    with indexed(tmp_path, [("flags.c", ["-O0", "-Wp,-DENABLE=1"])]) as q:
        assert "wrong configuration" in q.diagnostics()
        # Failed parses deliberately retain the last graph. Surface that risk.
        assert "failed=1" in q.node("selected")
        assert "stale evidence" in q.impact("selected")
    (tmp_path / "flags.c").write_text("int replacement(void) { return 2; }")
    with indexed(tmp_path, [("flags.c", ["-O0"])]) as q:
        assert q.store.resolve("replacement") and not q.store.resolve("selected")
