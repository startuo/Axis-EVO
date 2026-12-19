"""Authenticated desktop projection. Host roots and database are never request fields."""
import sqlite3

from .schemas import ApiError
from .skills_connect import ledger, meta_rsi, queries
from .skills_connect.paths import Roots


def handle(path, body=None):
    try:
        roots = Roots.local()
        scope = roots.scope_id
        with ledger.connect(roots, readonly=body is None) as db:
            if path == "/api/skills-connect/mode":
                if body is None:
                    return ledger.mode(db, scope)
                if type(body) is not dict or body.keys() != {"mode"}:
                    raise ValueError
                current = ledger.mode(db, scope)
                return ledger.set_mode(db, scope, {**body, **{k: current[k] for k in ledger.CAPS}})
            if path == "/api/skills-connect/meta/report" and body is None:
                data = meta_rsi.report(db, scope)
                return {k: data[k] for k in ("schemaVersion", "items", "priorityQueue")}
            if path == "/api/skills-connect/evolve/runs" and body is None:
                return queries.runs(db, scope, limit=5)
            if path == "/api/skills-connect/proposals":
                return ledger.proposals(db, scope)
            if path == "/api/skills-connect/codex/audit":
                result = queries.report(db, scope)
                enabled = {i["skillKey"] for i in result["items"]
                           if i["class"] != "curated" and i["hostEnabled"] is not False}
                result["summary"]["activeOverlaps"] = sum(
                    enabled.issuperset(pair["keys"]) for pair in result["conflicts"])
                return {k: result[k] for k in ("days", "summary", "coverage", "notice", "duplicates",
                                                "conflicts", "zombies", "top15")}
    except ValueError:
        raise ApiError("SKILLS_CONNECT_INVALID", "请核对档位和本地账本。", 400) from None
    except (OSError, sqlite3.Error):
        raise ApiError("SKILLS_CONNECT_UNAVAILABLE", "暂时无法读取本地体检账本。", 503) from None
    raise ApiError("ROUTE_NOT_FOUND", "The route does not exist.", 404)
