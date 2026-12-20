"""Build a single Windows wheel that bundles cppgraph + libclang.

The resulting wheel contains:
  - the cppgraph package
  - the clang Python bindings
  - clang/native/libclang.dll (and other native libclang files)
and declares no libclang dependency.  Installing it on a Windows x64 machine
needs only Python 3.11+.

Usage:
    python scripts/build_bundled_wheel.py
    python scripts/build_bundled_wheel.py --dist dist --no-build-isolation

The build machine must have the libclang PyPI package installed
(`python -m pip install libclang`), because that is where we copy the native
library and bindings from.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _wheel_platform() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        return "win_arm64" if machine in {"arm64", "aarch64"} else "win_amd64"
    if system == "darwin":
        return "macosx_11_0_arm64" if machine in {"arm64", "aarch64"} else "macosx_10_9_x86_64"
    if system == "linux":
        return "manylinux2014_aarch64" if machine in {"aarch64", "arm64"} else "manylinux2014_x86_64"
    return "win_amd64"


def _copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(
        src,
        dst,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.egg-info"),
    )


def check_version(root: Path, version: str, output: Path) -> None:
    with (root / "pyproject.toml").open("rb") as stream:
        declared = tomllib.load(stream)["project"]["version"]
    if declared != version:
        raise ValueError(f"version mismatch: pyproject={declared}, cppgraph={version}")
    existing = next(output.glob(f"cppgraph-{version}-*.whl"), None)
    if existing:
        raise ValueError(f"wheel already exists: {existing}. Use a new output directory.")


def verify_wheel(path: Path, version: str) -> str:
    with zipfile.ZipFile(path) as archive:
        metadata, = (n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))
        headers = BytesParser().parsebytes(archive.read(metadata))
        if headers["Name"] != "cppgraph" or headers["Version"] != version:
            raise ValueError(f"unexpected wheel metadata in {path}")
        if bad := archive.testzip():
            raise ValueError(f"corrupt wheel member: {bad}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", help="New staging directory (default: unique under build)")
    parser.add_argument("--dist", default=str(ROOT / "dist"))
    parser.add_argument("--no-build-isolation", action="store_true")
    args = parser.parse_args()

    try:
        import clang  # type: ignore
    except ImportError:
        print("error: the libclang PyPI package is not installed; run:", file=sys.stderr)
        print("  python -m pip install libclang", file=sys.stderr)
        return 1

    clang_dir = Path(clang.__file__).resolve().parent
    native_dir = clang_dir / "native"
    native_files = [p for p in native_dir.glob("libclang.*") if p.is_file()]
    if not native_files:
        print(f"error: no libclang native library under {native_dir}", file=sys.stderr)
        return 1

    try:
        libver = importlib.metadata.version("libclang")
    except importlib.metadata.PackageNotFoundError:
        libver = "unknown"

    lib_license: Path | None = None
    try:
        dist = importlib.metadata.distribution("libclang")
        for name in ("LICENSE.TXT", "LICENSE", "licenses/LICENSE"):
            candidate = Path(dist.locate_file(name))
            if candidate.is_file():
                lib_license = candidate
                break
    except Exception:
        pass

    sys.path.insert(0, str(ROOT))
    from cppgraph import __version__ as version

    dist_dir = Path(args.dist).resolve()
    try:
        check_version(ROOT, version, dist_dir)
    except ValueError as exc:
        parser.error(str(exc))
    if args.stage:
        stage = Path(args.stage).resolve()
        if stage.exists():
            parser.error(f"stage already exists: {stage}. Choose a new directory.")
        stage.mkdir(parents=True)
    else:
        (ROOT / "build").mkdir(exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix="bundled-", dir=ROOT / "build"))
    dist_dir.mkdir(parents=True, exist_ok=True)

    _copy_tree(ROOT / "cppgraph", stage / "cppgraph")
    _copy_tree(clang_dir, stage / "clang")

    for name in ("README.md", "LICENSE"):
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, stage / name)

    package_licenses = stage / "cppgraph"
    shutil.copy2(ROOT / "LICENSE", package_licenses / "LICENSE")
    if lib_license is not None:
        shutil.copy2(lib_license, stage / "LICENSE-libclang")
        shutil.copy2(lib_license, package_licenses / "LICENSE-libclang")
        license_note = f"See LICENSE-libclang (libclang {libver})."
    else:
        note = (
            "This wheel bundles libclang from the LLVM project, licensed under the\n"
            "Apache License 2.0 with LLVM Exceptions:\n"
            "https://llvm.org/LICENSE.txt\n"
        )
        (stage / "LICENSE-libclang").write_text(note, encoding="utf-8")
        (package_licenses / "LICENSE-libclang").write_text(note, encoding="utf-8")
        license_note = "See LICENSE-libclang."

    notices = (
        "# Third-party notices\n\n"
        f"This wheel bundles the LLVM/Clang `libclang` shared library and the\n"
        f"`clang` Python bindings from the `libclang` PyPI package, version {libver}.\n"
        "libclang is licensed under the Apache License 2.0 with LLVM Exceptions.\n"
        f"{license_note}\n"
    )
    (stage / "THIRD_PARTY_NOTICES.md").write_text(notices, encoding="utf-8")
    shutil.copy2(stage / "THIRD_PARTY_NOTICES.md", package_licenses / "THIRD_PARTY_NOTICES.md")

    pyproject = f'''[build-system]
requires = ["setuptools>=68", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "cppgraph"
version = "{version}"
description = "Compiler-accurate C++ call graph for AI assistants, bundled with libclang."
readme = "README.md"
requires-python = ">=3.11"
license = {{ text = "MIT" }}
dependencies = []

[project.scripts]
cppgraph = "cppgraph.cli:main"

[tool.setuptools.packages.find]
include = ["cppgraph*", "clang*"]

[tool.setuptools.package-data]
cppgraph = ["LICENSE", "LICENSE-libclang", "THIRD_PARTY_NOTICES.md"]
clang = ["native/*"]
'''
    (stage / "pyproject.toml").write_text(pyproject, encoding="utf-8")

    setup_py = '''import os
from setuptools import setup

try:
    from setuptools.command.bdist_wheel import bdist_wheel
except ImportError:  # setuptools < 70.1
    from wheel.bdist_wheel import bdist_wheel


class BinaryWheel(bdist_wheel):
    def finalize_options(self):
        super().finalize_options()
        self.root_is_pure = False
        self.plat_name = os.environ.get("CPPGRAPH_WHEEL_PLAT", "win_amd64")

    def get_tag(self):
        _, _, plat = super().get_tag()
        return "py3", "none", self.plat_name


setup(cmdclass={"bdist_wheel": BinaryWheel})
'''
    (stage / "setup.py").write_text(setup_py, encoding="utf-8")

    platform_tag = _wheel_platform()
    env = os.environ.copy()
    env["CPPGRAPH_WHEEL_PLAT"] = platform_tag

    cmd = [
        sys.executable,
        "-m",
        "pip",
        "wheel",
        str(stage),
        "-w",
        str(dist_dir),
        "--no-deps",
    ]
    if args.no_build_isolation:
        cmd.append("--no-build-isolation")
    print("building:", " ".join(cmd))
    subprocess.run(cmd, check=True, env=env)

    pattern = f"cppgraph-{version}-*.whl"
    wheels = sorted(dist_dir.glob(pattern), key=lambda p: p.stat().st_mtime)
    if not wheels:
        print(f"error: no wheel matching {pattern} under {dist_dir}", file=sys.stderr)
        return 1
    wheel = wheels[-1]
    print("SHA256:", verify_wheel(wheel, version))
    size_mb = wheel.stat().st_size / (1024 * 1024)
    print()
    print(f"wheel: {wheel}")
    print(f"size:  {size_mb:.1f} MB")
    print(f"libclang: {libver} (bundled)")
    print()
    print("Install on a new Windows x64 machine with Python 3.11+:")
    print(f'  python -m pip install "{wheel}"')
    print("No separate libclang install is required.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
