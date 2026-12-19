"""Optional, explicitly trusted GCC probe. Never execute a database command."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess


def _run(driver, *flags):
    env = dict(os.environ, LC_ALL="C", LANG="C")
    result = subprocess.run([driver, *flags], input=b"", capture_output=True,
                            env=env, cwd=Path(driver).parent, timeout=20)
    if result.returncode:
        raise ValueError(f"GCC probe failed: {os.fsdecode(result.stderr[-600:])}")
    return result


def _probe_flags(entry):
    args = entry.args
    lang = "c" if Path(entry.file).suffix in (".c", ".i") else "c++"
    flags = []
    for i, arg in enumerate(args):
        if arg == "-x" and i + 1 < len(args):
            lang = args[i + 1]
        elif arg in ("-m32", "-m64", "-mthumb", "-marm", "-nostdinc", "-nostdinc++"):
            flags.append(arg)
        elif re.fullmatch(r"-m(?:cpu|arch|abi|fpu|float-abi|tune)=[\w.+:-]+", arg):
            flags.append(arg)
        elif arg.startswith("--sysroot=") and os.path.isabs(arg.partition("=")[2]):
            flags.append(arg)
        elif arg == "-isysroot" and i + 1 < len(args) and os.path.isabs(args[i + 1]):
            flags.extend((arg, args[i + 1]))
    if lang not in ("c", "c++"):
        raise ValueError(f"Unsupported language for GCC probe: {lang}")
    return ("-x", lang, *flags)


def align_gcc(entries, executable):
    path = Path(executable)
    if not path.is_absolute() or not path.is_file() or path.suffix.lower() in (".bat", ".cmd"):
        raise ValueError("--gcc-driver requires an absolute path to a trusted GCC executable")
    driver = str(path.resolve())
    triple = _run(driver, "-dumpmachine").stdout.decode("ascii").strip()
    if not re.fullmatch(r"[\w.-]+", triple):
        raise ValueError("Invalid GCC target")
    cache = {}
    for entry in entries:
        if entry.target and entry.target != triple:
            raise ValueError(f"GCC target {triple} conflicts with {entry.target} for {entry.file}")
        flags = _probe_flags(entry)
        if flags not in cache:
            log = os.fsdecode(_run(driver, *flags, "-E", "-v", "-").stderr)
            start = "#include <...> search starts here:"
            end = "End of search list."
            if start not in log or end not in log.split(start, 1)[1]:
                raise ValueError("Cannot determine GCC system header search order")
            paths = log.split(start, 1)[1].split(end, 1)[0].splitlines()
            cache[flags] = [p.strip() for p in paths if p.strip() and Path(p.strip()).is_dir()]
            if not cache[flags] and "-nostdinc" not in flags:
                raise ValueError("GCC reported no accessible system header directories")
        if not entry.target:
            entry.args.insert(0, "--target=" + triple)
            entry.target = triple
        # Suppress implicit host paths only after a successful probe.
        if "-nostdinc" not in entry.args:
            entry.args.append("-nostdinc")
        for directory in cache[flags]:
            entry.args.extend(("-isystem", directory))
    return driver
