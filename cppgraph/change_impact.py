"""Deterministic cppgraph adapter for CodeDiff change reports.

The adapter maps changed new-side line ranges to indexed symbol definitions,
then returns structured call-graph candidates.  It does not decide risk; the
skill/agent applies policy to the evidence.

Public entry point: analyze_change_report().
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .config import default_db_path
from .project import load_config
from .query import Query

SCHEMA_VERSION = 1

# Definitions/declarations that can be the thing a changed line belongs to.
SYMBOL_KINDS = (
    "function", "function_template", "method", "constructor", "destructor",
    "lambda", "class", "class_template", "struct", "union", "enum",
    "alias", "typedef", "field", "variable", "macro",
)
IMPACT_KINDS = ("calls", "registers", "overrides")


class ChangeImpactError(Exception):
    """Invalid input or unavailable index."""


def _as_ranges(value: Any, label: str) -> list[tuple[int, int]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ChangeImpactError(f"{label} must be a list of [start, end] pairs")
    out: list[tuple[int, int]] = []
    for pair in value:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ChangeImpactError(f"{label} must contain [start, end] pairs")
        start, end = int(pair[0]), int(pair[1])
        if start < 1 or end < start:
            raise ChangeImpactError(f"{label} has an invalid range: {pair!r}")
        out.append((start, end))
    return out


def _ranges_from_hunks(record: dict[str, Any]) -> list[tuple[int, int]]:
    """Fallback for a report that did not carry changed_ranges.new."""
    lines: list[int] = []
    for hunk in record.get("hunks") or []:
        for change in hunk.get("changes") or []:
            if change.get("kind") == "add" and change.get("new_line"):
                lines.append(int(change["new_line"]))
    if not lines:
        return []
    lines = sorted(set(lines))
    out: list[tuple[int, int]] = []
    start = previous = lines[0]
    for line in lines[1:]:
        if line == previous + 1:
            previous = line
            continue
        out.append((start, previous))
        start = previous = line
    out.append((start, previous))
    return out


def _changed_ranges(record: dict[str, Any]) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    ranges = record.get("changed_ranges")
    if isinstance(ranges, dict):
        new = _as_ranges(ranges.get("new"), "changed_ranges.new")
        old = _as_ranges(ranges.get("old"), "changed_ranges.old")
        return new, old
    return _ranges_from_hunks(record), []


def load_diff_report(path: str) -> dict[str, Any]:
    """Read a CodeDiff JSON report from a file, or stdin when path is '-'."""
    try:
        if path == "-":
            text = sys.stdin.read()
            source = "stdin"
        else:
            text = Path(path).read_text(encoding="utf-8-sig")
            source = str(Path(path))
    except OSError as exc:
        raise ChangeImpactError(f"cannot read diff report {path}: {exc}") from exc
    try:
        report = json.loads(text)
    except Exception as exc:
        raise ChangeImpactError(f"diff report {source} is not valid JSON: {exc}") from exc
    if not isinstance(report, dict):
        raise ChangeImpactError("diff report must be a JSON object")
    return report


def _rel(project: str, path: str) -> str:
    try:
        return Path(os.path.relpath(path, project)).as_posix()
    except (ValueError, OSError):
        return str(path).replace("\\", "/")


def _node_ref(node: dict[str, Any], project: str) -> dict[str, Any]:
    return {
        "id": node.get("id", ""),
        "name": node.get("name", ""),
        "qualified": node.get("qualified") or node.get("name", ""),
        "kind": node.get("kind", ""),
        "signature": node.get("sig", ""),
        "file": _rel(project, node.get("file", "")),
        "line": int(node.get("line") or 0),
        "end_line": int(node.get("end_line") or node.get("line") or 0),
        "is_def": bool(node.get("is_def")),
    }


def _merge_ranges(ranges):
    out = []
    for start, end in sorted(ranges):
        if out and start <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out


def _symbol_candidates(store, paths):
    """Read primary locations and header declarations once per diff."""
    grouped = {path: [] for path in paths}
    if not grouped:
        return grouped
    # A JSON array keeps one bind parameter even for very large diffs.
    params = (json.dumps(list(grouped)),)
    for row in store.con.execute(
            "SELECT * FROM nodes WHERE file IN (SELECT value FROM json_each(?))", params):
        if row["kind"] in SYMBOL_KINDS:
            grouped[row["file"]].append((dict(row), "nodes"))
    for row in store.con.execute(
            "SELECT n.*, v.payload FROM node_variants v JOIN nodes n ON n.id=v.node_id "
            "WHERE json_extract(v.payload,'$.file') IN (SELECT value FROM json_each(?))", params):
        node = dict(row)
        record = json.loads(node.pop("payload"))
        if record.get("kind") in SYMBOL_KINDS:
            node.update({k: record[k] for k in node if k != "id" and k in record})
            grouped[node["file"]].append((node, "variant"))
    return grouped


def _match_symbols(candidates, ranges):
    ranges = _merge_ranges(ranges)
    matched: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for candidate, origin in candidates:
        node = candidate.copy()
        key = (node.get("id"), node.get("file"), int(node.get("line") or 0),
               int(node.get("end_line") or 0), int(node.get("is_def") or 0))
        if key in seen:
            continue
        seen.add(key)
        overlaps = []
        for start, end in ranges:
            lo, hi = max(start, node["line"]), min(end, node["end_line"])
            if lo <= hi:
                overlaps.append([lo, hi])
        if not overlaps:
            continue
        node["_ranges"] = overlaps
        node["_count"] = sum(b - a + 1 for a, b in overlaps)
        preview = []
        for a, b in overlaps:
            preview.extend(range(a, min(b + 1, a + 256 - len(preview))))
            if len(preview) == 256:
                break
        node["_changed_lines"] = preview
        node["_origin"] = origin
        matched.append(node)
    # Later starts and shorter spans with the same start come first.
    # Equal spans (e.g. overloads on one line) must not enclose each other.
    spans = {(node["line"], node["end_line"]) for node in matched}
    inner = set()
    min_end = None
    for start, end in sorted(spans, key=lambda pair: (-pair[0], pair[1])):
        if min_end is None or end < min_end:
            inner.add((start, end))
            min_end = end
    for node in matched:
        node["_innermost"] = (node["line"], node["end_line"]) in inner
    return matched

def _unmapped_ranges(ranges: Sequence[tuple[int, int]], matched: Sequence[dict[str, Any]]) -> list[list[int]]:
    covered = iter(_merge_ranges(pair for node in matched for pair in node["_ranges"]))
    current = next(covered, None)
    missing = []
    for start, end in _merge_ranges(ranges):
        while current and current[0] <= end:
            if current[0] > start:
                missing.append([start, current[0] - 1])
            start = max(start, current[1] + 1)
            if current[1] > end:
                break
            current = next(covered, None)
        if start <= end:
            missing.append([start, end])
    return missing


def _impact_for(query: Query, node_id: str, depth: int, limit: int) -> dict[str, Any]:
    store = query.store
    project = query.project
    family = store.family([node_id])
    family_nodes = {n["id"]: n for n in store.get_nodes(family)}
    levels = (
        store.bfs(family, depth=depth, direction="reverse", kinds=IMPACT_KINDS)
        if depth > 0 else []
    )
    output_levels: list[dict[str, Any]] = []
    impacted: set[str] = set()
    truncated = False
    for level, rows in enumerate(levels, start=1):
        total = len(rows)
        chosen = rows if limit <= 0 else rows[:limit]
        via_ids = list(dict.fromkeys(item["via"] for item in chosen))
        via_nodes = {n["id"]: n for n in store.get_nodes(via_ids)}
        items: list[dict[str, Any]] = []
        for item in chosen:
            node = item["node"]
            impacted.add(node["id"])
            via = via_nodes.get(item["via"])
            items.append({
                "symbol": _node_ref(node, project),
                "via": _node_ref(via, project) if via else {"id": item["via"]},
                "edge_kind": item.get("edge_kind", ""),
                "site": {
                    "file": _rel(project, item.get("site_file", "")),
                    "line": int(item.get("site_line") or 0),
                    "column": int(item.get("site_col") or 0),
                },
                "confidence": float(item.get("confidence", 1.0)),
                "virtual": bool(item.get("virtual")),
                "family_match": bool(item.get("family_match")),
            })
        if total > len(chosen):
            truncated = True
        output_levels.append({
            "depth": level, "total": total, "returned": len(chosen), "items": items,
        })
    relatives = [
        _node_ref(family_nodes[nid], project)
        for nid in family if nid != node_id and nid in family_nodes
    ]
    return {
        "depth": depth,
        "levels": output_levels,
        "virtual_family": relatives,
        "impacted_symbol_count": len(impacted),
        "truncated": truncated,
    }


def analyze_change_report(
    report: dict[str, Any], *, project: str | os.PathLike[str] | None = None,
    db_path: str | os.PathLike[str] | None = None, depth: int = 2,
    limit: int = 30, max_symbols: int = 100,
) -> dict[str, Any]:
    """Map a CodeDiff report to cppgraph symbols and structured impact candidates."""
    if not isinstance(report, dict):
        raise ChangeImpactError("diff report must be a JSON object")
    if report.get("schema_version") != SCHEMA_VERSION:
        raise ChangeImpactError(
            f"unsupported CodeDiff schema_version {report.get('schema_version')!r}; "
            f"this cppgraph supports version {SCHEMA_VERSION}"
        )
    records = report.get("files")
    if not isinstance(records, list):
        raise ChangeImpactError("diff report field 'files' must be a list")
    if depth < 0:
        raise ChangeImpactError("--depth must be zero or greater")
    if max_symbols < 1:
        raise ChangeImpactError("--max-symbols must be at least 1")

    project_in = project if project is not None else report.get("root_new")
    if not project_in:
        raise ChangeImpactError("--project is required when the diff report has no root_new")
    project_path = os.path.abspath(os.fspath(project_in))
    if not os.path.isdir(project_path):
        raise ChangeImpactError(f"project directory does not exist: {project_path}")

    if db_path is None:
        cfg = load_config(project_path)
        chosen = cfg.get("db_path") or default_db_path(project_path)
        db_path = chosen
    db_file = os.path.abspath(os.fspath(db_path))
    if not os.path.isfile(db_file):
        raise ChangeImpactError(
            f"cppgraph index not found: {db_file}. Run cppgraph index for the new project first."
        )

    query = Query(db_file, project=project_path)
    store = query.store
    try:
        warnings: list[str] = []
        root_new = report.get("root_new")
        if root_new and os.path.normcase(os.path.abspath(os.fspath(root_new))) != os.path.normcase(project_path):
            warnings.append(
                "project argument differs from CodeDiff root_new; changed paths are resolved "
                "relative to --project"
            )
        file_entry: list[dict[str, Any]] = []
        all_symbols: list[dict[str, Any]] = []
        direct_count = 0
        indexed_for_includes: list[str] = []

        prepared = []
        for record in records:
            if not isinstance(record, dict):
                raise ChangeImpactError("each entry in 'files' must be an object")
            path_text = str(record.get("path", "")).replace("\\", "/").strip()
            if not path_text:
                raise ChangeImpactError("a diff file record has no path")
            path_obj = Path(path_text)
            if path_obj.is_absolute() or ".." in path_obj.parts:
                raise ChangeImpactError(f"diff path is outside the project: {path_text!r}")
            rel = path_obj.as_posix()
            status = str(record.get("status", "modified"))
            abs_file = os.path.abspath(os.path.join(project_path, *path_obj.parts))
            index_path = store.indexed_path(abs_file)
            indexed = store.file_row(index_path) is not None
            prepared.append((record, rel, status, index_path, indexed))

        candidates = _symbol_candidates(store, (
            path for _, _, status, path, indexed in prepared
            if indexed and status in ("added", "modified")))
        for record, rel, status, index_path, indexed in prepared:
            new_ranges, old_ranges = _changed_ranges(record)

            entry: dict[str, Any] = {
                "path": rel,
                "status": status,
                "indexed": bool(indexed),
                "changed_ranges": {
                    "old": [[a, b] for a, b in old_ranges],
                    "new": [[a, b] for a, b in new_ranges],
                },
                "changed_symbols": [],
                "enclosing_symbols": [],
                "unmapped_ranges": [[a, b] for a, b in new_ranges],
            }

            if status == "deleted":
                if indexed:
                    warnings.append(
                        f"deleted file still exists in the new index: {rel}; indexing is stale"
                    )
                else:
                    warnings.append(
                        f"deleted file is not resolved against the new index (baseline index not "
                        f"used in v0.1): {rel}"
                    )
                file_entry.append(entry)
                continue
            if status not in ("added", "modified"):
                warnings.append(f"unknown diff status {status!r} for {rel}; skipped symbol mapping")
                file_entry.append(entry)
                continue
            if not indexed:
                warnings.append(f"changed file is not in the cppgraph index: {rel}")
                file_entry.append(entry)
                continue

            indexed_for_includes.append(index_path)
            ranges_for_mapping = new_ranges
            basis = "changed_lines"
            if not ranges_for_mapping:
                # Deletion-only hunk: use its new-side context/anchor to find the enclosing symbol.
                probe: list[tuple[int, int]] = []
                for hunk in record.get("hunks") or []:
                    try:
                        ns = int(hunk.get("new_start") or 0)
                        nl = int(hunk.get("new_lines") or 0)
                    except (TypeError, ValueError):
                        continue
                    if nl > 0 and ns > 0:
                        probe.append((ns, ns + nl - 1))
                    elif ns > 0:
                        probe.append((ns, ns))
                if probe:
                    ranges_for_mapping = probe
                    basis = "hunk_context"
                    warnings.append(
                        f"no new-side changed lines in {rel}; symbols were guessed from hunk context"
                    )

            matched = _match_symbols(candidates[index_path], ranges_for_mapping)
            if not matched:
                if ranges_for_mapping:
                    warnings.append(f"no indexed symbol covers changed lines in {rel}")
            entry["unmapped_ranges"] = _unmapped_ranges(ranges_for_mapping, matched)

            for node in matched:
                innermost = bool(node["_innermost"])
                entry["changed_symbols" if innermost else "enclosing_symbols"].append(node["id"])
                symbol_entry: dict[str, Any] = {
                    "id": node["id"],
                    "name": node["name"],
                    "qualified": node.get("qualified") or node["name"],
                    "kind": node["kind"],
                    "signature": node.get("sig", ""),
                    "file": rel,
                    "line": int(node["line"]),
                    "end_line": int(node["end_line"]),
                    "is_def": bool(node.get("is_def")),
                    "role": "direct" if innermost else "enclosing",
                    "basis": basis,
                    "changed_lines": [int(x) for x in node["_changed_lines"]],
                    "changed_line_ranges": node["_ranges"],
                    "changed_line_count": node["_count"],
                    "changed_lines_truncated": node["_count"] > len(node["_changed_lines"]),
                }
                all_symbols.append(symbol_entry)
                if innermost:
                    direct_count += 1
            file_entry.append(entry)

        # Compute reverse-call impact for direct symbols only, capped to keep
        # the agent payload bounded.
        processed = 0
        for symbol in all_symbols:
            if symbol["role"] != "direct":
                continue
            if processed >= max_symbols:
                warnings.append(
                    f"impact omitted for changed symbols after the first {max_symbols}; "
                    "raise --max-symbols to inspect more"
                )
                break
            symbol["impact"] = _impact_for(query, symbol["id"], depth, limit)
            processed += 1

        info = store.affected_files(indexed_for_includes) if indexed_for_includes else {
            "files": [], "tus": [], "tests": [], "paths": {}
        }
        cap = limit if limit > 0 else None
        include_paths = {}
        for tu, steps in list(info.get("paths", {}).items())[:cap]:
            include_paths[_rel(project_path, tu)] = [
                {"file": _rel(project_path, src), "line": int(line),
                 "includes": _rel(project_path, dst)} for src, line, dst in steps
            ]
        affected = {
            "changed_files": [_rel(project_path, p) for p in indexed_for_includes],
            "dependents_total": len(info.get("files", [])),
            "dependents": [_rel(project_path, p) for p in info.get("files", [])][:cap],
            "tests_total": len(info.get("tests", [])),
            "tests": [_rel(project_path, p) for p in info.get("tests", [])][:cap],
            "tus_total": len(info.get("tus", [])),
            "tus": [_rel(project_path, p) for p in info.get("tus", [])][:cap],
            "include_paths": include_paths,
            "truncated": any(len(info.get(k, [])) > (cap or len(info.get(k, [])))
                             for k in ("files", "tests", "tus")) or len(info.get("paths", {})) > (cap or len(info.get("paths", {}))),
        }

        direct = [s for s in all_symbols if s["role"] == "direct"]
        enclosing = [s for s in all_symbols if s["role"] == "enclosing"]
        changed_symbol_count = len(direct)
        impacted_ids: set[str] = set()
        for symbol in direct:
            impact = symbol.get("impact")
            if impact:
                for level in impact["levels"]:
                    impacted_ids.update(item["symbol"]["id"] for item in level["items"])
        summary = {
            "diff_files": len(records),
            "indexed_changed_files": len(indexed_for_includes),
            "unindexed_changed_files": sum(1 for e in file_entry if not e["indexed"] and e["status"] != "deleted"),
            "changed_symbols": changed_symbol_count,
            "enclosing_symbols": len(enclosing),
            "impacted_symbols": len(impacted_ids),
            "affected_dependents": affected["dependents_total"],
            "affected_tests": affected["tests_total"],
            "affected_tus": affected["tus_total"],
            "warnings": len(warnings),
        }
        return {
            "schema_version": SCHEMA_VERSION,
            "tool": {"name": "cppgraph-change-impact", "version": __version__},
            "project": Path(project_path).resolve().as_posix(),
            "db": Path(db_file).resolve().as_posix(),
            "diff": {
                "schema_version": report.get("schema_version"),
                "root_old": report.get("root_old"),
                "root_new": root_new,
                "summary": report.get("summary", {}),
            },
            "depth": depth,
            "incomplete_units": int(store.meta_get("incomplete_units") or 0),
            "coverage_note": query._coverage_note(),
            "files": file_entry,
            "symbols": all_symbols,
            "affected": affected,
            "summary": summary,
            "warnings": warnings,
        }
    finally:
        query.close()


def render_text(result: dict[str, Any]) -> str:
    """Small human-readable rendering of the same facts as the JSON output."""
    lines: list[str] = []
    lines.append(f"Project: {result['project']}")
    lines.append(f"Diff files: {result['summary']['diff_files']} "
                 f"(indexed: {result['summary']['indexed_changed_files']})")
    direct = [s for s in result["symbols"] if s["role"] == "direct"]
    lines.append(f"Changed symbols: {len(direct)}")
    for symbol in direct:
        lines.append(f"  - {symbol['qualified']} [{symbol['kind']}]  "
                     f"{symbol['file']}:{symbol['line']}-{symbol['end_line']}  "
                     f"(changed lines: {', '.join(str(a) if a == b else f'{a}-{b}' for a, b in symbol['changed_line_ranges'])}, "
                     f"basis: {symbol['basis']})")
        impact = symbol.get("impact")
        if not impact:
            lines.append("    impact: not computed")
            continue
        for level in impact["levels"]:
            if not level["items"]:
                continue
            lines.append(f"    [depth {level['depth']}] {level['total']} candidate(s)")
            for item in level["items"]:
                node = item["symbol"]
                site = item["site"]
                lines.append(f"      - {node['qualified']} [{node['kind']}]  "
                             f"{node['file']}:{node['line']} -> via "
                             f"{item['via'].get('qualified', '?')} "
                             f"({item['edge_kind']} at {site['file']}:{site['line']})")
        if impact.get("truncated"):
            lines.append("    ... impact list truncated; raise --limit for more")
    lines.append(f"Include-level dependents: {result['summary']['affected_dependents']}")
    lines.append(f"Affected tests: {result['summary']['affected_tests']}")
    lines.append(f"Affected TUs: {result['summary']['affected_tus']}")
    if result.get("warnings"):
        lines.append("Warnings:")
        lines.extend("  - " + warning for warning in result["warnings"])
    lines.append("")
    lines.append(result.get("coverage_note", ""))
    return "\n".join(lines) + "\n"
