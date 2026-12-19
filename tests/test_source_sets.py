import json
import shutil
from pathlib import Path

from cppgraph.cli import main
from cppgraph.indexer import index_project
from cppgraph.project import load_config
from cppgraph.query import Query


def _project(tmp_path: Path, prefix: str = "libs/foo") -> Path:
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / prefix / "src").mkdir(parents=True)
    (proj / prefix / "include").mkdir(parents=True)
    (proj / "src" / "main.c").write_text(
        '#include "foo.h"\nint main(void) { return foo(1); }\n', encoding="utf-8"
    )
    (proj / prefix / "include" / "foo.h").write_text(
        "int foo(int x);\n", encoding="utf-8"
    )
    (proj / prefix / "src" / "foo.c").write_text(
        '#include "foo.h"\nint foo(int x) { return x + 1; }\n', encoding="utf-8"
    )
    include = str(proj / prefix / "include")
    entries = [
        {
            "directory": str(proj),
            "command": f'clang -std=c11 -I"{include}" -c src/main.c',
            "file": "src/main.c",
        }
    ]
    (proj / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")
    return proj


def _index(proj: Path, source_sets=None, compile_db=None, global_macros=None):
    db = proj / ".cppgraph" / "graph.db"
    if compile_db is None:
        compile_db_value: str | list[str] = str(proj / "compile_commands.json")
    elif isinstance(compile_db, (list, tuple)):
        compile_db_value = [str(x) for x in compile_db]
    else:
        compile_db_value = str(compile_db)
    index_project(
        str(proj),
        compile_db=compile_db_value,
        db_path=str(db),
        jobs=1,
        source_sets=source_sets,
        global_macros=global_macros,
        quiet=True,
    )
    return db


def test_internal_source_set_and_provenance(tmp_path):
    proj = _project(tmp_path)
    db = _index(
        proj,
        [
            {
                "name": "foo",
                "roots": ["libs/foo/src"],
                "include_dirs": ["libs/foo/include"],
            }
        ],
    )
    q = Query(str(db), project=str(proj))
    try:
        assert "foo" in q.search("foo")
        assert "foo" in q.path("main", "foo")
        status = q.status()
        assert "source sets: foo" in status
        assert "extra TUs: 1" in status
        assert "[extra:foo]" in q.files()
    finally:
        q.close()


def test_vendor_is_allowed_when_explicitly_selected(tmp_path):
    proj = _project(tmp_path, "third_party/foo")
    db = _index(
        proj,
        [
            {
                "name": "vendor-foo",
                "roots": ["third_party/foo/src"],
                "include_dirs": ["third_party/foo/include"],
            }
        ],
    )
    q = Query(str(db), project=str(proj))
    try:
        assert "foo" in q.search("foo")
        assert "foo" in q.path("main", "foo")
    finally:
        q.close()


def test_per_source_set_macros(tmp_path):
    proj = _project(tmp_path)
    (proj / "libs/foo/src/foo.c").write_text(
        '#include "foo.h"\n'
        "#ifdef FOO_STATIC\n"
        "int foo_static(int x) { return x; }\n"
        "#else\n"
        "int foo_shared(int x) { return x; }\n"
        "#endif\n",
        encoding="utf-8",
    )
    db = _index(
        proj,
        [
            {
                "name": "foo",
                "roots": ["libs/foo/src"],
                "include_dirs": ["libs/foo/include"],
                "defines": ["FOO_STATIC"],
            },
            {
                "name": "bar",
                "roots": ["libs/bar/src"],
                "include_dirs": ["libs/bar/include"],
                "defines": ["BAR_USE_DMA"],
            },
        ],
    )
    q = Query(str(db), project=str(proj))
    try:
        assert "foo_static" in q.search("foo_static")
        assert "No symbols" in q.search("foo_shared")
    finally:
        q.close()


def test_macro_file_and_profile_without_template(tmp_path):
    proj = _project(tmp_path)
    macro = proj / "libs/foo/foo_macros.txt"
    macro.write_text("#define FOO_STATIC\n", encoding="utf-8")
    (proj / "libs/foo/src/foo.c").write_text(
        '#include "foo.h"\n'
        "#ifdef FOO_STATIC\n"
        "int foo_static(int x) { return x; }\n"
        "#endif\n",
        encoding="utf-8",
    )
    db = _index(
        proj,
        [
            {
                "name": "foo",
                "roots": ["libs/foo/src"],
                "include_dirs": ["libs/foo/include"],
                "define_files": ["libs/foo/foo_macros.txt"],
                "compiler": "clang",
                "std": "c11",
                "flags": ["-I", str(proj / "libs/foo/include")],
            }
        ],
    )
    q = Query(str(db), project=str(proj))
    try:
        assert "foo_static" in q.search("foo_static")
    finally:
        q.close()


def test_external_source_set_requires_allow_external(tmp_path):
    proj = _project(tmp_path)
    ext = tmp_path / "external" / "bar"
    (ext / "src").mkdir(parents=True)
    (ext / "include").mkdir(parents=True)
    (ext / "include" / "bar.h").write_text("int bar(int x);\n", encoding="utf-8")
    (ext / "src" / "bar.c").write_text(
        '#include "bar.h"\nint bar(int x) { return x; }\n', encoding="utf-8"
    )
    db = _index(
        proj,
        [
            {
                "name": "bar",
                "roots": [str(ext / "src")],
                "include_dirs": [str(ext / "include")],
                "allow_external": True,
            }
        ],
    )
    q = Query(str(db), project=str(proj))
    try:
        assert "bar" in q.search("bar")
    finally:
        q.close()


def test_cleanup_when_source_set_removed(tmp_path):
    proj = _project(tmp_path)
    _index(
        proj,
        [
            {
                "name": "foo",
                "roots": ["libs/foo/src"],
                "include_dirs": ["libs/foo/include"],
            }
        ],
    )
    db = _index(proj, None)
    q = Query(str(db), project=str(proj))
    try:
        # main.c still includes foo.h, so a clean build keeps its declaration.
        result = q.search("foo")
        assert "foo.h:1" in result and "[decl]" in result
        assert "foo.c" not in result
        fresh = proj / "fresh.db"
        index_project(str(proj), db_path=str(fresh), jobs=1, quiet=True)
        reference = Query(str(fresh), project=str(proj))
        try:
            assert result == reference.search("foo")
        finally:
            reference.close()
        assert "extra TUs" not in q.status()
    finally:
        q.close()


def test_cli_extra_add_list_remove(tmp_path):
    proj = _project(tmp_path)
    assert main(
        ["init", "--project", str(proj), "--compile-db", str(proj / "compile_commands.json")]
    ) == 0
    assert main(
        [
            "sources", "add",
            "--project", str(proj),
            "--name", "foo",
            "--source-dir", "libs/foo/src",
            "--include", "libs/foo/include",
            "--define", "FOO_STATIC",
        ]
    ) == 0
    cfg = load_config(str(proj))
    assert cfg["source_sets"][0]["name"] == "foo"
    assert main(["sources", "list", "--project", str(proj)]) == 0
    assert main(["index", "--project", str(proj), "--jobs", "1"]) == 0
    q = Query(str(proj / ".cppgraph" / "graph.db"), project=str(proj))
    try:
        assert "foo" in q.search("foo")
    finally:
        q.close()
    assert main(["sources", "remove", "foo", "--project", str(proj)]) == 0
    assert not load_config(str(proj))["source_sets"]


def test_multiple_compile_dbs(tmp_path):
    proj = _project(tmp_path)
    libdb = tmp_path / "lib_compile_commands.json"
    include = str(proj / "libs/foo/include")
    libdb.write_text(
        json.dumps(
            [
                {
                    "directory": str(proj),
                    "command": f'clang -std=c11 -I"{include}" -c libs/foo/src/foo.c',
                    "file": "libs/foo/src/foo.c",
                }
            ]
        ),
        encoding="utf-8",
    )
    db = _index(proj, None, compile_db=[proj / "compile_commands.json", libdb])
    q = Query(str(db), project=str(proj))
    try:
        assert "foo" in q.search("foo")
        assert "foo" in q.path("main", "foo")
    finally:
        q.close()


def test_init_extra_source_and_global_macros(tmp_path):
    proj = _project(tmp_path)
    (proj / "libs/foo/src/foo.c").write_text(
        '#include "foo.h"\n'
        "#ifdef FOO_STATIC\n"
        "int foo_static(int x) { return x; }\n"
        "#else\n"
        "int foo_shared(int x) { return x; }\n"
        "#endif\n",
        encoding="utf-8",
    )
    assert main(
        [
            "init",
            "--project", str(proj),
            "--compile-db", str(proj / "compile_commands.json"),
            "--extra-source", "libs/foo/src",
            "--index", "--jobs", "1",
        ]
    ) == 0
    cfg = load_config(str(proj))
    assert cfg["source_sets"]
    db = proj / ".cppgraph" / "graph.db"
    q = Query(str(db), project=str(proj))
    try:
        # No FOO_STATIC in config: conditional branch is not selected.
        assert "No symbols" in q.search("foo_static")
    finally:
        q.close()


def test_exact_source_set_compile_db(tmp_path):
    proj = _project(tmp_path)
    libdb = tmp_path / "foo_compile_commands.json"
    include = str(proj / "libs/foo/include")
    libdb.write_text(
        json.dumps(
            [
                {
                    "directory": str(proj),
                    "command": f'clang -std=c11 -I"{include}" -c libs/foo/src/foo.c',
                    "file": "libs/foo/src/foo.c",
                }
            ]
        ),
        encoding="utf-8",
    )
    db = _index(
        proj,
        [
            {
                "name": "foo-exact",
                "roots": ["libs/foo/src"],
                "include_dirs": ["libs/foo/include"],
                "compile_db": str(libdb),
            }
        ],
    )
    q = Query(str(db), project=str(proj))
    try:
        assert "foo" in q.search("foo")
        assert "[extra:foo-exact]" in q.files()
    finally:
        q.close()


def test_global_macros_apply_to_source_sets(tmp_path):
    proj = _project(tmp_path)
    (proj / "libs/foo/src/foo.c").write_text(
        '#include "foo.h"\n'
        "#ifdef FOO_STATIC\n"
        "int foo_static(int x) { return x; }\n"
        "#else\n"
        "int foo_shared(int x) { return x; }\n"
        "#endif\n",
        encoding="utf-8",
    )
    db = _index(
        proj,
        [
            {
                "name": "foo",
                "roots": ["libs/foo/src"],
                "include_dirs": ["libs/foo/include"],
            }
        ],
        global_macros={"defines": ["FOO_STATIC"]},
    )
    q = Query(str(db), project=str(proj))
    try:
        assert "foo_static" in q.search("foo_static")
        assert "No symbols" in q.search("foo_shared")
    finally:
        q.close()


def test_index_extra_source_is_one_run_override(tmp_path):
    proj = _project(tmp_path)
    assert main(
        ["init", "--project", str(proj), "--compile-db", str(proj / "compile_commands.json")]
    ) == 0
    assert main(
        ["index", "--project", str(proj), "--extra-source", "libs/foo/src", "--jobs", "1"]
    ) == 0
    cfg = load_config(str(proj))
    assert not cfg.get("source_sets")
    q = Query(str(proj / ".cppgraph" / "graph.db"), project=str(proj))
    try:
        assert "foo" in q.search("foo")
    finally:
        q.close()
