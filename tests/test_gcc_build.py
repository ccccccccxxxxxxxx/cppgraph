"""Optional smoke tests with real CMake databases, no third-party project required."""
import shutil
import subprocess

import pytest

from cppgraph.indexer import index_project
from cppgraph.query import Query


@pytest.mark.parametrize("lang,compiler,filename,source,entry,callee", [
    ("C", "arm-none-eabi-gcc", "unit.c", """#include <stdint.h>
#ifndef ACTIVE
#error missing flag
#endif
uint32_t inc(uint32_t x) {return x+1;}
uint32_t run(uint32_t x) {return inc(x);}
""", "run", "inc"),
    ("CXX", "arm-none-eabi-g++", "unit.cpp", """namespace math {
int twice(int x) {return x+x;}
double twice(double x) {return x+x;}
int calc() {return twice(2);}
}
""", "math::calc", "math::twice(int)"),
])
def test_cmake_gcc(tmp_path, lang, compiler, filename, source, entry, callee):
    if not all(shutil.which(tool) for tool in ("cmake", "ninja", compiler)):
        pytest.skip("requires CMake, Ninja and Arm GNU toolchain")
    (tmp_path / filename).write_text(source)
    (tmp_path / "CMakeLists.txt").write_text(f"""cmake_minimum_required(VERSION 3.20)
project(demo LANGUAGES {lang})
add_library(demo STATIC {filename})
target_compile_definitions(demo PRIVATE ACTIVE=1)
target_compile_options(demo PRIVATE -mcpu=cortex-m4 -mthumb -O2)
""")
    subprocess.run(["cmake", "-G", "Ninja", "-S", ".", "-B", "out",
                    "-DCMAKE_SYSTEM_NAME=Generic", "-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY",
                    "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", f"-DCMAKE_{lang}_COMPILER={compiler}"],
                   cwd=tmp_path, check=True)
    subprocess.run(["cmake", "--build", "out"], cwd=tmp_path, check=True)
    result = index_project(str(tmp_path), compile_db=str(tmp_path / "out/compile_commands.json"),
                           jobs=1, quiet=True, mode="standard")
    assert result["success"] == 1, result["errors"]
    q = Query(result["db"])
    try:
        assert "arm-none-eabi" in q.status()
        assert entry in q.callers(callee)
        assert "[direct]" in q.path(entry, callee)
    finally:
        q.close()
    probed = index_project(str(tmp_path), compile_db=str(tmp_path / "out/compile_commands.json"),
                           jobs=1, quiet=True, mode="standard", gcc_driver=shutil.which(compiler))
    assert probed["success"] == 1, probed["errors"]
    q = Query(probed["db"])
    try:
        assert "gcc_probe=disabled" not in q.status()
        assert entry in q.callers(callee)
    finally:
        q.close()
