from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .config import (
    DEFAULT_EXCLUDE_DIRS,
    EXTRA_SOURCE_SKIP_DIRS,
    is_cxx_source,
    is_under,
    rel_to,
)

# Flags that have no effect on the AST (or are actively harmful to libclang).
_DROP_EXACT = {
    "-c", "/c", "-S", "/S", "-E", "/E",
    "-M", "-MM", "-MD", "-MMD", "-MP", "-MG",
    "-shared", "-static", "-pie", "-no-pie",
    "-nostdlib", "-nodefaultlibs", "-nostartfiles",
    "-flto", "-fno-lto", "-pipe", "-save-temps", "-gsplit-dwarf",
    "-fstack-usage", "-fdata-sections", "-ffunction-sections",
    "-g", "-g0", "-g1", "-g2", "-g3", "-ggdb", "-gdwarf-4", "-gdwarf-5",
    "-O0", "-O1", "-O2", "-O3", "-Os", "-Og", "-Ofast",
    "--coverage", "-fprofile-arcs", "-ftest-coverage",
    "/nologo", "/FC", "/FS", "/Gm", "/GL", "/MP",
    "/ZI", "/Zi", "/Z7", "/Fd", "/LD", "/LDd", "/MD", "/MDd", "/MT", "/MTd",
    "/analyze", "/permissive-", "/sdl", "/utf-8", "/showIncludes",
    "/sourceDependencies", "/Qspectre",
}

# MSVC options that take a separate value (we drop both).
_MSVC_VALUE_FLAGS = {"/Fo", "/Fe", "/Fd", "/Fp", "/Fa", "/Yc", "/Yu", "/Fm", "/Fi"}
# GCC/Clang options whose value is a path we must absolutize.
_PATH_FLAGS = ("-I", "-isystem", "-iquote", "-idirafter", "-include", "-imacros", "-isysroot", "-cxx-isystem")


@dataclass
class CompileEntry:
    directory: str
    file: str
    args: list[str]
    compiler: str = ""
    target: str | None = None
    warnings: list[str] = field(default_factory=list)
    synthetic: bool = False
    source_set: str = ""

    @property
    def args_digest(self) -> str:
        return hashlib.sha256("\0".join(self.args).encode("utf-8", "replace")).hexdigest()[:24]


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def split_windows_command(command: str) -> list[str]:
    """Split a Windows command line without invoking a shell.

    libclang's own compilation-database reader has surprising behaviour around
    Windows quoting and backslashes, so we parse the JSON ourselves.
    """
    args: list[str] = []
    cur: list[str] = []
    in_quotes = False
    for ch in command:
        if ch == '"':
            in_quotes = not in_quotes
        elif ch.isspace() and not in_quotes:
            if cur:
                args.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        args.append("".join(cur))
    return args


def _abs_path(value: str, directory: str) -> str:
    value = _strip_quotes(value)
    if not value:
        return value
    # Keep clang's special "=" forms working: -I=dir is not standard, but
    # -isystem=dir appears in some CMake exports.
    if value.startswith("="):
        value = value[1:]
    if os.path.isabs(value):
        return os.path.normpath(value)
    return os.path.normpath(os.path.join(directory, value))


def _looks_like_compiler(arg: str) -> bool:
    name = os.path.basename(_strip_quotes(arg)).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    if name in {"cl", "clang-cl", "clang", "clang++", "gcc", "g++", "cc", "c++"}:
        return True
    return bool(re.search(r"(gcc|g\+\+|clang\+\+|clang)(-\d+(\.\d+)*)?$", name)) or "\\bin\\" in arg.lower()


def _compiler_target(compiler: str) -> str | None:
    name = os.path.basename(_strip_quotes(compiler)).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    m = re.match(r"^(.*?)-(gcc|g\+\+|clang|clang\+\+)(?:-\d+(?:\.\d+)*)?$", name)
    if not m:
        return None
    prefix = m.group(1)
    if not prefix or "-" not in prefix:
        return None
    return prefix


def _is_msvc(compiler: str) -> bool:
    name = os.path.basename(_strip_quotes(compiler)).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    return name in {"cl", "clang-cl"}


