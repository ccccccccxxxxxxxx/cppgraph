from __future__ import annotations

import json
import os
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import is_under

SOURCE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".c++"}
_CXX_SUFFIXES = {".cc", ".cpp", ".cxx", ".c++"}
_SKIP_DIRS = {".git", ".svn", ".codegraph", ".cppgraph"}


@dataclass
class KeilTarget:
    name: str
    include_paths: list[str]
    defines: list[str]
    misc: str
    files: list[str]
    uvprojx: str


def find_uvprojx(project: str) -> str | None:
    project_path = Path(project).resolve()
    candidates: list[Path] = []
    for p in project_path.rglob("*.uvprojx"):
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        candidates.append(p)
    if not candidates:
        return None

    def score(p: Path) -> tuple[int, int]:
        try:
            n = len(ET.parse(p).getroot().findall(".//FilePath"))
        except Exception:
            n = 0
        return (n, 1 if "USER" in p.parts else 0)

    candidates.sort(key=score, reverse=True)
    return str(candidates[0])


def parse_targets(uvprojx: str, project: str) -> list[KeilTarget]:
    project_path = Path(project).resolve()
    uvp = Path(uvprojx).resolve()
    base = uvp.parent
    root = ET.parse(uvp).getroot()
    out: list[KeilTarget] = []
    for target in root.findall(".//Target"):
        name = (target.findtext("TargetName") or "").strip()
        cads = target.find("./TargetOption/TargetArmAds/Cads")
        if cads is None:
            continue
        controls = cads.find("./VariousControls")
        if controls is None:
            continue
        inc_text = controls.findtext("IncludePath") or ""
        def_text = controls.findtext("Define") or ""
        misc = controls.findtext("MiscControls") or ""

        includes: list[str] = []
        for raw in inc_text.split(";"):
            raw = raw.strip().strip('"')
            if not raw:
                continue
            p = Path(raw)
            if not p.is_absolute():
                p = base / p
            try:
                p = p.resolve()
            except OSError:
                continue
            if p.is_dir() and is_under(str(p), str(project_path)):
                includes.append(str(p))
        # Keep the order, drop duplicates.
        includes = list(dict.fromkeys(includes))

        defines = [d.strip() for d in def_text.split(",") if d.strip()]

        files: list[str] = []
        for node in target.findall(".//FilePath"):
            if not node.text:
                continue
            raw = node.text.strip().strip('"')
            p = Path(raw)
            if p.suffix.lower() not in SOURCE_SUFFIXES:
                continue
            if not p.is_absolute():
                p = base / p
            try:
                p = p.resolve()
            except OSError:
                continue
            if p.is_file() and is_under(str(p), str(project_path)):
                files.append(str(p))
        files = list(dict.fromkeys(files))
        if files:
            out.append(
                KeilTarget(
                    name=name or uvp.stem,
                    include_paths=includes,
                    defines=defines,
                    misc=misc,
                    files=files,
                    uvprojx=str(uvp),
                )
            )
    return out


def _toolchain_includes(toolroot: Path, target: str) -> list[str]:
    found: list[str] = []
    # GCC's include dir first: its stdint.h uses #include_next to reach the
    # target/newlib copy.  Putting newlib first makes #include_next skip it.
    gcc_dir = toolroot / "lib" / "gcc" / target
    if gcc_dir.is_dir():
        for p in sorted(gcc_dir.glob("*/include")):
            if p.is_dir():
                found.append(str(p.resolve()))
    p = toolroot / target / "include"
    if p.is_dir():
        found.append(str(p.resolve()))
    return found


def find_arm_toolchain() -> dict[str, Any] | None:
    candidates: list[Path] = []
    env = os.environ.get("ARM_GCC_BIN") or os.environ.get("ARM_GCC_PATH")
    if env:
        p = Path(env)
        if p.is_file():
            candidates.append(p)
        elif p.is_dir():
            candidates += [p / "arm-none-eabi-g++.exe", p / "arm-none-eabi-gcc.exe"]
    for name in ("arm-none-eabi-g++.exe", "arm-none-eabi-gcc.exe", "arm-none-eabi-g++", "arm-none-eabi-gcc"):
        hit = shutil.which(name)
        if hit:
            candidates.append(Path(hit))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        base = Path(local) / "stm32cube" / "bundles" / "gnu-tools-for-stm32"
        if base.is_dir():
            for bin_dir in sorted(base.glob("*/bin")):
                candidates += [bin_dir / "arm-none-eabi-g++.exe", bin_dir / "arm-none-eabi-gcc.exe"]
    for cand in candidates:
        try:
            if not cand.is_file():
                continue
            toolroot = cand.resolve().parent.parent
            includes = _toolchain_includes(toolroot, "arm-none-eabi")
            if includes:
                return {
                    "exe": str(cand.resolve()),
                    "toolroot": str(toolroot),
                    "includes": includes,
                }
        except OSError:
            continue
    return None


