"""Paged SQL reports shared by the CLI and MCP."""
from __future__ import annotations

import os
import json
from itertools import chain

from .store import CALL_FACTS, CALL_KEY


# Heuristic classes for triage. Keep severity, original message and TU intact.
DIAGNOSTIC_KIND = """CASE
    WHEN message LIKE '%file not found%' THEN 'missing_header'
    WHEN message LIKE '%unknown argument%' OR message LIKE '%unsupported option%'
         OR message LIKE '%invalid argument%' THEN 'compiler_option'
    WHEN message LIKE '%target%' OR message LIKE '%register name%'
         OR message LIKE '%cpu name%' THEN 'target'
    WHEN message LIKE '%macro%' OR message LIKE '%preprocessor%' THEN 'preprocessor'
    WHEN message LIKE '%constant expression%' THEN 'constant_expression'
    WHEN message LIKE '%extraction failed%' OR message LIKE '%translationunitloaderror%'
         THEN 'extraction'
    ELSE 'other' END"""


def bounded(text, budget):
    if not budget or len(text) <= budget:
        return text
    note = "\n[truncated: increase max_chars]"
    return (text[:max(0, budget - len(note))].rpartition("\n")[0] + note)[:budget]


def page(header, records, total, cursor, budget):
    """Count only completely emitted records when resuming a page."""
    shown = []
    size = len(header)
    for record in records:
        end = cursor + len(shown) + 1
        reserve = len(f"\nNext cursor: {end}") if end < total else 0
        if budget and size + len(record) + 1 + reserve > budget:
            break
        shown.append(record)
        size += len(record) + 1
    end = cursor + len(shown)
    if end < total:
        if not shown:
            return bounded(f"Record {cursor} exceeds budget. Increase max_chars (cursor={cursor}).", budget)
        shown.append(f"Next cursor: {end}")
    return bounded("\n".join([header, *shown]), budget)


def path_filter(column, value, clauses, params):
    if not value:
        return
    if os.path.isabs(value):
        clauses.append(column + (" = ? COLLATE NOCASE" if os.name == "nt" else " = ?"))
        params.append(os.path.normpath(value))
    else:
        suffix = "/" + value.replace("\\", "/").strip().lstrip("./")
        clauses.append(f"substr('/'||replace({column},char(92),'/'), -length(?)) = ? COLLATE NOCASE")
        params.extend([suffix, suffix])


def where(clauses):
    return " WHERE " + " AND ".join(clauses) if clauses else ""