def _translate_std(value: str) -> str:
    v = value.lower()
    if v == "c++latest":
        return "-std=c++2b"
    if v.startswith("c++"):
        return "-std=" + v
    if v.startswith("gnu++"):
        return "-std=" + v
    return "-std=" + v


def _normalize_args(
    raw: list[str],
    directory: str,
    compiler_hint: str,
) -> tuple[list[str], str, str | None, list[str]]:
    warnings: list[str] = []
    args = [_strip_quotes(a) for a in raw if a != ""]
    compiler = compiler_hint
    if args and _looks_like_compiler(args[0]):
        compiler = args[0]
        args = args[1:]

    out: list[str] = []
    i = 0
    n = len(args)
    seen_target = False
    while i < n:
        a = args[i]
        low = a.lower()

        # Response file: CMake sometimes uses @file.  Do not guess its
        # contents; record it so status/doctor can surface the gap.
        if a.startswith("@"):
            warnings.append(f"response file ignored: {a}")
            i += 1
            continue

        # Options taking a separate value, which we drop entirely.
        if a in {"-o", "-MF", "-MT", "-MQ", "-T", "-Xlinker", "-u", "-L", "-l"}:
            i += 2
            continue
        if a.startswith(("-o", "-MF", "-MT", "-MQ", "-T", "-L", "-l")) and a not in ("-ldl", "-lm"):
            i += 1
            continue
        if a in _DROP_EXACT:
            i += 1
            continue
        if a.startswith(("-Wl,", "-Wp,", "-fuse-ld=", "-fprofile-", "-fcoverage-")):
            i += 1
            continue

        # ---- MSVC-style flags -------------------------------------------
        if a.startswith("/") and a != "/":
            if low in {"/link"}:
                break
            if low.startswith("/link"):
                break
            if low.startswith("/std:"):
                out.append(_translate_std(a.split(":", 1)[1]))
                i += 1
                continue
            if low in {"/tp"}:
                out.extend(["-x", "c++"])
                i += 1
                continue
            if low in {"/tc"}:
                out.extend(["-x", "c"])
                i += 1
                continue
            if low in {"/gr"}:
                out.append("-frtti")
                i += 1
                continue
            if low == "/gr-":
                out.append("-fno-rtti")
                i += 1
                continue
            if low in {"/ehsc", "/eha"}:
                out.append("-fexceptions")
                i += 1
                continue
            if low.startswith("/eh"):
                i += 1
                continue
            if low.startswith("/arch:"):
                arch = low.split(":", 1)[1]
                mapping = {"avx2": "-mavx2", "avx": "-mavx", "sse2": "-msse2", "sse": "-msse"}
                if arch in mapping:
                    out.append(mapping[arch])
                i += 1
                continue
            if low.startswith("/i") and not low.startswith(("/include", "/interface")):
                val = a[2:]
                if val:
                    out.append("-I" + _abs_path(val, directory))
                    i += 1
                elif i + 1 < n:
                    out.append("-I" + _abs_path(args[i + 1], directory))
                    i += 2
                else:
                    i += 1
                continue
            if low.startswith("/d") and not low.startswith(("/debug", "/d1", "/driver")):
                val = a[2:]
                if val:
                    out.append("-D" + val)
                    i += 1
                elif i + 1 < n:
                    out.append("-D" + args[i + 1])
                    i += 2
                else:
                    i += 1
                continue
            if low.startswith("/u") and not low.startswith(("/utf", "/use")):
                val = a[2:]
                if val:
                    out.append("-U" + val)
                    i += 1
                elif i + 1 < n:
                    out.append("-U" + args[i + 1])
                    i += 2
                else:
                    i += 1
                continue
            if low.startswith("/fi"):
                val = a[3:]
                if val:
                    out.append("-include")
                    out.append(_abs_path(val, directory))
                    i += 1
                elif i + 1 < n:
                    out.append("-include")
                    out.append(_abs_path(args[i + 1], directory))
                    i += 2
                else:
                    i += 1
                continue
            # Any other /Flag is a codegen, warning or linker option.
            if low in _MSVC_VALUE_FLAGS:
                i += 2
                continue
            i += 1
            continue

        # ---- GCC/Clang-style flags --------------------------------------
        if a == "--target" and i + 1 < n:
            seen_target = True
            out.extend([a, args[i + 1]])
            i += 2
            continue
        if low.startswith("--target=") or low.startswith("-target"):
            seen_target = True
            out.append(a)
            i += 1
            continue
        if a in {"-x", "-isysroot"} and i + 1 < n:
            out.extend([a, args[i + 1] if a == "-x" else _abs_path(args[i + 1], directory)])
            i += 2
            continue
        # -isystem=dir / -iquote=dir
        matched = False
        for flag in _PATH_FLAGS:
            if a == flag:
                if i + 1 < n:
                    out.extend([flag, _abs_path(args[i + 1], directory)])
                    i += 2
                else:
                    i += 1
                matched = True
                break
            if a.startswith(flag + "="):
                out.extend([flag, _abs_path(a[len(flag) + 1 :], directory)])
                i += 1
                matched = True
                break
            if a.startswith(flag) and a != flag and not a.startswith(flag + "-"):
                out.extend([flag, _abs_path(a[len(flag) :], directory)])
                i += 1
                matched = True
                break
        if matched:
            continue

        if a == "-isystem" and i + 1 < n:
            out.extend([a, _abs_path(args[i + 1], directory)])
            i += 2
            continue

        out.append(a)
        i += 1

    target = _compiler_target(compiler)
    if target and not seen_target:
        out.insert(0, f"--target={target}")

    # GCC's own headers (stdint.h, stddef.h, ...) are not listed in CMake's
    # compile_commands.json for cross toolchains.  Without them libclang cannot
    # parse even trivial translation units.
    for inc in _gcc_system_include_dirs(compiler, target):
        flag = f"-isystem{inc}" if " " not in inc else None
        if flag is None:
            out.extend(["-isystem", inc])
        else:
            out.append(flag)

    if _is_msvc(compiler):
        out.extend(["-fms-extensions", "-fms-compatibility"])

    return out, compiler, target, warnings


