"""Bounded parser slots. Workers publish atomic, retryable TU checkpoints."""
from __future__ import annotations

import ctypes
import hashlib
import json
import multiprocessing as mp
import os
import sqlite3
import time
import zlib
from contextlib import closing
from itertools import chain
from multiprocessing.connection import wait
from pathlib import Path

from . import extract


CHECKPOINT_BATCH = 8
WORKER_RESERVE = 256 << 20


def memory(pid):
    """Private commit on Windows, resident memory on Linux, bytes."""
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = ctypes.c_void_p(kernel.OpenProcess(0x410, False, pid))
        if not handle:
            return 0
        try:
            # PROCESS_MEMORY_COUNTERS_EX: two DWORDs followed by nine SIZE_Ts.
            buf = ctypes.create_string_buffer(8 + 9 * ctypes.sizeof(ctypes.c_size_t))
            counters = (ctypes.c_size_t * 9).from_buffer(buf, 8)
            if ctypes.windll.psapi.GetProcessMemoryInfo(handle, buf, len(buf)):
                return counters[-1]
        finally:
            kernel.CloseHandle(handle)
    else:
        try:
            return int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError, IndexError):
            pass
    return 0


def available():
    if os.name == "nt":
        status = (ctypes.c_uint64 * 8)()
        status[0] = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(status):
            return min(status[2], status[4])
    else:
        try:
            return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError, AttributeError):
            pass
    return 0


def stamp(path):
    stat = os.stat(path)
    return [stat.st_size, stat.st_mtime_ns]


def checkpoint(db, task, settings):
    key = hashlib.sha256(json.dumps([task, settings], sort_keys=True).encode()).hexdigest()
    return Path(db + ".resume") / (key + ".z")


def restore(path, task, journal):
    try:
        row = journal.execute("SELECT payload FROM completed WHERE key=?", (path.stem,)).fetchone()
        data = path.read_bytes() if path.exists() else row[0] if row else None
        if data is None:
            return None
        result, stamps = json.loads(zlib.decompress(data))
        if result["tu"] == task["tu"] and stamps and all(
                stamp(f) == value for f, value in stamps.items()):
            return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zlib.error):
        pass
    return None


def parse(task, path):
    start = time.time_ns()
    result = extract.parse_and_extract(task)
    # The primary nodes are a subset of node_records. Only ship the complete
    # declaration/definition set across the checkpoint boundary.
    if result.get("node_records"):
        result.pop("nodes", None)
    stamps = {}
    if not result.get("errors"):
        for f in set(result.get("files", ())) | {task["tu"]}:
            try:
                info = stamp(f)
            except OSError:
                stamps = {}
                break
            if info[1] >= start:
                stamps = {}
                break
            stamps[f] = info
    payload = zlib.compress(json.dumps([result, stamps], separators=(",", ":")).encode(), 1)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(payload)
    temp.replace(path)


def worker(pipe, args):
    extract.init_worker(*args)
    while True:
        try:
            task, path = pipe.recv()
        except EOFError:
            return
        try:
            parse(task, path)
        except Exception as exc:
            pipe.send((time.monotonic(), f"{type(exc).__name__}: {exc}"))
        else:
            pipe.send((time.monotonic(), None))


def stop(proc, pipe):
    pipe.close()
    if proc.is_alive():
        proc.terminate()
    proc.join()
    proc.close()