def _project_header_dirs(project: str) -> list[str]:
    """Fallback include dirs for headers that the Keil include list misses.

    Legacy Keil projects sometimes reference a header (e.g. keyboard.h) whose
    directory was added to the source group but never to IncludePath.  Adding
    every project header directory *after* the target's own include paths is a
    safe fallback: the Keil order still wins, and only otherwise-missing
    headers resolve through it.
    """
    project_path = Path(project).resolve()
    dirs: list[str] = []
    for p in project_path.rglob("*.h"):
        if any(part in _SKIP_DIRS for part in p.parts):
            continue
        try:
            dirs.append(str(p.parent.resolve()))
        except OSError:
            continue
    return list(dict.fromkeys(dirs))


def _arguments(target: KeilTarget, source: str, project: str, toolchain: dict[str, Any] | None) -> list[str]:
    suffix = Path(source).suffix.lower()
    std = "-std=gnu++17" if suffix in _CXX_SUFFIXES else "-std=gnu11"
    args: list[str] = [
        "clang",
        "--target=arm-none-eabi",
        std,
        "-mcpu=cortex-m4",
        "-mfpu=fpv4-sp-d16",
        "-mfloat-abi=hard",
        "-mthumb",
    ]
    if toolchain:
        for inc in toolchain.get("includes", []):
            args += ["-isystem", inc]
    for define in target.defines:
        # ARMCC's __CC_ARM selects CMSIS' armcc intrinsics, which libclang cannot
        # parse.  Leave it undefined so clang takes the __GNUC__ branch.
        if define == "__CC_ARM" or define.startswith("__CC_ARM="):
            continue
        args.append("-D" + define)
    args += ["-I", project]
    for inc in target.include_paths:
        args += ["-I", inc]
    args += ["-c", source]
    return args


def generate_keil_compdb(
    project: str,
    uvprojx: str | None = None,
    target_name: str | None = None,
    out: str | None = None,
    as_json: bool = False,
) -> tuple[dict[str, Any], str]:
    """Return (summary, json_text_or_output_path)."""
    project = os.path.abspath(project)
    if not os.path.isdir(project):
        raise RuntimeError(f"project directory not found: {project}")
    uvp = os.path.abspath(uvprojx) if uvprojx else find_uvprojx(project)
    if not uvp or not os.path.isfile(uvp):
        raise RuntimeError(f"no .uvprojx found under {project}")
    targets = parse_targets(uvp, project)
    if not targets:
        raise RuntimeError(f"no C/C++ files found in {uvp}")
    chosen: KeilTarget | None = None
    if target_name:
        chosen = next((t for t in targets if t.name == target_name), None)
        if chosen is None:
            names = ", ".join(t.name for t in targets)
            raise RuntimeError(f"target {target_name!r} not found; available: {names}")
    else:
        chosen = targets[0]
    fallback_dirs = [
        d for d in _project_header_dirs(project) if d not in chosen.include_paths
    ]
    chosen.include_paths = list(dict.fromkeys(chosen.include_paths + fallback_dirs))
    toolchain = find_arm_toolchain()
    entries = [
        {
            "directory": str(Path(uvp).parent),
            "file": source,
            "arguments": _arguments(chosen, source, project, toolchain),
        }
        for source in chosen.files
    ]
    summary = {
        "project": project,
        "uvprojx": uvp,
        "target": chosen.name,
        "targets": [t.name for t in targets],
        "sources": len(entries),
        "include_paths": len(chosen.include_paths),
        "fallback_include_paths": len(fallback_dirs),
        "defines": chosen.defines,
        "toolchain": toolchain["exe"] if toolchain else None,
        "toolchain_includes": toolchain["includes"] if toolchain else [],
    }
    text = json.dumps(entries, indent=2, ensure_ascii=False) + "\n"
    if as_json:
        return summary, text
    out_path = os.path.abspath(out) if out else os.path.join(project, ".cppgraph", "compile_commands.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, out_path)
    summary["out"] = out_path
    return summary, out_path