class Reports:
    def _paged(self, sql, params, limit, cursor):
        return self.store.con.execute(sql + " LIMIT ? OFFSET ?", [*params, limit or -1, cursor])

    def _owners(self, nodes):
        ids = [n["id"] for n in nodes]
        marks = ",".join("?" for _ in ids)
        return (f"SELECT DISTINCT t.path FROM translation_units t JOIN node_owners o ON o.unit=t.id "
                f"JOIN node_variants v ON o.variant=v.id WHERE v.node_id IN ({marks})", ids)

    def diagnostic_note(self, nodes):
        if not nodes or not self.store._has_table("diagnostics"):
            return ""
        return self.unit_note(*self._owners(nodes))

    def unit_note(self, sql, ids):
        if not self.store._has_table("diagnostics"):
            return ""
        count, partial, failed, issues = self.store.con.execute(
            "SELECT count(*), sum(state='partial'), sum(state='failed'), "
            "sum((SELECT count(*) FROM diagnostics d WHERE d.tu=t.path)) "
            f"FROM translation_units t WHERE path IN ({sql})", ids
        ).fetchone()
        if not (partial or failed or issues):
            return ""
        return (f"Related TUs: {count}, partial={partial}, failed={failed}, diagnostics={issues}. "
                + ("Results may be incomplete. " if partial or failed else "")
                + ("Failed TUs may retain stale evidence. " if failed else "")
                + "See diagnostics.")

    def diagnostics(self, *, file=None, tu=None, function=None, severity=None, message=None,
                    origin="project", group_by="message", detail="normal", limit=50,
                    cursor=0, max_chars=0):
        if not self.store._has_table("diagnostics"):
            return "Structured diagnostics unavailable. Run cppgraph index."
        has_origin = self.store._has_column("diagnostics", "origin")
        if origin not in (None, "all", "project", "toolchain"):
            return f"Invalid diagnostic origin: {origin}"
        if origin == "toolchain" and not has_origin:
            return "Toolchain diagnostic classification unavailable. Run cppgraph index."
        clauses, params = [], []
        path_filter("file", file, clauses, params)
        path_filter("tu", tu, clauses, params)
        if function:
            nodes, err = self._resolve(function)
            if err:
                return err
            owners, ids = self._owners(nodes)
            clauses.append(f"tu IN ({owners})")
            params.extend(ids)
        if severity:
            clauses.append("severity=?")
            params.append(severity)
        if message:
            clauses.append("instr(lower(message),lower(?))>0")
            params.append(message)
        if origin not in (None, "all") and has_origin:
            clauses.append("origin=?")
            params.append(origin)
        base = " FROM diagnostics" + where(clauses)
        if group_by == "none":
            sql = "SELECT *,1 AS hits,1 AS units" + base + " ORDER BY file,line,col,tu,rowid"
        elif group_by == "message":
            sql = ("SELECT severity,message,file,line,col,min(tu) tu,count(*) hits,count(distinct tu) units"
                   + base + " GROUP BY severity,message,file,line,col ORDER BY hits DESC,file,line,col,severity,message")
        else:
            key = {"file": "file", "tu": "tu", "severity": "severity", "cause": DIAGNOSTIC_KIND,
                   "origin": "origin"}[group_by]
            sql = (f"SELECT {key} AS label,count(*) hits,count(distinct tu) units"
                   + base + " GROUP BY 1 ORDER BY hits DESC,1")
        total = self.store.con.execute("SELECT count(*) FROM (" + sql + ")", params).fetchone()[0]
        def render(r):
            if "label" in r.keys():
                label = self._rel(r["label"]) if group_by in ("tu", "file") else r["label"]
                return f"{label}: {r['hits']} diagnostics in {r['units']} TU(s)"
            loc = f"{self._rel(r['file'])}:{r['line']}:{r['col']}"
            text = f"[{r['severity']}] {r['message']} ({r['units']} TU)"
            if "origin" in r.keys() and r["origin"] == "toolchain":
                text += " [toolchain]"
            if detail != "summary":
                text += " at " + loc
            if detail == "full" or group_by == "none":
                text += f" [TU {self._rel(r['tu'])}]"
            if detail == "full" and group_by == "none" and "extras" in r.keys():
                raw = r["extras"] or ""
                try:
                    extra = json.loads(raw) if raw else {}
                except (TypeError, ValueError):
                    extra = {}
                if extra.get("category"):
                    text += f"\n  category: {extra['category']}"
                if extra.get("option"):
                    text += f"\n  option: {extra['option']}"
                for start_file, start_line, start_col, end_file, end_line, end_col in extra.get("ranges", []):
                    where = f"{self._rel(start_file)}:{start_line}:{start_col}"
                    if end_file == start_file:
                        where += f"-{end_line}:{end_col}"
                    else:
                        where += f" -> {self._rel(end_file)}:{end_line}:{end_col}"
                    text += f"\n  range: {where}"
                for note in extra.get("notes", []):
                    where = f"{self._rel(note.get('file', ''))}:{note.get('line', 0)}:{note.get('col', 0)}"
                    text += f"\n  {note.get('severity', 'note')}: {note.get('message', '')} at {where}"
                for fix in extra.get("fixits", []):
                    where = f"{self._rel(fix.get('file', ''))}:{fix.get('line', 0)}:{fix.get('col', 0)}"
                    where += f"-{fix.get('end_line', 0)}:{fix.get('end_col', 0)}"
                    text += f"\n  fixit: {where} -> {fix.get('value', '')!r}"
            return text
        rows = self._paged(sql, params, limit, cursor)
        scope = " in related translation units" if function else ""
        note = ""
        if has_origin and origin == "project":
            hidden = self.store.con.execute(
                "SELECT count(*) FROM diagnostics WHERE origin='toolchain'"
            ).fetchone()[0]
            if hidden:
                note = f"; {hidden} toolchain diagnostics hidden (use --origin toolchain)"
        return page(f"Diagnostics{scope}: {total} results (group_by={group_by}){note}",
                    (render(r) for r in rows), total, cursor, max_chars)

    def unresolved(self, limit=100, tu=None, file=None, category=None, *, group_by="evidence", reason=None,
                   cursor=0, max_chars=0, detail="full", function=None, include_candidates=True,
                   include_diagnostics=True):
        clauses, params = [], []
        if self.store.meta_get("mode") == "basic" and (reason or include_candidates):
            if reason:
                return "Call evidence was not indexed. Run `cppgraph index --mode standard`."
            include_candidates = False
        modern = self.store._has_column("unresolved_calls", "category")
        kind = "u.category" if modern else "'unknown'"
        evidence = self.store._has_column("unresolved_calls", "reason")
        why = "coalesce(nullif(u.reason,''),'unclassified')" if evidence else "'unclassified'"
        if reason:
            if not evidence:
                return "Call evidence unavailable. Run cppgraph index."
            if reason == "unclassified":
                clauses.append("u.reason IN ('','unclassified')")
            else:
                clauses.append("u.reason=?")
                params.append(reason)
        if category:
            clauses.append(kind + "=?")
            params.append(category)
        if function:
            nodes, err = self._resolve(function)
            if err:
                return err
            clauses.append("u.src IN (" + ",".join("?" for _ in nodes) + ")")
            params.extend(n["id"] for n in nodes)
        db = self.store.con
        ready = self.store.meta_get("call_reports") == "1"
        catalog = json.loads(self.store.meta_get("call_catalog") or "{}") if ready else {}
        # Resolve suffixes once per distinct path, then use the binary indexes.
        for column, value, table, field in (
            ("file", file, "uc_locations", "file"), ("tu", tu, "translation_units", "path")
        ):
            if not value:
                continue
            if ready and (column == "file" or self.store.meta_get("unit_ownership") == "1"):
                sub, bind = [], []
                path_filter(field, value, sub, bind)
                clauses.append(f"u.{column} IN (SELECT DISTINCT {field} FROM {table}" + where(sub) + ")")
                params.extend(bind)
            else:
                path_filter("u." + column, value, clauses, params)
        # Use the site index for selective raw reason queries too. Recheck
        # the reason on the original record because a site may have variants.
        if ready and group_by in ("none", "location") and reason and reason != "unclassified" and not (tu or function):
            clauses.append("(u.file,u.line,u.col) IN "
                           "(SELECT file,line,col FROM uc_facts WHERE reason=?)")
            params.append(reason)
        # Bind the leading key of ix_uc_page for raw TU diagnostics and
        # filtered location groups. Otherwise a suffix can scan every TU.
        if catalog and catalog["counts"] and not (category or tu or function) and (file or (
                reason and reason != "unclassified" and group_by in ("none", "location"))):
            clauses.append("u.category IN (" + ",".join("?" for _ in catalog["counts"]) + ")")
            params.extend(catalog["counts"])
        raw = " FROM unresolved_calls u"
        filters = where(clauses)
        aggregate = ready and not tu
        base = " FROM uc_facts u" if aggregate else raw
        weight = "sum(u.hits)" if aggregate else "count(*)"
        if catalog and not filters:
            counts = catalog["counts"]
        else:
            counts = dict(db.execute(f"SELECT {kind},{weight}" + base + filters + " GROUP BY 1 ORDER BY 1", params))
        matched = sum(counts.values())
        overall = matched
        if catalog:
            overall = sum(catalog["counts"].values())
        elif filters:
            overall = db.execute("SELECT coalesce(sum(hits),0) FROM uc_locations" if ready
                                 else "SELECT count(*) FROM unresolved_calls").fetchone()[0]
        if not matched:
            return (f"No unresolved calls match the filter ({overall} total in the index)."
                    if overall else "No unresolved calls.")
        header = (f"Unresolved calls ({matched} matching, {overall} in index):\n  "
                  + ", ".join(f"{k}={v}" for k, v in counts.items()))
        if self.store.meta_get("mode") == "basic":
            header += "\nCall evidence was not indexed. Run `cppgraph index --mode standard`."
        if (include_diagnostics and not (function or file or tu)
                and self.store.meta_get("incomplete_units") not in (None, "0")
                and db.execute("SELECT 1 FROM translation_units WHERE state='failed' LIMIT 1").fetchone()):
            header += "\nFailed TUs may retain stale evidence. See diagnostics."
        if include_diagnostics and (function or file or tu):
            note = self.unit_note("SELECT DISTINCT u.tu" + raw + filters, params)
            if note:
                header += "\n" + note

        def groups(query, order):
            # Avoid computing the entire aggregation a second time for pagination.
            rows = list(self._paged("SELECT g.*,count(*) OVER () AS total FROM (" + query + ") g"
                                    + order, params, limit, cursor))
            total = rows[0]["total"] if rows else db.execute(
                "SELECT count(*) FROM (" + query + ")", params).fetchone()[0]
            return rows, total

        if group_by == "location":
            order = " ORDER BY hits DESC,file,line,col"
            if ready and not (tu or category or reason or function):
                base = " FROM uc_locations u" + filters
                total = (catalog["locations"] if catalog and not filters else
                         db.execute("SELECT count(*)" + base, params).fetchone()[0])
                rows = self._paged("SELECT *" + base + order, params, limit, cursor)
            else:
                # Distinct TU counts cannot be added across evidence variants.
                col = "u.col" if modern else "0"
                sql = (f"SELECT u.file,u.line,{col} AS col,count(*) hits,count(distinct u.tu) units,"
                       "count(distinct u.ref_name) names,min(u.ref_name) label,"
                       f"group_concat(distinct {kind}) kinds" + raw + filters + " GROUP BY 1,2,3")
                rows, total = groups(sql, order)
            def location(r):
                label = r["label"] if r["names"] == 1 else f"{r['names']} names"
                return (f"[{r['kinds']}] {label} at {self._rel(r['file'])}:{r['line']}:{r['col']}"
                        f" ({r['hits']} records, {r['units']} TUs)")
            return page(header + f"\n{total} locations", map(location, rows), total, cursor, max_chars)
        if group_by not in ("none", "evidence"):
            key = {"reason": why, "function": "u.ref_name", "file": "u.file", "category": kind,
                   "declaration": "u.declaration" if modern else "''"}[group_by]
            sql = (f"SELECT {kind} AS kind,{key} AS label,{weight} AS hits" + base + filters
                   + " GROUP BY 1,2")
            rows, total = groups(sql, " ORDER BY hits DESC,kind,label")
            def grouped(r):
                label = r["label"] or "?"
                if group_by in ("file", "declaration"):
                    label = self._rel(label)
                return f"[{r['kind']}] {label}: {r['hits']}"
            return page(header + f"\n{total} groups", map(grouped, rows), total, cursor, max_chars)
        total = matched
        if group_by == "evidence" and evidence and self.store._has_column("unresolved_calls", "details"):
            if aggregate:
                total = (catalog["facts"] if catalog and not filters else
                         db.execute("SELECT count(*)" + base + filters, params).fetchone()[0])
                rows = self._paged("SELECT u.*" + base + filters + " ORDER BY u.file,u.line,u.col,u.tu,u.rowid",
                                   params, limit, cursor)
            else:
                rows, total = groups(CALL_FACTS + " u" + filters + " GROUP BY " + CALL_KEY,
                                     " ORDER BY " + CALL_KEY)
            if total < matched:
                header += f"\n{total} distinct evidence rows (group_by=none for all TUs)"
        elif catalog and not filters:
            # SQLite merges the sorted category scans using ix_uc_page.
            anchor = db.execute("SELECT pos,file,line,col FROM uc_seek WHERE pos<=? ORDER BY pos DESC LIMIT 1",
                                (cursor,)).fetchone()
            sql = " UNION ALL ".join(
                "SELECT u.*,u.rowid AS seq FROM unresolved_calls u "
                "WHERE category=? AND (file,line,col)>=(?,?,?)" for _ in counts)
            binds = [value for cat in counts for value in (cat, *anchor[1:])]
            rows = self._paged(sql + " ORDER BY file,line,col,tu,seq", binds, limit, cursor-anchor[0])
        else:
            rows = self._paged("SELECT u.*" + raw + filters + " ORDER BY u.file,u.line,"
                               + ("u.col," if modern else "") + "u.tu,u.rowid", params, limit, cursor)
        rows = list(rows)
        callers = {n["id"]: n["qualified"] or n["name"]
                   for n in self.store.get_nodes({r["src"] for r in rows})}

        def render(r):
            row = dict(r)
            loc = f"{self._rel(row['file'])}:{row['line']}"
            if row.get("col"):
                loc += f":{row['col']}"
            row["caller"] = callers.get(row["src"], row["src"])
            category = row.get("category", "unknown")
            text = f"- [{category}] {row['caller']} -> {row['ref_name']} at {loc}"
            if row.get("hits", 1) > 1:
                text += f" ({row['hits']} records, {row['units']} TUs)"
                if detail == "full":
                    text += f" [sample TU {self._rel(row['tu'])}]"
            elif detail == "full" and row.get("tu"):
                text += f"  [TU {self._rel(row['tu'])}]"
            reason = row.get("reason")
            if reason:
                text += f" [{reason}]"
            if detail != "summary" and row.get("details") not in (None, "", "{}"):
                info = json.loads(row["details"])
                if "receiver" in info:
                    text += f"\n  receiver: {info['receiver']} ({info['receiver_type']})"
                if detail == "full":
                    if info.get("object_type"):
                        text += f"\n  callable type: {info['object_type']}"
                    types = info.get("argument_types", [])
                    text += f"\n  arguments ({len(types)}): " + ", ".join(types)
                if "candidate_count" in info:
                    n = info["candidate_count"]
                    text += f"\n  {n} visible overload(s), target unresolved"
                    candidates = info["candidates"] if detail == "full" else info["candidates"][:3]
                    for item in candidates:
                        where = f"{self._rel(item['file'])}:{item['line']}:{item['col']}"
                        text += f"\n  candidate {item['name']} [{item['signature']}] at {where}"
                    if n > len(candidates):
                        text += f"\n  ... {n - len(candidates)} more (showing {len(candidates)})"
            if detail == "full":
                if category == "external" and row.get("declaration"):
                    text += f"\n  declaration: {row['declaration']}"
            if category == "indirect" and include_candidates and detail != "summary":
                targets, more, stops = self._pointer_targets(row)
                if not targets:
                    text += "\n  No concrete target found"
                    if detail == "full":
                        text += "".join(f"\n  traced to {stop}" for stop in stops)
                for index, (name, evidence) in enumerate(targets.values()):
                    if detail == "normal" and index == 3:
                        text += f"\n  ... {len(targets)-index} more candidates (detail=full)"
                        break
                    confidence = "low" if len(targets) > 1 or more or len(evidence) > 1 else "medium"
                    text += f"\n  candidate {name} [inferred, {confidence}]"
                    if detail == "full":
                        text += " via " + " <- ".join(evidence or [loc])
                    elif evidence:
                        text += " via " + evidence[0]
                if more:
                    text += "\n  Candidate traversal truncated"
            return text
        return page(header, map(render, rows), total, cursor, max_chars)

    def access_report(self, variable, function, access, scope, shared, group_by,
                      detail, limit, cursor, max_chars, include_diagnostics):
        clauses, params = [], []
        if variable:
            if "::" in variable:
                clauses.append("qualified=?")
            elif self.store.meta_get("short_variable_names") == "1":
                clauses.append("name=?")
            else:
                clauses.append("(name=? OR substr(qualified,-length(?)-2)='::'||?)")
                params.extend([variable, variable])
            params.append(variable)
        if scope:
            clauses.append("scope=?")
            params.append(scope)
        if function:
            nodes, err = self._resolve(function)
            if err:
                return err
            clauses.append("func IN (" + ",".join("?" for _ in nodes) + ")")
            params.extend(n["id"] for n in nodes)
        if shared:
            clauses.append("""var IN (
                SELECT var FROM variable_events WHERE scope IN ('global','field') AND func!=''
                AND kind IN ('read','write','readwrite','address','init')
                GROUP BY var HAVING count(distinct func)>1)""")
        if access != "all":
            clauses.append({"read": "kind IN ('read','readwrite')",
                            "write": "kind IN ('write','readwrite')",
                            "init": "kind='init'", "address": "kind='address'"}[access])
        # Header events can be repeated by many translation units.
        events = ("SELECT var,qualified,name,scope,func,file,line,col,kind,min(confidence) confidence,"
                  "min(expr) expr FROM variable_events" + where(clauses)
                  + " GROUP BY var,kind,file,line,col,func")
        if group_by == "none":
            sql = f"SELECT count(*) OVER () total,e.*,n.qualified AS owner FROM ({events}) e LEFT JOIN nodes n ON e.func=n.id"
            order = " ORDER BY e.file,e.line,e.col,e.var,e.kind,e.func"
        else:
            key = {"variable": "var", "function": "func", "file": "file"}[group_by]
            sql = (f"SELECT count(*) OVER () total,{key} AS id,min(qualified) label,count(*) hits,"
                   "sum(kind IN ('read','readwrite')) reads,sum(kind IN ('write','readwrite')) writes,"
                   "count(distinct nullif(func,'')) functions "
                   f"FROM ({events}) GROUP BY {key}")
            order = " ORDER BY hits DESC,id"
        def render(r):
            if group_by not in ("none", "evidence"):
                label = r["label"]
                if group_by == "file":
                    label = self._rel(r["id"])
                if group_by == "function":
                    label = self._func_label(r["id"]) or "(global)"
                return (f"{label}: {r['hits']} events, reads={r['reads']}, writes={r['writes']}, "
                        f"functions={r['functions']}")
            tag = " [inferred]" if r["confidence"] < 1 else ""
            text = f"[{r['kind']}]{tag} {r['qualified'] or r['name']} {r['owner'] or r['func']}"
            text += f" {self._rel(r['file'])}:{r['line']}:{r['col']}"
            if detail == "full":
                text += " " + r["expr"]
            return text
        # A window count avoids running the shared-variable aggregation twice.
        rows = self._paged(sql + order, params, limit, cursor)
        first = rows.fetchone()
        if first is None:
            return "No variable access results on this page."
        total = first["total"]
        rows = chain([first], rows)
        header = f"Variable access ({access}, group_by={group_by}): {total} results"
        if include_diagnostics and (variable or function):
            note = self.unit_note("SELECT DISTINCT tu FROM variable_events" + where(clauses), params)
            if note:
                header += "\n" + note
        return page(header,
                    map(render, rows), total, cursor, max_chars)

    def indirect_relations(self, nodes, reverse, candidates, limit, detail):
        if self.store.meta_get("mode") == "basic":
            return "Callable evidence was not indexed. Run `cppgraph index --mode standard`."
        if not self.store._has_column("unresolved_calls", "category"):
            return "Run cppgraph index to trace indirect calls."
        ids = {n["id"] for n in nodes}
        if not reverse:
            return self.unresolved(limit, category="indirect", function="id:" + nodes[0]["id"],
                                   detail=detail, include_candidates=candidates, include_diagnostics=False)
        lines = ["Possible indirect callers [inferred]:"]
        for row in self.store.con.execute(
            "SELECT * FROM unresolved_calls WHERE category='indirect' ORDER BY file,line,col,tu,rowid"
        ):
            targets, more, _ = self._pointer_targets(dict(row))
            if not any("fn:" + nid in targets for nid in ids):
                continue
            if limit and len(lines) > limit:
                lines.append("  ... more")
                break
            caller = self._func_label(row["src"])
            lines.append(f"  candidate caller {caller} via {row['ref_name']} at "
                         f"{self._rel(row['file'])}:{row['line']} [inferred]")
        return "\n".join(lines) if len(lines) > 1 else "No indirect callers identified."
