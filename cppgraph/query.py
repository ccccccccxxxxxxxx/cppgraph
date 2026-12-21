from __future__ import annotations

import os
import json
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .config import is_header, is_under, rel_to
from .store import Store
from .reports import DIAGNOSTIC_KIND, Reports, bounded

_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1")


def _short(text: str, limit: int) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Query(Reports):
    def __init__(self, db_path: str | os.PathLike[str], project: str | None = None):
        self.store = Store(db_path, create=False)
        self.project = os.path.abspath(project) if project else (self.store.meta_get("project") or "")
        self.db_path = os.path.abspath(os.fspath(db_path))
        self.source_encoding = ""
        self._synthetic_cache: set[str] | None = None
        if self.store.meta_get("build_target"):
            self.source_encoding = self.store.meta_get("source_encoding") or ""
        elif self.project:
            try:
                from .project import load_config

                self.source_encoding = str(
                    load_config(self.project).get("source_encoding") or ""
                ).strip().lower()
            except Exception:
                pass

    def close(self) -> None:
        self.store.close()

    # ------------------------------------------------------------------ format
    def _rel(self, path: str) -> str:
        if path and self.project and is_under(path, self.project):
            return rel_to(path, self.project)
        return path or "?"

    def _synthetic_paths(self) -> set[str]:
        if self._synthetic_cache is None:
            self._synthetic_cache = self.store.synthetic_paths()
        return self._synthetic_cache

    def _where(self, node: dict[str, Any]) -> str:
        path = node.get("file", "")
        suffix = ""
        if path and os.path.normcase(os.path.normpath(path)) in self._synthetic_paths():
            suffix = " [extra]"
        return f"{self._rel(path)}:{node.get('line', 0)}{suffix}"

    def _label(self, node: dict[str, Any] | None) -> str:
        if node is None:
            return "<missing>"
        name = node.get("qualified") or node.get("name") or "<anonymous>"
        return f"{name} [{node.get('kind', 'symbol')}]"

    def _one_line(self, node: dict[str, Any], sig: bool = False) -> str:
        s = f"{self._label(node)}  {self._where(node)}"
        if not node.get("is_def"):
            s += "  [decl]"
        if sig and node.get("sig"):
            s += f"  {_short(node['sig'], 120)}"
        return s

    @staticmethod
    def _declaration_note(nodes: list[dict[str, Any]]) -> str:
        if nodes and all(not n.get("is_def") for n in nodes):
            return (
                "note: only a declaration was indexed; no definition belongs to "
                "this compile DB. Check that its .c/.cpp is in compile_commands.json "
                "and not excluded."
            )
        return ""

    def _coverage_note(self):
        selected = int(self.store.meta_get("selected_units") or 0)
        incomplete = int(self.store.meta_get("incomplete_units") or 0)
        coverage = ""
        if selected:
            units, failed = self.store.con.execute(
                "SELECT count(*),sum(state='failed') FROM translation_units").fetchone()
            coverage = f" ({incomplete} partial/failed, {max(0, selected-units)} missing TUs)"
            if failed:
                coverage += ". Failed TUs may retain stale evidence"
        return ("Scope: indexed evidence only" + coverage + ". Missing edges do not rule out impact. "
                "Virtual dispatch, function pointers, templates, macros and missing TUs can hide paths. "
                "Registration does not prove invocation.")

    @staticmethod
    def _edge_tag(item):
        if item.get("edge_kind") == "registers":
            return " [registered]"
        if item.get("edge_kind") == "overrides":
            return " [override]"
        if item.get("family_match"):
            return " [inferred virtual family]"
        if item.get("virtual"):
            return " [virtual, runtime target uncertain]"
        if float(item.get("confidence", 1.0)) < 1:
            return " [inferred]"
        return " [direct]"

    def _resolve(self, symbol: str) -> tuple[list[dict[str, Any]], str | None]:
        nodes = self.store.resolve(symbol, limit=51)
        if not nodes:
            hint = self.store.search(symbol, 5)
            if hint:
                names = ", ".join(
                    (n.get("qualified") or n.get("name") or "?") for n in hint
                )
                return [], f"No exact match for {symbol!r}. Closest symbols: {names}. Impact unknown."
            return [], f"No symbol found for {symbol!r}. Impact unknown. Check index coverage."
        # A tag and a typedef can have the very same qualified name.
        kinds = {n["kind"] for n in nodes}
        if "typedef" in kinds and kinds.intersection({"struct", "union", "enum", "class"}):
            lines = [f'"{symbol}" matches {len(nodes)} symbols:']
            for n in nodes:
                selector = f"{n['kind']} {n['qualified'] or n['name']}"
                lines.append(f'- {self._one_line(n)}  use "{selector}"')
            return [], "\n".join(lines)
        if len({n["qualified"] for n in nodes}) < len(nodes):
            count = str(len(nodes)) if len(nodes) <= 50 else "50+"
            lines = [f'"{symbol}" matches {count} symbols. Select by signature or copy id:...']
            for n in nodes[:50]:
                lines.append(f'- {self._one_line(n)}  {n["sig"]}  id:{n["id"]}')
            return [], "\n".join(lines)
        return nodes, None

    # ------------------------------------------------------------------ tools
    def search(self, query: str, limit: int = 15) -> str:
        rows = self.store.search(query, limit)
        if not rows:
            return f'No symbols matching "{query}".'
        lines = [f'Symbols matching "{query}" ({len(rows)}):']
        for r in rows:
            lines.append(f"- {self._one_line(r, sig=True)}  id:{r['id']}")
        return "\n".join(lines)

    def node(self, symbol: str, *, include_diagnostics=True, max_chars=0) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return bounded(err, max_chars)
        if len(nodes) > 1:
            lines = [f'"{symbol}" matches {len(nodes)} symbols:']
            for n in nodes:
                lines.append(f"- {self._one_line(n, sig=True)}")
            lines.append("Use a more qualified name (e.g. Namespace::Class::method).")
            return bounded("\n".join(lines), max_chars)
        n = nodes[0]
        callers = self.store.neighbors([n["id"]], "reverse", ("calls", "registers"))
        callees = self.store.neighbors([n["id"]], "forward", ("calls",))
        lines = [
            self._label(n),
            f"  location: {self._where(n)}",
        ]
        if n.get("sig"):
            lines.append(f"  signature: {_short(n['sig'], 300)}")
        if not n.get("is_def"):
            lines.append("  [declaration only] no definition in the indexed compile units")
        lines.append(f"  id:{n['id']}")
        caller_groups = self._group_sites_by_node(callers)
        callee_groups = self._group_sites_by_node(callees)
        lines.append(f"  callers: {len(caller_groups)} symbol(s), {len(callers)} call site(s)")
        lines.append(f"  callees: {len(callee_groups)} symbol(s), {len(callees)} call site(s)")
        if not callers or not callees:
            lines.append("  Counts cover indexed edges only. Zero does not rule out impact.")

        def append_preview(groups, arrow, noun, command, flag):
            # Preview at most 6 caller/callee symbols; each shows at most 3 call sites.
            # Counts always describe the full result, not the truncated preview.
            for group in groups[:6]:
                node = group["node"]
                sites = group["items"]
                lines.append(
                    f"    {arrow} {self._label(node)}  {self._where(node)}  — "
                    f"{len(sites)} call site(s)"
                )
                for item in sites[:3]:
                    tag = self._edge_tag(item)
                    kind_text = "registration" if item.get("edge_kind") == "registers" else "call"
                    lines.append(
                        f"        via {kind_text} at {self._rel(item['site_file'])}:"
                        f"{item['site_line']}:{item['site_col']}{tag}"
                    )
                if len(sites) > 3:
                    lines.append(
                        f"        ... {len(sites) - 3} more call site(s) not shown; "
                        f"use {command} \"{symbol}\" {flag} id:{node['id']} --site-limit 0 to see all."
                    )
            if len(groups) > 6:
                lines.append(
                    f"    ... {len(groups) - 6} more {noun}(s) not shown; "
                    f"use {command} for the full list."
                )

        append_preview(caller_groups, "<-", "caller", "cppgraph_callers", "--caller")
        append_preview(callee_groups, "->", "callee", "cppgraph_callees", "--callee")
        if include_diagnostics:
            diagnostic = self.diagnostic_note(nodes)
            if diagnostic:
                lines.insert(1, diagnostic)
        note = self._declaration_note(nodes)
        if note:
            lines.append(note)
        return bounded("\n".join(lines), max_chars)

    def declarations(self, symbol: str, *, max_chars: int = 0) -> str:
        """List every indexed declaration/prototype site for a symbol."""
        nodes, err = self._resolve(symbol)
        if err:
            if err.startswith("No "):
                rts = self.store.find_ref_targets(symbol, 20)
                if rts:
                    if len(rts) > 1:
                        lines = [f"{symbol!r} matches {len(rts)} reference targets:"]
                        for t in rts:
                            qn = t.get("qualified") or t.get("name") or t.get("id")
                            lines.append(
                                f"- {qn} [{t.get('kind') or 'variable'}]  "
                                f"{t.get('refs', 0)} reference(s)  id:{t['id']}"
                            )
                        lines.append("Use a qualified name or id:<...> to select one.")
                        return bounded("\n".join(lines), max_chars)
                    from .ast_query import local_declaration_query
                    return local_declaration_query(self, rts[0], max_chars=max_chars)
            return bounded(err, max_chars)
        if not nodes:
            return bounded(f"No symbol found for '{symbol}'.", max_chars)
        lines: list[str] = []
        for n in nodes[:5]:
            records = self.store.node_variants(n["id"])
            decls = [r for r in records if not int(r.get("is_def") or 0)]
            defs = [r for r in records if int(r.get("is_def") or 0)]
            lines.append(f"Declarations of {self._label(n)}: "
                         f"{len(decls)} declaration(s), {len(defs)} definition(s)")
            if decls:
                for rec in decls:
                    sig = _short(str(rec.get("sig") or ""), 200)
                    lines.append(
                        f"  declaration: {self._rel(str(rec.get('file') or ''))}:"
                        f"{int(rec.get('line') or 0)}:{int(rec.get('col') or 0)}"
                        + (f"  {sig}" if sig else "")
                    )
            else:
                lines.append("  (no separate declaration or prototype indexed)")
            for rec in defs:
                lines.append(
                    f"  definition: {self._rel(str(rec.get('file') or ''))}:"
                    f"{int(rec.get('line') or 0)}:{int(rec.get('col') or 0)}"
                )
            if not defs:
                lines.append("  (no definition in the indexed compile units)")
            lines.append(f"  id:{n['id']}")
        return bounded("\n".join(lines), max_chars)

    @staticmethod
    def _count_nodes(items: Iterable[dict[str, Any]]) -> int:
        return len({i["node"]["id"] for i in items})

    @staticmethod
    def _group_sites_by_node(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        groups: list[dict[str, Any]] = []
        by_id: dict[str, dict[str, Any]] = {}
        for item in items:
            node = item["node"]
            nid = node["id"]
            group = by_id.get(nid)
            if group is None:
                group = {"node": node, "items": []}
                by_id[nid] = group
                groups.append(group)
            group["items"].append(item)
        return groups

    @staticmethod
    def _matches_node_selector(node: dict[str, Any], selector: str) -> bool:
        selector = selector.strip()
        if selector.startswith("id:"):
            return node.get("id") == selector[3:]
        return selector in (node.get("qualified") or "", node.get("name") or "")

    def _call_site_levels(self, ids, depth, reverse, kinds, relation):
        """BFS levels that keep every call-site edge for each newly reached node."""
        start = list(dict.fromkeys(ids))
        visited = set(start)
        frontier = start
        levels: list[list[dict[str, Any]]] = []
        for level in range(1, max(1, int(depth)) + 1):
            if not frontier or len(visited) >= 5000:
                break
            original = set(frontier)
            if reverse and relation in ("default", "all", "virtual"):
                frontier = self.store.caller_targets(frontier)
            found = self.store.neighbors(
                frontier, direction="reverse" if reverse else "forward",
                kinds=kinds, relation=relation,
            )
            level_rows: list[dict[str, Any]] = []
            nxt: list[str] = []
            new_ids: set[str] = set()
            for item in found:
                nid = item["node"]["id"]
                if nid in visited:
                    continue
                # Include every call-site row for nodes reached at this level.
                # Only the traversal frontier is de-duplicated, never the display.
                if nid not in new_ids:
                    new_ids.add(nid)
                    nxt.append(nid)
                item["family_match"] = item["via"] not in original
                item["depth"] = level
                level_rows.append(item)
            visited.update(new_ids)
            levels.append(level_rows)
            frontier = nxt
        return levels

    def _render_levels(
        self, title: str, root: list[dict[str, Any]], levels: list[list[dict[str, Any]]],
        limit: int, detail="normal", site_limit: int = 3, direction: str = "callers",
        symbol: str | None = None,
    ) -> str:
        lines = [title]
        if not levels or not any(levels):
            lines.append("  (none)")
            return "\n".join(lines)
        site_limit = max(0, int(site_limit))
        for depth, rows in enumerate(levels, start=1):
            if not rows:
                continue
            groups = self._group_sites_by_node(rows)
            lines.append(
                f"  [depth {depth}] {len(groups)} symbol(s), {len(rows)} call site(s)"
            )
            shown_groups = groups if limit <= 0 else groups[:limit]
            for group in shown_groups:
                node = group["node"]
                sites = group["items"]
                label = self._label(node)
                if detail == "full" and node.get("sig"):
                    label += "  " + _short(node["sig"], 200)
                if detail == "summary":
                    lines.append(f"  - {label}  {len(sites)} call site(s)")
                    continue
                lines.append(
                    f"  - {label}  {self._where(node)}  — {len(sites)} call site(s)"
                )
                visible = sites if site_limit == 0 else sites[:site_limit]
                for item in visible:
                    tag = self._edge_tag(item)
                    kind_text = "registration" if item.get("edge_kind") == "registers" else "call"
                    site = f"{self._rel(item['site_file'])}:{item['site_line']}:{item['site_col']}"
                    line = f"      via {kind_text} at {site}{tag}"
                    if depth > 1:
                        via_node = self.store.get_node(item.get("via"))
                        line += f"  (through {self._label(via_node)})"
                    lines.append(line)
                if len(visible) < len(sites):
                    flag = "--caller" if direction == "callers" else "--callee"
                    command = "cppgraph_callers" if direction == "callers" else "cppgraph_callees"
                    target_text = symbol or (root[0].get("qualified") or root[0].get("name") or "")
                    lines.append(
                        f"      ... {len(sites) - len(visible)} more call site(s) not shown; "
                        f"use {command} \"{target_text}\" {flag} id:{node['id']} --site-limit 0 to see all."
                    )
            if len(groups) > len(shown_groups):
                flag = "--caller" if direction == "callers" else "--callee"
                lines.append(
                    f"  ... {len(groups) - len(shown_groups)} more symbol(s) not shown; "
                    f"raise --limit or use {flag} to drill down."
                )
        return "\n".join(lines)

    def callers(self, symbol, depth=1, limit=25, **options):
        return self._relations(symbol, depth, limit, True, **options)

    def callees(self, symbol, depth=1, limit=25, **options):
        return self._relations(symbol, depth, limit, False, **options)

    def _relations(self, symbol, depth, limit, reverse, *, relation="default",
                   include_diagnostics=True, detail="normal", max_chars=0,
                   site_limit=3, caller=None, callee=None):
        nodes, err = self._resolve(symbol)
        if err:
            return bounded(err, max_chars)
        ids = [n["id"] for n in nodes]
        parts = []
        if include_diagnostics:
            parts.append(self.diagnostic_note(nodes))
        if relation == "candidate":
            parts.append("The candidate relation was removed: callable-flow evidence is no longer indexed. "
                         "Use cppgraph unresolved --category indirect to inspect indirect call sites.")
        elif relation == "indirect":
            if reverse:
                parts.append("Indirect callers cannot be attributed without candidate flow evidence. "
                             "Use cppgraph unresolved --category indirect --function <name> "
                             "to inspect indirect call sites.")
            else:
                parts.append(self.unresolved(limit, category="indirect",
                                             function="id:" + ids[0], detail=detail,
                                             include_diagnostics=False))
        else:
            kinds = ("calls",)
            if relation == "registered":
                kinds = ("registers",)
            elif relation == "all" or (reverse and relation == "default"):
                kinds = ("calls", "registers")
            levels = self._call_site_levels(ids, depth, reverse, kinds, relation)
            focus = caller if reverse else callee
            if focus:
                selector = str(focus).strip()
                matched_ids = {
                    item["node"]["id"]
                    for rows in levels for item in rows
                    if self._matches_node_selector(item["node"], selector)
                }
                if not matched_ids:
                    noun = "caller" if reverse else "callee"
                    parts.append(
                        f"No {noun} matches {focus!r}. Use a name or id:<id> from the list."
                    )
                    levels = []
                else:
                    levels = [
                        [item for item in rows if item["node"]["id"] in matched_ids]
                        for rows in levels
                    ]
            title = ("Callers" if reverse else "Callees") + f" of {self._label(nodes[0])} (depth {depth}):"
            parts.append(self._render_levels(
                title, nodes, levels, limit, detail,
                site_limit=site_limit, direction="callers" if reverse else "callees",
                symbol=symbol,
            ))
        parts.append(self._declaration_note(nodes))
        parts.append(self._coverage_note())
        return bounded("\n".join(filter(None, parts)), max_chars)

    def call_tree(
        self,
        symbol: str,
        direction: str = "callees",
        depth: int = 3,
        max_nodes: int = 120,
        max_children: int = 25, *, include_diagnostics=True, max_chars=0,
    ) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return err
        if direction not in {"callees", "callers"}:
            return "direction must be 'callees' or 'callers'"
        forward = direction == "callees"
        root = nodes[0]
        lines = [self._one_line(root, sig=True)]
        shown = {"n": 1}
        stack: set[str] = set()
        hidden_children = {"n": 0}
        budget_hit = {"v": False}
        kinds = ("calls",) if forward else ("calls", "registers")

        def walk(nid: str, prefix: str, remaining: int) -> None:
            if remaining <= 0 or shown["n"] >= max_nodes:
                return
            if nid in stack:
                return
            stack.add(nid)
            items = self.store.neighbors(
                [nid] if forward else self.store.caller_targets([nid]),
                "forward" if forward else "reverse", kinds
            )
            # De-duplicate by node, keeping the first call site.
            seen: set[str] = set()
            uniq: list[dict[str, Any]] = []
            for item in items:
                item["family_match"] = not forward and item["via"] != nid
                oid = item["node"]["id"]
                if oid in seen:
                    continue
                seen.add(oid)
                uniq.append(item)
            selected = uniq[:max_children]
            hidden = max(0, len(uniq) - len(selected))
            for idx, item in enumerate(selected):
                if shown["n"] >= max_nodes:
                    budget_hit["v"] = True
                    lines.append(
                        prefix + "  ... (max_nodes budget reached; remaining children omitted)"
                    )
                    break
                shown["n"] += 1
                last = idx == len(selected) - 1 and hidden == 0
                connector = "└─ " if last else "├─ "
                child_prefix = "   " if last else "│  "
                node = item["node"]
                tag = self._edge_tag(item)
                lines.append(
                    prefix
                    + connector
                    + self._label(node)
                    + tag
                    + f"  {self._where(node)} via {self._rel(item['site_file'])}:{item['site_line']}"
                )
                walk(node["id"], prefix + child_prefix, remaining - 1)
            if hidden:
                hidden_children["n"] += hidden
                lines.append(
                    prefix
                    + f"  ... {hidden} more (child limit {max_children}; "
                    "increase max_children or use cppgraph_callees --depth N)"
                )
            stack.discard(nid)

        walk(root["id"], "", depth)
        if shown["n"] == 1:
            lines[0] += "  [no indexed edges shown, impact unknown]"
        else:
            lines.append(self._coverage_note())
        if budget_hit["v"]:
            lines.append(
                f"note: node budget {max_nodes} reached; the tree is truncated. "
                "Increase max_nodes or use cppgraph_callees --depth N for a flat list."
            )
        if hidden_children["n"]:
            lines.append(
                f"note: {hidden_children['n']} child call(s) omitted by the "
                f"per-node limit {max_children}; the tree is not exhaustive. "
                "Use max_children N or cppgraph_callees --depth N."
            )
        if include_diagnostics:
            diagnostic = self.diagnostic_note(nodes)
            if diagnostic:
                lines.insert(1, diagnostic)
        note = self._declaration_note(nodes)
        if note:
            lines.append(note)
        return bounded("\n".join(lines), max_chars)

    def path(self, src: str, dst: str, max_paths: int = 3, max_depth: int = 8) -> str:
        src_nodes, err1 = self._resolve(src)
        if err1:
            return err1
        dst_nodes, err2 = self._resolve(dst)
        if err2:
            return err2
        src_ids = [n["id"] for n in src_nodes]
        dst_ids = [n["id"] for n in dst_nodes]
        if set(src_ids) & set(dst_ids):
            return f"{src!r} and {dst!r} resolve to the same symbol."
        paths = self.store.shortest_paths(
            src_ids,
            dst_ids,
            max_depth=max_depth,
            max_paths=max_paths,
            kinds=("calls", "registers"),
        )
        if not paths:
            return (
                f"No call path found from {src!r} to {dst!r} within depth {max_depth}.\n"
                "Callback/task registration edges are included. Try a larger max_depth, "
                "or verify the direction (call path is from caller to callee).\n" + self._coverage_note()
            )
        lines = [self._coverage_note(), f"Call paths from {src!r} to {dst!r} ({len(paths)}):"]
        for idx, steps in enumerate(paths, start=1):
            lines.append(f"Path {idx} ({len(steps)} hop(s)):")
            first = steps[0]
            lines.append(f"  {self._label(first['node'])}  {self._where(first['node'])}")
            for step in steps:
                target = self.store.get_node(step["to"])
                if target is None:
                    continue
                if step.get("edge_kind") == "registers":
                    tag = " [registered]"
                    via = "registered"
                else:
                    tag = self._edge_tag(dict(step, virtual=target.get("is_virtual")))
                    via = "call"
                lines.append(
                    f"    -> {self._label(target)}{tag}  {self._where(target)}"
                    f"   [{via} at {self._rel(step['site_file'])}:{step['site_line']}]"
                )
        return "\n".join(lines)

    def impact(self, symbol: str, depth: int = 2, limit: int = 30) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return err
        family = self.store.family([n["id"] for n in nodes])
        levels = self.store.bfs(
            family,
            depth=depth,
            direction="reverse",
            kinds=("calls", "registers", "overrides"),
        )
        title = f"Impact of {self._label(nodes[0])} (what can break, depth {depth}):"
        lines = [title, self._coverage_note()]
        affected: set[str] = set(family)
        relatives = sorted(affected.difference(n["id"] for n in nodes))
        if relatives:
            lines.append(f"  Virtual overrides and base methods ({len(relatives)}, inferred):")
            for nid in relatives[:limit]:
                related = self.store.get_node(nid)
                if related:
                    lines.append(f"  - {self._one_line(related)} [virtual]")
            if len(relatives) > limit:
                lines.append(f"  ... {len(relatives)-limit} more")
        if not relatives and not any(levels):
            lines.append("  (no callers or overrides found)")
        for d, rows in enumerate(levels, start=1):
            if not rows:
                continue
            lines.append(f"  [depth {d}] {len(rows)} symbol(s)")
            affected.update(item["node"]["id"] for item in rows)
            parents = {n["id"]: n for n in self.store.get_nodes(x["via"] for x in rows[:limit])}
            for item in rows[:limit]:
                if d == 1 and item["via"] in relatives:
                    item["family_match"] = True
                tag = self._edge_tag(item)
                lines.append(
                    f"  - {self._label(item['node'])}{tag}  {self._where(item['node'])}"
                    f" -> {self._label(parents.get(item['via']))}"
                    f"  (via {self._rel(item['site_file'])}:{item['site_line']})"
                )
            if len(rows) > limit:
                lines.append(f"  ... {len(rows) - limit} more")

        # Changing a header recompiles every TU that (transitively) includes it.
        headers = {}
        header_paths = {n["file"] for n in self.store.get_nodes(affected)
                        if is_header(n.get("file", ""))}
        for path in sorted(header_paths):
            tus = self.store.header_dependents(path)
            if tus:
                headers[path] = tus
                if len(headers) == 8:
                    break
        if headers:
            lines.append("  header compile impact:")
            for header, tus in headers.items():
                sample = ", ".join(self._rel(t) for t in tus[:5])
                lines.append(
                    f"  - {self._rel(header)} -> {len(tus)} TU(s): {sample}"
                    + (" ..." if len(tus) > 5 else "")
                )
        return "\n".join(lines)

    def implementations(self, symbol: str) -> str:
        nodes, err = self._resolve(symbol)
        if err:
            return err
        lines: list[str] = []
        for n in nodes[:5]:
            kind = n.get("kind")
            if kind in {"class", "struct", "union", "class_template"}:
                seen = {n["id"]}
                frontier = [n["id"]]
                found: list[tuple[int, dict[str, Any]]] = []
                for depth in range(1, 9):
                    nxt: list[str] = []
                    for nid in frontier:
                        for item in self.store.neighbors([nid], "reverse", ("inherits",)):
                            oid = item["node"]["id"]
                            if oid not in seen:
                                seen.add(oid)
                                found.append((depth, item["node"]))
                                nxt.append(oid)
                    frontier = nxt
                    if not frontier:
                        break
                lines.append(f"Derived/implementing types of {self._label(n)} ({len(found)}):")
                if not found:
                    lines.append("  (none)")
                for depth, node in found:
                    lines.append("  " * depth + "- " + self._label(node) + "  " + self._where(node))
            elif kind in {"method", "destructor"}:
                family = self.store.family([n["id"]])
                others = self.store.get_nodes(i for i in family if i != n["id"])
                others.sort(key=lambda o: (o["file"], o["line"], o["col"], o["id"]))
                lines.append(f"Overrides/implementations of {self._label(n)} ({len(others)}):")
                if not others:
                    lines.append("  (none)")
                for o in others:
                    tag = " [virtual]" if o.get("is_virtual") else ""
                    lines.append(f"  - {self._label(o)}{tag}  {self._where(o)}")
            else:
                lines.append(f"{self._label(n)} is not a class or method; no implementations.")
        return chr(10).join(lines)

    def type_hierarchy(
        self, symbol: str, *, depth: int = 4, limit: int = 100, max_chars: int = 0,
    ) -> str:
        """Show base types (upward) and derived types (downward) for a class/struct."""
        nodes, err = self._resolve(symbol)
        if err:
            return bounded(err, max_chars)
        kinds = {"class", "struct", "union", "class_template"}
        depth = max(1, min(int(depth), 50))
        limit = max(1, min(int(limit), 1000))
        lines: list[str] = []
        for n in nodes[:5]:
            if n.get("kind") not in kinds:
                lines.append(
                    f"{self._label(n)} is not a class or struct; "
                    "type hierarchy applies to types (use implementations for methods)."
                )
                continue
            lines.append(f"Type hierarchy for {self._label(n)} (depth {depth}):")
            for title, direction in (("base types:", "forward"), ("derived types:", "reverse")):
                levels = self.store.bfs([n["id"]], depth=depth, direction=direction,
                                        kinds=("inherits",), max_nodes=limit + 1)
                lines.append("  " + title)
                count = sum(len(level) for level in levels)
                if not count:
                    lines.append("    (none)")
                for level, rows in enumerate(levels, 1):
                    for item in rows:
                        lines.append(
                            f"    [depth {level}] {self._label(item['node'])}  "
                            f"{self._where(item['node'])}"
                        )
                if count >= limit:
                    lines.append(f"    ... node limit {limit} reached; raise --limit for more")
        return bounded("\n".join(lines), max_chars)

    def affected(self, files: list[str] | None = None, tests_only: bool = False) -> str:
        if not files:
            changed: list[str] = []
            for row in self.store.files():
                try:
                    st = os.stat(row["path"])
                except OSError:
                    changed.append(row["path"])
                    continue
                if (
                    int(row["size"]) != int(st.st_size)
                    or abs(float(row["mtime"]) - float(st.st_mtime)) > 1e-6
                ):
                    changed.append(row["path"])
            if not changed:
                return "No changed files detected since the index. Pass file paths explicitly."
        else:
            changed = []
            for f in files:
                p = f if os.path.isabs(f) else os.path.join(self.project, f)
                changed.append(self.store.indexed_path(p))
        info = self.store.affected_files(changed)
        lines = [f"Changed file(s): {len(changed)}", self._coverage_note()]
        unknown = [p for p in changed if not self.store.file_row(p)]
        if unknown:
            lines.append("No indexed file record for " + ", ".join(self._rel(p) for p in unknown[:5])
                         + ". Compile impact unknown.")

        def evidence(path):
            steps = info["paths"].get(path, [])
            if not steps:
                return "" if path in changed else " [include chain unavailable]"
            return "  via " + " -> ".join([f"{self._rel(src)}:{line}" for src, line, _ in steps]
                                         + [self._rel(steps[-1][2])])
        for c in changed[:30]:
            lines.append("  - " + self._rel(c))
        tests = info["tests"]
        if tests:
            lines.append(f"Affected tests ({len(tests)}):")
            for t in tests[:50]:
                lines.append("  - " + self._rel(t) + evidence(t))
        else:
            lines.append("Affected tests: (none detected)")
        if not tests_only:
            dep = [f for f in info["files"] if f not in set(tests)]
            if dep:
                lines.append(f"Affected dependents ({len(dep)}):")
                for f in dep[:50]:
                    lines.append("  - " + self._rel(f))
            else:
                lines.append("Affected dependents: (none)")
            tus = info["tus"]
            if tus:
                lines.append(f"Affected TUs (compile) ({len(tus)}):")
                for t in tus[:50]:
                    lines.append("  - " + self._rel(t) + evidence(t))
            else:
                lines.append("Affected TUs: (none)")
        return chr(10).join(lines)

    def file_view(
        self, path: str, start: int | None = None, end: int | None = None, max_lines: int = 400
    ) -> str:
        if not path:
            return "show --file needs a path."
        p = path if os.path.isabs(path) else os.path.join(self.project, path)
        p = os.path.normpath(p)
        if self.project and not is_under(p, self.project):
            return f"Refusing to read outside the project: {p}"
        if not os.path.isfile(p):
            return f"File not found: {p}"
        try:
            data = Path(p).read_bytes()
        except OSError as exc:
            return f"Cannot read {p}: {exc}"
        text, decode_err = self._decode_source(data)
        if decode_err:
            return f"{self._rel(p)}: {decode_err}"
        total = len(text.splitlines())
        if total == 0:
            return f"File: {self._rel(p)} (0 lines); file is empty."
        s = max(1, int(start or 1))
        if s > total:
            return (
                f"File: {self._rel(p)} ({total} lines); "
                f"requested start {s} is past EOF."
            )
        requested_end = int(end) if end else None
        e = requested_end if requested_end else min(total, s + max_lines - 1)
        e = min(total, max(s, e))
        body, err = self._read_snippet(p, s, e, max_lines=max_lines)
        if err:
            return f"{self._rel(p)}: {err}"
        includers = [
            r[0]
            for r in self.store._rows(
                "SELECT DISTINCT src_file FROM includes WHERE dst_file=?", (p,)
            )
        ]
        tus = self.store.tus_including(p)
        lines = [f"File: {self._rel(p)} ({total} lines)"]
        if includers:
            lines.append(f"Included by ({len(includers)}):")
            lines.extend("  - " + self._rel(x) for x in includers[:20])
        if tus:
            lines.append("Indexed in TU(s): " + ", ".join(self._rel(x) for x in tus[:10]))
        lines.append("```cpp")
        lines.append(body)
        lines.append("```")
        if requested_end and requested_end > total:
            lines.append(
                f"(requested end {requested_end} clamped to {e}; file has {total} lines)"
            )
        elif e < total:
            lines.append(f"(showing lines {s}-{e} of {total}; use --start/--end for more)")
        return chr(10).join(lines)

    def render_cycles(self, cycles: list[list[str]]) -> str:
        if not cycles:
            return "No include cycles."
        lines = [f"Include cycles ({len(cycles)}):"]
        for i, path in enumerate(cycles, 1):
            lines.append(f"{i}. " + " -> ".join(self._rel(x) for x in path))
        return chr(10).join(lines)

    def cycles(self, limit: int = 50) -> str:
        return self.render_cycles(self.store.include_cycles(limit))

    # ------------------------------------------------------------------ snippets
    def _decode_source(self, data: bytes) -> tuple[str | None, str | None]:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            try:
                return data.decode("utf-16"), None
            except UnicodeDecodeError:
                return None, "cannot decode UTF-16 source"
        if b"\x00" in data[:65536]:
            return None, "file contains NUL bytes (looks encrypted or binary)"
        try:
            return data.decode("utf-8-sig"), None
        except UnicodeDecodeError:
            pass
        if self.source_encoding and self.source_encoding not in {
            "utf-8", "utf8", "utf_8", "ascii", "us-ascii", "utf-8-sig", "utf8-sig"
        }:
            try:
                return data.decode(self.source_encoding), None
            except (LookupError, UnicodeDecodeError):
                pass
        for enc in _ENCODINGS:
            try:
                return data.decode(enc), None
            except UnicodeDecodeError:
                continue
        return data.decode("latin-1", errors="replace"), None

    def _read_snippet(
        self, path: str, start: int, end: int, max_lines: int = 80, *, cache=None
    ) -> tuple[str, str | None]:
        if self.project and not is_under(path, self.project):
            return "", "path is outside the project"
        if cache is not None and path in cache:
            lines = cache[path]
        else:
            try:
                size = os.path.getsize(path)
            except OSError as exc:
                return "", f"cannot stat file: {exc}"
            if size > 20 * 1024 * 1024:
                return "", f"file too large to snippet ({size} bytes)"
            try:
                data = Path(path).read_bytes()
            except OSError as exc:
                return "", f"cannot read file: {exc}"
            text, decode_err = self._decode_source(data)
            if decode_err:
                return "", decode_err
            lines = text.splitlines()
            if cache is not None:
                cache[path] = lines
        if not lines:
            return "", "file is empty"
        start = max(1, int(start))
        if start > len(lines):
            return "", f"start line {start} is past EOF (file has {len(lines)} lines)"
        end = min(len(lines), int(end) if end else start)
        if end < start:
            end = start
        end = min(end, start + max_lines - 1)
        body = "\n".join(f"{i:6d}  {lines[i - 1]}" for i in range(start, end + 1))
        return body, None

    def context(
        self,
        query: str,
        max_files: int = 6,
        max_tokens: int = 12000,
        max_lines_per_symbol: int = 80,
        *, max_chars=0,
    ) -> str:
        if query.startswith("id:") or ("(" in query and ")" in query):
            seeds, error = self._resolve(query)
            if error:
                return bounded(error, max_chars)
        else:
            seeds = self.store.search(query, 10)
        if not seeds:
            return bounded(f'No symbols matching "{query}".', max_chars)
        picked: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(n: dict[str, Any] | None) -> None:
            if n and n["id"] not in seen:
                seen.add(n["id"])
                picked.append(n)

        samples = {}

        def neighbor_sample(nid, reverse):
            key = (nid, reverse)
            if key not in samples:
                samples[key] = self.store.neighbors(
                    [nid], "reverse" if reverse else "forward",
                    ("calls", "registers") if reverse else ("calls",), limit=4 if reverse else 5)
            return samples[key]

        for n in seeds[:6]:
            add(n)
            for item in neighbor_sample(n["id"], False)[:4]:
                add(item["node"])
            for item in neighbor_sample(n["id"], True)[:3]:
                add(item["node"])

        by_file: dict[str, list[dict[str, Any]]] = {}
        for n in picked:
            by_file.setdefault(n["file"], []).append(n)

        budget = max(2000, int(max_tokens) * 4)
        lines: list[str] = [
            f'# Code context for "{query}"',
            "",
            f"_Indexed symbols: {len(picked)} across {len(by_file)} file(s)._",
            "",
        ]
        used = 0
        files_done = 0
        for file, nodes in sorted(by_file.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            if files_done >= max_files:
                lines.append(f"_... {len(by_file) - files_done} more file(s) omitted._")
                break
            files_done += 1
            lines.append(f"## {self._rel(file)}")
            source = {}
            for n in nodes[:8]:
                header = f"### {self._label(n)}  ({self._where(n)})"
                if n.get("sig"):
                    header += f"\n`{_short(n['sig'], 300)}`"
                lines.append(header)
                body, err = self._read_snippet(
                    file,
                    max(1, int(n.get("line", 1)) - 3),
                    n.get("end_line", n.get("line", 1)),
                    max_lines_per_symbol, cache=source,
                )
                if err:
                    lines.append(f"_({err})_")
                else:
                    block = "```cpp\n" + body + "\n```"
                    if used + len(block) > budget:
                        lines.append("_... snippet omitted (token budget)._")
                    else:
                        used += len(block)
                        lines.append(block)
                if max_chars and sum(len(line) + 1 for line in lines) > max_chars:
                    return bounded("\n".join(lines), max_chars)
                callers = neighbor_sample(n["id"], True)
                callees = neighbor_sample(n["id"], False)
                if callers:
                    sample = ", ".join(
                        self._label(i["node"]) + self._edge_tag(i) for i in callers[:4]
                    )
                    lines.append(f"Called by: {sample}")
                if callees:
                    sample = ", ".join(
                        self._label(i["node"]) + self._edge_tag(i) for i in callees[:5]
                    )
                    lines.append(f"Calls: {sample}")
                lines.append("")
            if used > budget:
                lines.append("_(context budget reached; remaining files omitted)_")
                break

        # Short call paths among the first few seeds are often the answer.
        if max_chars and sum(len(line) + 1 for line in lines) > max_chars:
            return bounded("\n".join(lines), max_chars)
        adjacency = {}
        seed_ids = [n["id"] for n in seeds[:4]]
        for i in range(len(seed_ids)):
            for j in range(len(seed_ids)):
                if i == j:
                    continue
                paths = self.store.shortest_paths(
                    [seed_ids[i]], [seed_ids[j]], max_depth=5, max_paths=1, adjacency=adjacency
                )
                if paths:
                    steps = paths[0]
                    if steps:
                        chain = [self._label(steps[0]["node"])]
                        for st in steps:
                            t = self.store.get_node(st["to"])
                            if t:
                                chain.append(self._label(t) + self._edge_tag(dict(st, virtual=t.get("is_virtual")))
                                             + f" at {self._rel(st['site_file'])}:{st['site_line']}")
                        lines.append("Call path: " + " -> ".join(chain))
                    break
            if len(lines) > 400:
                break
        text = "\n".join(lines).strip() + "\n"
        if len(text) > budget:
            text = text[:budget] + "\n...(truncated)\n"
        return bounded(text, max_chars)

    def files(self, limit: int = 200) -> str:
        rows = self.store.files()
        if not rows:
            return "No indexed files."
        rels = sorted(self._rel(r["path"]) for r in rows)
        extra = 0
        marked: list[str] = []
        for row in sorted(rows, key=lambda x: self._rel(x["path"])):
            rel = self._rel(row["path"])
            if int(row.get("synthetic", 0) or 0) or row.get("source_set"):
                extra += 1
                tag = row.get("source_set") or "extra"
                marked.append(f"{rel} [extra:{tag}]")
            else:
                marked.append(rel)
        from collections import Counter

        tops = Counter(r.split("/", 1)[0] if "/" in r else "(root)" for r in rels)
        lines = [f"{len(rels)} indexed file(s)" + (f" ({extra} extra)" if extra else "") + ":"]
        rels = marked
        lines.append(
            "by top-level: "
            + ", ".join(f"{name} ({count})" for name, count in tops.most_common(12))
        )
        shown = rels if limit <= 0 else rels[:limit]
        lines.extend("- " + r for r in shown)
        if len(shown) < len(rels):
            lines.append(f"... {len(rels) - len(shown)} more (use --limit 0 for all)")
        return "\n".join(lines)

    def references(
        self, symbol: str, *, limit: int = 50, cursor: int = 0,
        detail: str = "normal", max_chars: int = 0,
    ) -> str:
        """List every indexed reference site for a symbol (IDE Find All References)."""
        raw = (symbol or "").strip()
        if not raw:
            return "references needs a symbol name."
        nodes, err = self._resolve(raw)
        targets: list[str] = []
        label = raw
        kind = ""
        defs: list[str] = []
        if nodes and not err:
            targets = [n["id"] for n in nodes]
            label = nodes[0].get("qualified") or nodes[0].get("name") or raw
            kind = nodes[0].get("kind") or ""
            defs = [f"{self._rel(n['file'])}:{n['line']}:{n['col']}"
                    for n in nodes if n.get("is_def")]
        else:
            rts = self.store.find_ref_targets(raw, 20)
            if not rts:
                return bounded(err or f"No symbol or reference target found for {raw!r}.", max_chars)
            if len(rts) > 1:
                lines = [f"{raw!r} matches {len(rts)} reference targets:"]
                for t in rts:
                    qn = t.get("qualified") or t.get("name") or t.get("id")
                    lines.append(
                        f"- {qn} [{t.get('kind') or 'variable'}]  {t.get('refs', 0)} "
                        f"reference(s)  id:{t['id']}"
                    )
                lines.append("Use a qualified name or id:<...> to select one.")
                return bounded("\n".join(lines), max_chars)
            t = rts[0]
            targets = [t["id"]]
            label = t.get("qualified") or t.get("name") or raw
            kind = t.get("kind") or ""

        total = self.store.symbol_refs_count(targets)
        lines = [f"References to {label} [{kind or 'symbol'}]: {total} reference site(s)"]
        if defs:
            lines.append("Definition: " + ", ".join(defs[:3]))
        if not total:
            lines.append("No references found in the indexed project files.")
            return bounded("\n".join(lines), max_chars)
        lim = int(limit) if limit > 0 else total
        rows = self.store.symbol_refs_for(targets, lim, max(0, int(cursor)))
        if cursor:
            lines.append(f"Showing from cursor {cursor}.")
        cache: dict[str, list[str]] = {}
        for row in rows:
            path = row["file"]
            line = int(row["line"])
            lines.append(f"  {self._rel(path)}:{line}:{row['col']}")
            if detail != "summary":
                snippet, snip_err = self._read_snippet(path, line, line, max_lines=1, cache=cache)
                if not snip_err and snippet:
                    text = snippet.split("  ", 1)[-1].rstrip()
                    lines.append("    " + text.strip())
        shown = max(0, int(cursor)) + len(rows)
        if limit > 0 and shown < total:
            lines.append(f"  ... {total - shown} more; next cursor: {shown}")
        return bounded("\n".join(lines), max_chars)

    def ast(
        self, symbol: str | None = None, *, file: str | None = None,
        line: int | None = None, column: int | None = None,
        depth: int = 2, limit: int = 80, max_chars: int = 0,
    ) -> str:
        """Inspect the on-demand Clang AST for a symbol, file, or source line."""
        from .ast_query import ast_query

        return ast_query(self, symbol, file=file, line=line, column=column,
                         depth=depth, limit=limit, max_chars=max_chars)

    def type_definition(self, symbol: str, *, max_chars: int = 0) -> str:
        """Resolve the declared type of a symbol and return its type-definition site."""
        from .ast_query import type_definition_query

        return type_definition_query(self, symbol, max_chars=max_chars)

    def _func_label(self, func_id: str) -> str:
        if not func_id:
            return ""
        node = self.store.get_node(func_id)
        return (node.get("qualified") or node.get("name")) if node else func_id

    def status(self, *, detail="normal", max_chars=0) -> str:
        stats = self.store.stats()
        stale: list[str] = []
        missing: list[str] = []
        for row in self.store.files():
            try:
                st = os.stat(row["path"])
            except OSError:
                missing.append(row["path"])
                continue
            if (
                int(row["size"]) != int(st.st_size)
                or abs(float(row["mtime"]) - float(st.st_mtime)) > 1e-6
            ):
                stale.append(row["path"])
        indexed_at: Any = stats.get("indexed_at", "?")
        try:
            import datetime

            indexed_at = datetime.datetime.fromtimestamp(float(indexed_at)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        except Exception:
            pass
        lines = [
            "cppgraph index",
            f"  db: {self._rel(self.db_path)}",
            f"  project: {os.path.basename(self.project.rstrip('\\/')) if self.project else '(unknown)'}",
            f"  indexed at: {indexed_at}",
            f"  cppgraph: {__version__}",
            f"  mode: {stats.get('mode') or 'standard'}",
            f"  source encoding: {stats.get('source_encoding') or 'default/auto'}",
            f"  libclang: {stats.get('libclang', '?')}",
            f"  nodes: {stats.get('nodes', 0)}",
            f"  edges: {stats.get('edges', 0)}  {stats.get('edge_kinds', {})}",
            f"  files: {stats.get('files', 0)}",
            (
                f"  unresolved calls: {stats.get('unresolved', 0)}"
                + (
                    "  (run `cppgraph unresolved` / `cppgraph_unresolved`)"
                    if stats.get('unresolved')
                    else ""
                )
            ),
            f"  stale files: {len(stale)}",
        ]
        if self.store.meta_get("build_target"):
            lines.insert(1, "  Build target: " + self.store.meta_get("build_target"))
            inputs = json.loads(self.store.meta_get("target_inputs"))
            lines.insert(2, f"  Compile DB: {self._rel(inputs['compile_db'])} (output={inputs['output_glob'] or '*'})")
        if stats.get("symbol_refs"):
            lines.append(f"  symbol references: {stats.get('symbol_refs')} site(s)")
        if "partial" in stats:
            lines.append(
                f"  translation units: {stats['success']} successful, "
                f"{stats['partial']} partial, {stats['failed']} failed"
            )
            if stats["failed"]:
                lines.append("  Failed TUs may retain stale evidence from the previous index.")
            selected = int(self.store.meta_get("selected_units") or 0)
            indexed = stats["success"] + stats["partial"]
            if selected:
                lines.append(f"  Source coverage (selected TUs): {indexed}/{selected} ({indexed/selected:.1%})")
                lines.append(f"  Project parse success rate: {stats['success']}/{selected} ({stats['success']/selected:.1%})")
            diagnostic_where = " WHERE origin!='toolchain'"
            counts = self.store.con.execute(
                "SELECT severity,count(*) FROM diagnostics" + diagnostic_where +
                " GROUP BY severity"
            )
            label = "Project diagnostics"
            lines.append(f"  {label}: " + (", ".join(f"{k}={v}" for k,v in counts) or "none"))
            error_where = "WHERE severity IN ('error','fatal')"
            error_where += " AND origin!='toolchain'"
            causes = self.store.con.execute(
                f"SELECT {DIAGNOSTIC_KIND},count(*) FROM diagnostics " +
                error_where + " GROUP BY 1 ORDER BY 1"
            )
            lines.append("  Error classes (heuristic): " + (", ".join(f"{k}={v}" for k,v in causes) or "none"))
            toolchain_count, toolchain_tus = self.store.con.execute(
                "SELECT count(*),count(distinct tu) FROM diagnostics WHERE origin='toolchain'"
            ).fetchone()
            if toolchain_count:
                lines.append(
                    f"  Toolchain diagnostics: {toolchain_count} in {toolchain_tus} TU(s) "
                    "(warning; not project errors)"
                )
                lines.append("    inspect: cppgraph diagnostics --origin toolchain")
            absent = json.loads(self.store.meta_get("missing_sources") or "[]")
            if selected:
                lines.append(f"  Missing selected TUs: {max(0, selected-indexed-stats['failed'])}")
            profile = json.loads(self.store.meta_get("compile_summary") or "{}")
            if profile:
                warnings = profile.pop("warnings")
                probe = profile.get("gcc_probe")
                if isinstance(probe, str) and probe:
                    profile["gcc_probe"] = os.path.basename(probe)
                lines.append("  Compile inputs: " + ", ".join(f"{k}={v}" for k,v in profile.items()))
                lines.append(f"  Compile warnings: {len(warnings)} (verify target, system headers and macros)")
                if detail != "summary":
                    lines.extend("  warning: " + w for w in warnings[:10])
            else:
                lines.append("  Compile inputs unavailable. Run cppgraph index to refresh metadata.")
            if detail != "summary":
                lines.extend("  missing TU: " + self._rel(p) for p in absent[:10])
            if detail != "summary":
                lines.extend(f"  warning: {error}" for error in stats["errors"])
        if stats.get("source_sets"):
            lines.append("  source sets: " + ", ".join(stats.get("source_sets", [])))
        if stats.get("synthetic_tus"):
            lines.append(
                f"  extra TUs: {stats.get('synthetic_tus')} (approximate flags)"
            )
        if stale:
            lines.append("  pending sync:")
            for p in stale[:8]:
                lines.append(f"    - {self._rel(p)}")
        if missing:
            lines.append(f"  missing files: {len(missing)}")
        if detail == "summary":
            lines = [line for line in lines if not line.startswith(
                ("  db:", "  project:", "  source encoding:", "  Compile DB:", "  Compile inputs:")
            )]
        return bounded("\n".join(lines), max_chars)
