import json
import shutil
import sys
from pathlib import Path

import pytest

# CodeDiff is a sibling workspace during development; for an installed wheel the
# ordinary import below is enough.  Keeping the fallback makes the integration
# test runnable from a checkout with both repos side by side.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "CodeDiff"))

from codediff.engine import compare_paths

from cppgraph.change_impact import ChangeImpactError, analyze_change_report
from cppgraph.cli import main
from cppgraph.indexer import index_project
from test_pipeline import build


def _changed_report(tmp_path):
    proj, db, _summary = build(tmp_path)
    old = tmp_path / "old"
    shutil.copytree(proj, old)
    source = proj / "src" / "base.cpp"
    text = source.read_text(encoding="utf-8")
    assert "return x + 1;" in text
    source.write_text(text.replace("return x + 1;", "return x + 2;"), encoding="utf-8")
    index_project(
        str(proj), compile_db=str(proj / "compile_commands.json"),
        db_path=str(db), jobs=1, quiet=True,
    )
    report = compare_paths(old, proj)
    assert report["summary"]["files"] == 1
    return proj, db, report


def test_change_impact_maps_changed_line_to_symbol_and_callers(tmp_path, capsys):
    proj, db, report = _changed_report(tmp_path)
    report_file = tmp_path / "change.json"
    report_file.write_text(json.dumps(report), encoding="utf-8")

    result = analyze_change_report(report, project=str(proj), db_path=str(db), limit=30)

    assert result["schema_version"] == 1
    assert result["summary"]["changed_symbols"] == 1
    direct = [s for s in result["symbols"] if s["role"] == "direct"]
    base = next(s for s in direct if s["qualified"] == "Base::f")
    assert base["file"] == "src/base.cpp"
    assert base["line"] == 5 and base["end_line"] == 7
    assert base["changed_lines"] == [6]
    assert base["basis"] == "changed_lines"
    assert base["impact"]["levels"], "expected reverse-call candidates"
    names = {
        item["symbol"]["qualified"]
        for level in base["impact"]["levels"] for item in level["items"]
    }
    assert names & {"main", "Derived::f"}, names
    assert result["summary"]["affected_tus"] >= 1

    assert main(["change-impact", "--diff", str(report_file), "--format", "json", "--db", str(db)]) == 0
    cli_result = json.loads(capsys.readouterr().out)
    assert cli_result["summary"]["changed_symbols"] == 1


def test_change_impact_cli_text_and_output_file(tmp_path, capsys):
    proj, db, report = _changed_report(tmp_path)
    report_file = tmp_path / "change.json"
    report_file.write_text(json.dumps(report), encoding="utf-8")
    out_file = tmp_path / "impact.json"
    assert main([
        "change-impact", "--diff", str(report_file), "--db", str(db),
        "--format", "json", "--output", str(out_file),
    ]) == 0
    assert capsys.readouterr().out == ""
    loaded = json.loads(out_file.read_text(encoding="utf-8"))
    assert loaded["summary"]["changed_symbols"] == 1
    assert main(["change-impact", "--diff", str(report_file), "--db", str(db)]) == 0
    text = capsys.readouterr().out
    assert "Base::f" in text
    assert "Changed symbols: 1" in text


def test_change_impact_rejects_unsupported_schema(tmp_path):
    with pytest.raises(ChangeImpactError, match="schema_version"):
        analyze_change_report({"schema_version": 99, "files": []}, project=str(tmp_path))


def test_change_impact_warns_for_unindexed_and_deleted_files(tmp_path):
    proj, db, report = _changed_report(tmp_path)
    report["files"].append({
        "path": "src/not-indexed.c", "old_path": None, "new_path": "src/not-indexed.c",
        "status": "added", "binary": False, "hunks": [],
        "changed_ranges": {"old": [], "new": [[1, 1]]}, "stats": {"added": 1, "deleted": 0},
    })
    report["files"].append({
        "path": "src/gone.c", "old_path": "src/gone.c", "new_path": None,
        "status": "deleted", "binary": False, "hunks": [],
        "changed_ranges": {"old": [[1, 1]], "new": []}, "stats": {"added": 0, "deleted": 1},
    })
    result = analyze_change_report(report, project=str(proj), db_path=str(db))
    warnings = "\n".join(result["warnings"])
    assert "src/not-indexed.c" in warnings
    assert "deleted file is not resolved" in warnings
    assert result["summary"]["unindexed_changed_files"] == 1
