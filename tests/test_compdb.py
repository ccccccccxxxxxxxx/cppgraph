import json

from cppgraph.compdb import _gcc_system_include_dirs, load_compile_db


def _write_db(tmp_path, command, file="src/a.cpp", compiler=None):
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True, exist_ok=True)
    (proj / "src" / "a.cpp").write_text("int f() { return 0; }\n", encoding="utf-8")
    (proj / "include").mkdir(exist_ok=True)
    entry = {"directory": str(proj), "command": command, "file": file}
    (proj / "compile_commands.json").write_text(json.dumps([entry]), encoding="utf-8")
    return proj, load_compile_db(proj / "compile_commands.json")[0]


def test_msvc_flags(tmp_path):
    proj, e = _write_db(
        tmp_path,
        r"cl.exe /std:c++17 /Iinclude /DDEBUG /EHsc /GR /c src\a.cpp /FoCMakeFiles\a.obj",
    )
    assert e.target is None
    assert "-std=c++17" in e.args
    assert "-DDEBUG" in e.args
    assert "-fexceptions" in e.args
    assert "-frtti" in e.args
    assert any(a.startswith("-I") and a.endswith("include") for a in e.args)
    assert not any(a.lower().endswith("a.cpp") for a in e.args)


def test_arm_gcc_target_and_input_removed(tmp_path):
    proj, e = _write_db(
        tmp_path,
        r"arm-none-eabi-g++ -DUSE_HAL -Iinclude -mcpu=cortex-m4 -std=gnu++17 -fno-rtti -c src/a.cpp",
    )
    assert e.target == "arm-none-eabi"
    assert "--target=arm-none-eabi" in e.args
    assert "-std=gnu++17" in e.args
    assert "-fno-rtti" in e.args
    assert not any(a.lower().endswith("a.cpp") for a in e.args)


def test_arguments_array(tmp_path):
    proj = tmp_path / "proj2"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "a.cpp").write_text("int f() { return 0; }\n", encoding="utf-8")
    entry = {
        "directory": str(proj),
        "arguments": ["clang++", "-std=c++17", "-c", "src/a.cpp"],
        "file": "src/a.cpp",
    }
    (proj / "compile_commands.json").write_text(json.dumps([entry]), encoding="utf-8")
    e = load_compile_db(proj / "compile_commands.json")[0]
    assert "-std=c++17" in e.args
    assert not any(a.lower().endswith("a.cpp") for a in e.args)


def test_gcc_include_order_for_include_next(tmp_path):
    # Xilinx GCC 8.2.0's lib/gcc/.../include/stdint.h uses #include_next;
    # the target/newlib include must come after it in the search list.
    toolroot = tmp_path / "tool"
    exe = toolroot / "bin" / "arm-none-eabi-g++.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    gcc = toolroot / "lib" / "gcc" / "arm-none-eabi" / "8.2.0" / "include"
    gcc.mkdir(parents=True)
    newlib = toolroot / "arm-none-eabi" / "include"
    newlib.mkdir(parents=True)

    dirs = _gcc_system_include_dirs(str(exe), "arm-none-eabi")
    g = str(gcc.resolve())
    n = str(newlib.resolve())
    assert g in dirs and n in dirs
    assert dirs.index(g) < dirs.index(n)


def test_xilinx_include_next_without_compiler_on_path(tmp_path, monkeypatch):
    from cppgraph.indexer import index_project

    monkeypatch.setattr("cppgraph.compdb.shutil.which", lambda exe: None)
    tool = tmp_path / "SDK 2019.1"
    gcc = tool / "lib/gcc/arm-none-eabi/8.2.0/include"
    newlib = tool / "arm-none-eabi/include"
    gcc.mkdir(parents=True)
    newlib.mkdir(parents=True)
    (gcc / "stdint.h").write_text("#include_next <stdint.h>\n")
    (newlib / "stdint.h").write_text("typedef int sdk_int;\n")
    (tmp_path / "a.cpp").write_text("#include <stdint.h>\nsdk_int demo(){return 1;}\n")
    args = ["arm-none-eabi-g++", "-nostdinc", "-I", str(gcc), "-c", "a.cpp"]
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        dict(directory=str(tmp_path), file="a.cpp", arguments=args)
    ]))
    summary = index_project(str(tmp_path), jobs=1, quiet=True)
    assert summary["success"] == 1, summary["errors"]


def test_arm_diagnostics_are_not_rewritten(tmp_path):
    from cppgraph.indexer import index_project
    from cppgraph.store import Store

    header = tmp_path / "cmsis_gcc.h"
    original = b'void set(unsigned x){__asm volatile ("VMSR fpscr, %0" : : "r"(x) : "vfpcc");}\n'
    header.write_bytes(original)
    src = tmp_path / "main.c"
    code = ('#include "cmsis_gcc.h"\n__align(32) int buf[8];\n'
            'void sync(void){__isb(15);}\n__asm void idle(void)\n{\n WFI;\n}\n')
    src.write_text(code)
    args = ["clang", "--target=arm-none-eabi", "-mcpu=cortex-m4", "-std=gnu11", "-c", src.name]
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        dict(directory=str(tmp_path), file=src.name, arguments=args)
    ]))
    result = index_project(str(tmp_path), jobs=1, quiet=True)
    assert result["partial"] == 1
    assert "vfpcc" in str(result["errors"])
    assert header.read_bytes() == original and src.read_text() == code
    with Store(result["db"]) as store:
        assert "vfpcc" in str(store.stats()["errors"])


def test_repeated_diagnostics_count_units():
    from cppgraph.store import summarize_diagnostics
    errors = summarize_diagnostics([(str(i), ["shared", "shared"]) for i in range(12)]
                                   + [("last", ["other"])])
    assert len(errors) == 2 and "12 TUs" in errors[0] and "other" in errors[1]