def _gcc_system_include_dirs(compiler: str, target: str | None) -> list[str]:
    if not target:
        return []
    exe = _strip_quotes(compiler)
    if not os.path.isabs(exe):
        found = shutil.which(exe)
        exe = found or exe
    exe_path = Path(exe)
    if not exe_path.is_absolute():
        return []
    bin_dir = exe_path.parent
    if bin_dir.name.lower() != "bin":
        return []
    toolroot = bin_dir.parent
    dirs: list[str] = []

    def add(p: Path) -> None:
        if p.is_dir():
            s = str(p.resolve())
            if s not in dirs:
                dirs.append(s)

    # GCC's own include dir must come BEFORE the target/newlib include:
    # lib/gcc/.../include/stdint.h uses #include_next, which searches the
    # remaining paths.  Xilinx SDK's GCC 8.2.0 otherwise reports
    # "'stdint.h' file not found" at .../lib/gcc/.../include/stdint.h.
    gcc_dir = toolroot / "lib" / "gcc" / target
    if gcc_dir.is_dir():
        for p in sorted(gcc_dir.glob("*/include")):
            add(p)
    add(toolroot / target / "include")
    # Some bundles keep the sysroot under the target directory.
    add(toolroot / target / "sysroot" / "usr" / "include")
    return dirs


