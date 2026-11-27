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
