"""Closed-scope stdio MCP. No scanner, free-text rationale or configuration mutation."""
import json
import re
import sqlite3

from . import ledger, meta_rsi, profile_ops, queries

FRAME = 65536
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TEXT = {"type": "string", "minLength": 1, "maxLength": 96, "pattern": r"^[\w.-]+$"}
DAYS = {"type": "integer", "minimum": 1, "maximum": 3650}
PAGE = {"offset": {"type": "integer", "minimum": 0, "maximum": 1000000},
        "limit": {"type": "integer", "minimum": 1, "maximum": 12}}


def tool(name, description, fields, required=()):
    return {"name": "axis_skills_"+name, "description": description,
            "inputSchema": {"type": "object", "properties": fields, "required": list(required),
                            "additionalProperties": False},
            "annotations": {"readOnlyHint": name != "propose", "destructiveHint": False, "openWorldHint": False}}


TOOLS = {entry["name"]: entry for entry in (
    tool("inventory", "Last explicit scan. Page through skills by offset.", {**PAGE, "days": DAYS}),
    tool("audit", "Static estimates and activity. Select a paged detail section.",
         {**PAGE, "days": DAYS, "section": {"type": "string", "enum": [
             "top15", "duplicates", "conflicts", "backups", "zombies", "suggestions", "zeroSignal"]}}),
    tool("inspect", "List versions by skill name/key. Set version to page its file manifest.",
         {**PAGE, "skill": TEXT, "version": {"type": "integer", "minimum": 1, "maximum": 2147483647}}, ("skill",)),
    tool("diff", "Compare two snapshot IDs (as strings), source aliases or bundle hashes.",
         {**PAGE, "skill": TEXT, "a": TEXT, "b": TEXT}, ("skill",)),
    tool("evidence", "Pseudonymous activity signals, never version evidence.",
         {**PAGE, "skill": TEXT, "days": DAYS}, ("skill",)),
    tool("propose", "Queue human review against current snapshot. Never edits a Skill.",
         {"skillKey": TEXT, "proposalType": {"type": "string", "enum": list(ledger.TYPES)},
          "baseBundleSha256": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
          "rationale": {"type": "string", "enum": list(ledger.REASONS)}},
         ("skillKey", "proposalType", "baseBundleSha256")),
    tool("evolve_status", "Read TRAIN diagnostics, candidates, arm totals, holdout results and budgets.",
         {**PAGE, "runId": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}),
    tool("meta_report", "Read scoped strategy versions, verified outcomes and suggested skills.",
         {**PAGE, "bucket": {"type": "string", "enum": ["all", "mock", "real"]},
          "section": {"type": "string", "enum": ["items", "matrix", "priorityQueue"]}}),
    tool("profile_plan", "Preview a named profile. Does not change host configuration.",
         {**PAGE, "profile": TEXT}, ("profile",)),
    tool("profile", "List saved profiles or export one declarative diff.", {**PAGE, "profile": TEXT}),
)}


def validate(name, args):
    if type(name) is not str or name not in TOOLS:
        raise ValueError
    schema = TOOLS[name]["inputSchema"]
    fields = schema["properties"]
    if type(args) is not dict or args.keys()-fields.keys() or set(schema["required"])-args.keys():
        raise ValueError
    for k, v in args.items():
        f = fields[k]
        if f["type"] == "integer":
            if type(v) is not int or not f["minimum"] <= v <= f["maximum"]:
                raise ValueError
        elif (type(v) is not str or len(v) > f.get("maxLength", 96)
              or "pattern" in f and not re.fullmatch(f["pattern"], v)
              or "enum" in f and v not in f["enum"]):
            raise ValueError


