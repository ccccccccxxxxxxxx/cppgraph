import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "CodeDiff"))

from codediff.engine import compare_paths

from cppgraph.change_impact import analyze_change_report
from cppgraph.indexer import index_project
from test_pipeline import build


def _analyze_edit(tmp_path, rel, transform):
    proj, db, _summary = build(tmp_path)
    old = tmp_path / "old"
    shutil.copytree(proj, old)
    target = proj / rel
    text = target.read_text(encoding="utf-8")
    target.write_text(transform(text), encoding="utf-8", newline="\n")
    index_project(
        str(proj), compile_db=str(proj / "compile_commands.json"),
        db_path=str(db), jobs=1, quiet=True,
    )
    report = compare_paths(old, proj)
    result = analyze_change_report(report, project=str(proj), db_path=str(db))
    return report, result


def test_header_declaration_change_resolves_variant_symbol(tmp_path):
    report, result = _analyze_edit(
        tmp_path, "include/helper.h", lambda text: text.replace("int helper(int x);", "int helper(long x);")
    )
    direct = [s for s in result["symbols"] if s["role"] == "direct"]
    assert any(s["qualified"] == "helper" and s["file"] == "include/helper.h"
               and s["is_def"] is False and s["changed_lines"] == [3] for s in direct), direct
    assert not any("no indexed symbol" in w for w in result["warnings"])


def test_virtual_override_change_includes_base_family(tmp_path):
    report, result = _analyze_edit(
        tmp_path, "src/derived.cpp",
        lambda text: text.replace("return Base::f(x) + x;", "return Base::f(x) + x + 1;"),
    )
    direct = [s for s in result["symbols"] if s["role"] == "direct"]
    derived = next(s for s in direct if s["qualified"] == "Derived::f")
    names = {item["qualified"] for item in derived["impact"]["virtual_family"]}
    assert "Base::f" in names, names
    assert any(item["symbol"]["qualified"] == "main"
               for level in derived["impact"]["levels"] for item in level["items"])


def test_added_function_is_mapped_as_direct_symbol(tmp_path):
    def append_helper(text):
        return text + "int helper2(int x) {\n    return x + 3;\n}\n"

    report, result = _analyze_edit(tmp_path, "src/helper.cpp", append_helper)
    change = report["files"][0]
    assert change["status"] == "modified"
    direct = [s for s in result["symbols"] if s["role"] == "direct"]
    new_func = next(s for s in direct if s["qualified"] == "helper2")
    assert new_func["kind"] == "function"
    assert new_func["changed_lines"] == [6, 7, 8], new_func["changed_lines"]
    assert new_func["impact"]["levels"][0]["total"] == 0


def test_deletion_only_hunk_maps_fallback_symbol(tmp_path):
    report, result = _analyze_edit(
        tmp_path, "src/helper.cpp", lambda text: text.replace("    return x * 2;\n", "")
    )
    change = report["files"][0]
    assert change["changed_ranges"]["new"] == []
    direct = [s for s in result["symbols"] if s["role"] == "direct"]
    assert any(s["qualified"] == "helper" and s["basis"] == "hunk_context" for s in direct), direct
    assert any("hunk context" in warning for warning in result["warnings"])


def test_comment_only_change_still_provides_changed_hunk_text(tmp_path):
    report, result = _analyze_edit(
        tmp_path, "src/helper.cpp",
        lambda text: text.replace("    return x * 2;", "    return x * 2; // scale"),
    )
    changes = [c for h in report["files"][0]["hunks"] for c in h["changes"] if c["kind"] == "add"]
    assert any("// scale" in c["text"] for c in changes)
    assert any(s["qualified"] == "helper" and s["role"] == "direct" for s in result["symbols"])
