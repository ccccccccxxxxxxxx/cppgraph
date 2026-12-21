import json

from cppgraph.indexer import index_project
from cppgraph.query import Query


def _write_compile_db(project, source, extra_args=()):
    entry = {
        "directory": str(project),
        "file": str(project / source),
        "arguments": ["clang", *extra_args, "-c", source],
    }
    (project / "compile_commands.json").write_text(json.dumps([entry]), encoding="utf-8")


def test_system_header_diagnostics_become_toolchain_warnings(tmp_path, capsys):
    project = tmp_path / "project"
    project.mkdir()
    sysinclude = tmp_path / "sysincludes"
    sysinclude.mkdir()
    (sysinclude / "broken.h").write_text("#error toolchain_problem\n", encoding="utf-8")
    (project / "a.c").write_text(
        '#include "broken.h"\nint ok(void) { return 1; }\n', encoding="utf-8"
    )
    _write_compile_db(project, "a.c", ("-isystem", str(sysinclude)))

    result = index_project(str(project), jobs=1, quiet=False)
    assert result["success"] == 1 and result["partial"] == 0 and result["failed"] == 0
    assert result["toolchain_diagnostics"] == 1 and result["toolchain_tus"] == 1
    err = capsys.readouterr().err
    assert "warning: 1 toolchain diagnostics in 1 TU(s)" in err
    assert "inspect details: cppgraph diagnostics --origin toolchain" in err
    q = Query(result["db"])
    try:
        status = q.status()
        assert "Project diagnostics: none" in status
        assert "Toolchain diagnostics: 1 in 1 TU(s) (warning; not project errors)" in status
        assert "cppgraph diagnostics --origin toolchain" in status
        assert "Project parse success rate: 1/1" in status
        assert "0 results" in q.diagnostics()
        assert "toolchain diagnostics hidden" in q.diagnostics()
        assert "hidden" not in q.diagnostics(message="unrelated")
        assert "1 results" in q.diagnostics(origin="toolchain")
        detail = q.diagnostics(origin="toolchain", group_by="none", detail="full")
        assert "toolchain_problem" in detail and "[toolchain]" in detail
        assert "toolchain: 1 diagnostics in 1 TU(s)" in q.diagnostics(
            origin="toolchain", group_by="origin"
        )
        assert "1 results" in q.diagnostics(origin="all")
        assert [row[0] for row in q.store.con.execute("SELECT origin FROM diagnostics")] == ["toolchain"]
    finally:
        q.close()


def test_error_limit_does_not_truncate_toolchain_header(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    sysinclude = tmp_path / "sysincludes"
    sysinclude.mkdir()
    (sysinclude / "many.h").write_text(
        "".join(f"#error toolchain_{i}\n" for i in range(25)), encoding="utf-8"
    )
    (project / "a.c").write_text(
        '#include "many.h"\nint parsed_after_header(void) { return 1; }\n', encoding="utf-8"
    )
    _write_compile_db(project, "a.c", ("-isystem", str(sysinclude)))

    result = index_project(str(project), jobs=1, quiet=True)
    assert result["success"] == 1 and result["partial"] == 0 and result["failed"] == 0
    assert result["toolchain_diagnostics"] == 25
    q = Query(result["db"])
    try:
        fatal = q.store.con.execute(
            "SELECT count(*) FROM diagnostics WHERE severity='fatal'"
        ).fetchone()[0]
        assert fatal == 0
        assert q.store.con.execute(
            "SELECT count(*) FROM diagnostics WHERE origin='toolchain' AND severity='error'"
        ).fetchone()[0] == 25
        assert "parsed_after_header" in q.node("parsed_after_header")
    finally:
        q.close()


def test_project_diagnostics_stay_project_errors(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.c").write_text(
        "#error project_problem\nint ok(void) { return 1; }\n", encoding="utf-8"
    )
    _write_compile_db(project, "a.c")

    result = index_project(str(project), jobs=1, quiet=True)
    assert result["success"] == 0 and result["partial"] == 1
    assert result["toolchain_diagnostics"] == 0
    q = Query(result["db"])
    try:
        assert "Project diagnostics: error=1" in q.status()
        assert "Toolchain diagnostics:" not in q.status()
        assert "project_problem" in q.diagnostics()
        assert "0 results" in q.diagnostics(origin="toolchain")
    finally:
        q.close()


def test_unrecognized_compiler_intrinsic_is_toolchain(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.c").write_text(
        "void fence(void) { __builtin_unknown_operation(); }\nint ok(void) { return 1; }\n", encoding="utf-8"
    )
    _write_compile_db(project, "a.c")

    result = index_project(str(project), jobs=1, quiet=True)
    q = Query(result["db"])
    try:
        rows = q.store.con.execute(
            "SELECT origin,message FROM diagnostics WHERE message LIKE '%__builtin_unknown_operation%'"
        ).fetchall()
        assert rows and all(row[0] == "toolchain" for row in rows)
        assert result["toolchain_diagnostics"] >= 1
    finally:
        q.close()


def test_project_reserved_name_and_builtin_text(tmp_path):
    (tmp_path / "a.c").write_text(
        "int f(void) { __dmb(); return __missing_config; }\n#error __builtin_text\n")
    _write_compile_db(tmp_path, "a.c")
    result = index_project(str(tmp_path), jobs=1, quiet=True)
    assert result["partial"] == 1
    assert result["toolchain_diagnostics"] == 0


def test_macro_expanded_reserved_intrinsic_is_toolchain(tmp_path):
    (tmp_path / "a.c").write_text(
        "#define __DMB() __dmb(0xF)\n"
        "void fence(void) { __DMB(); }\nint ok(void) { return 1; }\n"
    )
    _write_compile_db(tmp_path, "a.c")
    result = index_project(str(tmp_path), jobs=1, quiet=True)
    assert result["success"] == 1 and result["partial"] == 0 and result["failed"] == 0
    assert result["toolchain_diagnostics"] >= 1
    q = Query(result["db"])
    try:
        rows = q.store.con.execute(
            "SELECT origin FROM diagnostics WHERE message LIKE '%__dmb%'"
        ).fetchall()
        assert rows and all(row[0] == "toolchain" for row in rows)
    finally:
        q.close()