def call(db, scope, name, args, roots=None):
    validate(name, args)
    params = dict(args)
    start = params.pop("offset", 0)
    stop = start + params.pop("limit", 8)

    def page(data, field):
        rows = data[field]
        return {**data, field: rows[start:stop], "count": len(rows), "nextOffset": stop if stop < len(rows) else None}

    match name.removeprefix("axis_skills_"):
        case "inventory" | "audit":
            part = params.pop("section", "items" if name.endswith("inventory") else "top15")
            data = queries.report(db, scope, **params)
            return page({k: data[k] for k in ("summary", "days", "notice", "coverage", part)}, part)
        case "inspect":
            rows = queries.versions(db, scope, params["skill"])
            if "version" in params:
                for version in rows:
                    if version["id"] == params["version"]:
                        return page(version, "files")
                raise ValueError
            for row in rows:
                row["fileCount"] = len(row.pop("files"))
            return page({"versions": rows}, "versions")
        case "diff":
            return page(queries.diff(db, scope, **params), "changes")
        case "evidence":
            return page(queries.evidence(db, scope, **params), "events")
        case "propose":
            return ledger.propose(db, scope, **params)
        case "meta_report":
            section = params.pop("section", "items")
            report = meta_rsi.report(db, scope, **params)
            data = page({k: report[k] for k in ("schemaVersion", "bucket", "queueBucket", section)}, section)
            while len(encode(data).encode()) > FRAME // 3:
                if len(data[section]) <= 1:
                    raise ValueError
                data[section].pop()
                data["nextOffset"] = start + len(data[section])
            return data
        case "evolve_status":
            # Each result is sent twice (structured and text). Keep pages within the wire budget.
            data = queries.runs(db, scope, params.get("runId"), start, stop-start)
            while len(data["items"]) > 1 and len(encode(data).encode()) > FRAME // 3:
                data["items"].pop()
                data["nextOffset"] = start + len(data["items"])
            return data
        case "profile_plan":
            if roots is None or scope != roots.scope_id:
                raise ValueError
            return page(profile_ops.plan(db, roots, params["profile"]), "diff")
        case "profile":
            return page(ledger.profiles(db, scope, **params), "profiles")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def error(code, message, identity=None):
    return {"jsonrpc": "2.0", "id": identity, "error": {"code": code, "message": message}}


def valid_id(value):
    return (re.fullmatch(r"[!-~]{1,128}", value) and not re.search(
        r"(?i)(?<![a-z0-9])(?:sk-|gh[pousr]_|github_pat_|AKIA|xox[baprs]-)[\w-]{6,}|bearer|(?:api[_-]?key|token|secret|password)[:=]"
        r"|[a-z]:[\\/]|eyJ[\w-]+\.[\w-]+\.", value))


def dispatch(db, scope, req, ready, roots=None):
    if (type(req) is not dict or req.get("jsonrpc") != "2.0" or type(req.get("method")) is not str
            or type(req.get("id")) not in (str, int, type(None)) or len(str(req.get("id"))) > 128
            or isinstance(req.get("id"), str) and not valid_id(req["id"])):
        return error(-32600, "Invalid request")
    if "id" not in req:
        return None
    identity, method, p = req["id"], req["method"], req.get("params", {})
    if type(p) is not dict or req.keys()-{"id", "method", "jsonrpc", "params"}:
        return error(-32602, "Invalid params", identity)
    if method == "initialize" and not ready:
        version = p.get("protocolVersion")
        result = {"protocolVersion": version if version in VERSIONS else VERSIONS[0],
                  "serverInfo": {"name": "axis-skills", "version": "3.0.0"},
                  "capabilities": {"tools": {"listChanged": False}}}
    elif method == "ping":
        result = {}
    elif not ready:
        return error(-32002, "Initialize first", identity)
    elif method == "tools/list" and not p.keys()-{"_meta"}:
        result = {"tools": list(TOOLS.values())}
    elif method == "tools/call" and not p.keys()-{"name", "arguments", "_meta"}:
        try:
            data = call(db, scope, p.get("name"), p.get("arguments", {}), roots)
        except (ValueError, OSError, sqlite3.Error):
            return error(-32602, "Invalid arguments, scope or snapshot", identity)
        result = {"structuredContent": data, "content": [{"type": "text", "text": encode(data)}], "isError": False}
    else:
        return error(-32601, "Unsupported method or parameters", identity)
    return {"jsonrpc": "2.0", "id": identity, "result": result}


def serve(db, scope, source, output, *, roots=None):
    ready = False
    while raw := source.readline(FRAME+1):
        if len(raw) > FRAME:
            while raw and not raw.endswith(b"\n"):
                raw = source.readline(FRAME+1)
            reply = error(-32700, "Frame exceeds 64 KiB")
        else:
            try:
                req = json.loads(raw.decode("utf8"))
                reply = dispatch(db, scope, req, ready, roots)
                if reply is None:
                    continue
                if "result" in reply and req["method"] == "initialize":
                    ready = True
            except (ValueError, RecursionError):
                reply = error(-32700, "Parse error")
        payload = (encode(reply)+"\n").encode("utf8", "backslashreplace")
        if len(payload) > FRAME:
            payload = (encode(error(-32001, "Reduce page size", reply["id"]))+"\n").encode()
        output.write(payload)
        output.flush()
