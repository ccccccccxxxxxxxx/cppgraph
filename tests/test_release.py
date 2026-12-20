import tomllib
import zipfile
from pathlib import Path

import pytest

import cppgraph
from scripts.build_bundled_wheel import check_version, verify_wheel


def test_source_version_matches_metadata():
    root = Path(__file__).resolve().parents[1]
    with (root / "pyproject.toml").open("rb") as stream:
        assert tomllib.load(stream)["project"]["version"] == cppgraph.__version__


def test_release_checks(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n')
    with pytest.raises(ValueError, match="mismatch"):
        check_version(tmp_path, "1.2.4", tmp_path)
    check_version(tmp_path, "1.2.3", tmp_path)
    wheel = tmp_path / "cppgraph-1.2.3-py3-none-win_amd64.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("cppgraph-1.2.3.dist-info/METADATA", "Name: cppgraph\nVersion: 1.2.2\n")
    with pytest.raises(ValueError, match="metadata"):
        verify_wheel(wheel, "1.2.3")
    with pytest.raises(ValueError, match="already exists"):
        check_version(tmp_path, "1.2.3", tmp_path)
    assert wheel.exists()