def scheduled(items, args, jobs, budget, timeout, progress, metrics):
    """One outstanding task per process, no result payloads on the IPC queue."""
    ctx = mp.get_context("spawn")
    slots = {}
    active = {}
    todo = iter(items)
    exhausted = False
    capacity = min(jobs, 60) if os.name == "nt" else jobs
    reserve = WORKER_RESERVE
    try:
        while not exhausted or active:
            free = available()
            usage = {p: memory(proc.pid) for p, proc in slots.items()}
            total = memory(os.getpid()) + sum(usage.values())
            metrics["peak_bytes"] = max(metrics["peak_bytes"], total)
            headroom = min(budget - total, free - reserve if free else budget)
            if headroom < 0 and slots and not active:
                for pipe, proc in slots.items():
                    stop(proc, pipe)
                slots.clear()
                capacity = 1
                continue
            if not active and headroom < 0 and not slots:
                for item in todo:
                    yield item, "parser memory budget exhausted before starting workers"
                break
            if headroom < 0 and active:
                # Prefer retiring idle workers. Retry interrupted work with
                # fewer concurrent parsers, never spin on an oversized TU.
                pipe = max(slots, key=lambda p: (p not in active, usage[p]))
                stop(slots.pop(pipe), pipe)
                capacity = max(1, len(slots))
                progress.message(f"Memory pressure: reducing to {capacity} worker(s)")
                if pipe in active:
                    item, _ = active.pop(pipe)
                    if slots:
                        todo = chain([item], todo)
                        exhausted = False
                    else:
                        yield item, "parser memory budget exhausted"
                continue
            while not exhausted and len(active) < capacity:
                idle = next((p for p in slots if p not in active), None)
                if idle is None and active and headroom < reserve:
                    break
                item = next(todo, None)
                if item is None:
                    exhausted = True
                    break
                if idle is None:
                    idle, child = ctx.Pipe()
                    proc = ctx.Process(target=worker, args=(child, args))
                    try:
                        proc.start()
                    except OSError as exc:
                        idle.close()
                        if slots:
                            capacity = len(slots)
                            todo = chain([item], todo)
                            progress.message(f"Could not start worker, reducing to {capacity}: {exc}")
                            break
                        yield item, f"cannot start parser: {exc}"
                        continue
                    finally:
                        child.close()
                    slots[idle] = proc
                    headroom -= reserve
                try:
                    idle.send(item)
                except (EOFError, OSError):
                    stop(slots.pop(idle), idle)
                    yield item, "parser worker exited before accepting task"
                    continue
                active[idle] = item, time.monotonic()
            if not active:
                break
            interval = 0.25
            if timeout:
                remaining = min(t for _, t in active.values()) + timeout - time.monotonic()
                interval = min(interval, max(0, remaining))
            ready = wait(list(active), timeout=interval)
            for pipe in list(active):
                item, start = active[pipe]
                if pipe in ready:
                    try:
                        finished, error = pipe.recv()
                        if timeout and finished - start > timeout:
                            error = f"parser timed out after {timeout:g}s"
                    except (EOFError, OSError):
                        error = "parser worker exited unexpectedly"
                        stop(slots.pop(pipe), pipe)
                elif timeout and time.monotonic() - start > timeout:
                    error = f"parser timed out after {timeout:g}s"
                    stop(slots.pop(pipe), pipe)
                else:
                    continue
                del active[pipe]
                yield item, error
    finally:
        for pipe, proc in slots.items():
            stop(proc, pipe)


def stream(tasks, args, jobs, db, settings, budget, timeout, progress, metrics, paths, resume=True):
    if not tasks:
        return
    directory = Path(db + ".resume")
    directory.mkdir(exist_ok=True)
    journal_path = directory / "checkpoints.sqlite"
    if directory.is_symlink() or journal_path.is_symlink():
        raise RuntimeError(f"Refusing symlinked checkpoint path: {journal_path}")
    # Independent commits allow readers to keep using the last complete graph.
    with closing(sqlite3.connect(journal_path)) as journal:
        if journal.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name!='completed' LIMIT 1"
        ).fetchone():
            raise RuntimeError(f"Unrelated database at checkpoint path: {journal_path}")
        journal.execute("CREATE TABLE IF NOT EXISTS completed(key TEXT PRIMARY KEY, payload BLOB)")
        paths.append(journal_path)
        yield from _stream(tasks, args, jobs, db, settings, budget, timeout, progress,
                           metrics, paths, journal, resume)


def _stream(tasks, args, jobs, db, settings, budget, timeout, progress, metrics, paths, journal, resume):
    pending = dict.fromkeys(t["tu"] for t in tasks)
    total = len(tasks)
    progress.update("Parse", 0, total, next(iter(pending)))
    work = []
    for task in tasks:
        path = checkpoint(db, task, settings)
        paths.append(path)
        result = restore(path, task, journal) if resume else None
        if result is None:
            work.append((task, path))
        else:
            metrics["resumed"] += 1
            del pending[task["tu"]]
            progress.update("Parse", total - len(pending), total, next(iter(pending), ""))
            yield result
            del result
    if not work:
        return
    with closing(scheduled(work, args, jobs, budget, timeout, progress, metrics)) as parsed:
        yield from _consume(parsed, pending, total, progress, journal)


def _consume(parsed, pending, total, progress, journal):
    batch = []
    for (task, path), error in parsed:
        if error:
            result = {"tu": task["tu"], "errors": [error]}
        else:
            data = path.read_bytes()
            result, stamps = json.loads(zlib.decompress(data))
            if stamps:
                journal.execute("INSERT OR REPLACE INTO completed VALUES(?,?)", (path.stem, data))
                batch.append(path)
                if len(batch) >= CHECKPOINT_BATCH:
                    journal.commit()
                    for saved in batch:
                        saved.unlink(missing_ok=True)
                    batch.clear()
            else:
                path.unlink(missing_ok=True)
            del data
        del pending[task["tu"]]
        progress.update("Parse", total - len(pending), total, next(iter(pending), ""))
        yield result
        del result
    journal.commit()