def load_compile_db(path: str | os.PathLike[str], *, strict: bool = False) -> list[CompileEntry]:
    p = Path(path)
    if p.is_dir():
        p = p / "compile_commands.json"
    if not p.is_file():
        raise FileNotFoundError(f"compile_commands.json not found: {p}")
    raw = json.loads(p.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, list):
        raise ValueError(f"invalid compile_commands.json (expected a list): {p}")
    entries: list[CompileEntry] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        directory = item.get("directory") or str(p.parent)
        directory = os.path.normpath(os.path.abspath(directory))
        args_raw = item.get("arguments")
        if not isinstance(args_raw, list):
            command = item.get("command") or ""
            args_raw = split_windows_command(command)
        if not args_raw:
            continue
        file_val = item.get("file") or ""
        if not file_val:
            # Find the -c argument as a best effort.
            for idx, a in enumerate(args_raw):
                if a in {"-c", "/c"} and idx + 1 < len(args_raw):
                    file_val = args_raw[idx + 1]
                    break
        if not file_val:
            continue
        file_val = _abs_path(file_val, directory)
        compiler_hint = _strip_quotes(args_raw[0]) if args_raw else ""
        args, compiler, target, warnings = _normalize_args(args_raw, directory, compiler_hint)
        # The source file is the translation unit we ask libclang to parse; it
        # must not also appear as an argument, or clang treats it as a second
        # input and fails with TranslationUnitLoadError.
        file_norm = os.path.normcase(os.path.normpath(file_val))

        def _is_input_file(arg: str) -> bool:
            if not arg or arg.startswith("-"):
                return False
            try:
                return os.path.normcase(os.path.normpath(_abs_path(arg, directory))) == file_norm
            except Exception:
                return False

        args = [a for a in args if not _is_input_file(a)]
        if target is None:
            # Generated databases (e.g. the Keil converter) may name a generic
            # driver such as "clang" but pin the triple with --target=.
            for idx, arg in enumerate(args):
                if arg.startswith("--target="):
                    target = arg.split("=", 1)[1]
                    break
                if arg in ("--target", "-target") and idx + 1 < len(args):
                    target = args[idx + 1]
                    break
        entries.append(
            CompileEntry(
                directory=directory,
                file=file_val,
                args=args,
                compiler=compiler,
                target=target,
                warnings=warnings,
            )
        )
    if strict and len(entries) != len(raw):
        # Indexing treats absent entries as removals. Never silently discard
        # malformed rows when constructing that authoritative list.
        raise ValueError(f"{len(raw) - len(entries)} invalid compile command(s) in {p}")
    return entries


def find_compile_db(project: str | os.PathLike[str]) -> str | None:
    project = os.path.abspath(os.fspath(project))
    candidates = [
        os.path.join(project, "compile_commands.json"),
        os.path.join(project, "build", "compile_commands.json"),
    ]
    for pattern in (
        "build/*/compile_commands.json",
        "cmake-build-*/compile_commands.json",
        "out/*/compile_commands.json",
    ):
        candidates.extend(sorted(__import__("glob").glob(os.path.join(project, pattern))))
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def is_excluded_for_extra(
    path: str, project: str, patterns: list[str] | None = None
) -> bool:
    """Exclusion policy for explicitly selected supplemental sources.

    Unlike is_excluded(), this does not reject vendor/third_party/external/deps
    by default: selecting a source set is an explicit opt-in.  Tool/build/cache
    directories and user/global excludes still apply.
    """
    p = os.path.abspath(os.fspath(path))
    if any(part.lower() in EXTRA_SOURCE_SKIP_DIRS for part in Path(p).parts):
        return True
    if is_under(p, project):
        rel = rel_to(p, project)
    else:
        rel = Path(p).name
    for pat in patterns or []:
        pat = pat.replace("\\", "/").strip("/")
        if not pat:
            continue
        if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat + "/*"):
            return True
    return False


def is_excluded(path: str, project: str, patterns: list[str] | None = None) -> bool:
    rel = rel_to(path, project)
    parts = [p for p in rel.split("/") if p]
    if any(p in DEFAULT_EXCLUDE_DIRS for p in parts):
        return True
    for pat in patterns or []:
        pat = pat.replace("\\", "/").strip("/")
        if not pat:
            continue
        if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat + "/*"):
            return True
    return False


def select_entries(
    entries: list[CompileEntry],
    project: str,
    excludes: list[str] | None = None,
) -> list[CompileEntry]:
    selected: list[CompileEntry] = []
    seen: set[str] = set()
    for e in entries:
        if not is_cxx_source(e.file):
            continue
        if not is_under(e.file, project):
            continue
        if is_excluded(e.file, project, excludes):
            continue
        key = os.path.normcase(e.file)
        if key in seen:
            continue
        seen.add(key)
        selected.append(e)
    return selected
