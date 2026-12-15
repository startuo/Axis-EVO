"""Extract allowlisted events only. Never serialize a message, command or result."""
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
import re

from .paths import checked, digest, unsafe

MAX_LINE = 4 << 20
READ = re.compile(r"""(?:^|[;&|\n"'=({\x60])\s*(?:Get-Content|cat|gc|type)\s+(?:(?:-(?:Raw|Path|LiteralPath)|-Encoding\s+[\w-]+)\s+)*["']?([^'"\r\n;|\x60]+?[/\\]SKILL\.md)(?=["'\s;|\x60)]|$)""", re.I)
EXPLICIT = re.compile(r"(?<![\w$\\])\$([\w-]+(?:\.[\w-]+)*)(?![\w-])")
TAG = re.compile(r"<skill>\s*<name>([^<]+)</name>\s*<path>([^<]+)</path>", re.I)


def norm(s):
    return os.path.normcase(s.replace("\\", "/")).replace("\\", "/")


def success(output):
    if isinstance(output, list):
        receipts = [part["text"] for part in output if isinstance(part, dict)
                    and isinstance(part.get("text"), str) and part["text"].lstrip().startswith("{")]
        return bool(receipts) and all(success(r) for r in receipts)
    if not isinstance(output, str):
        return False
    if re.match(r"^(?:Chunk ID: [^\n]+\n)?(?:Wall time: [^\n]+\n)?(?:Process exited with code 0|Exit code: 0)\b", output):
        return True
    try:
        receipt = json.loads(output)
    except (ValueError, RecursionError):
        return False
    if not isinstance(receipt, dict):
        return False
    meta = receipt.get("metadata", receipt.get("value", receipt))
    return isinstance(meta, dict) and type(meta.get("exit_code")) is int and meta["exit_code"] == 0


class Catalog:
    def __init__(self, snapshots, roots):
        self.names = defaultdict(list)
        self.paths = {}
        for snap in snapshots:
            item = snap.fields
            if item["issues_json"] != "[]":
                continue
            key = item["skill_key"]
            self.names[item["name"]].append(key)
            path = snap.folder/"SKILL.md"
            self.paths[norm(str(path))] = key
            alias = item["source_alias"]
            if alias in {"agents", "codex"}:
                suffix = norm(str(path.relative_to(roots.sources()[alias])))
                for prefix in ("~", "$home", "$env:userprofile"):
                    self.paths[norm(f"{prefix}/.{alias}/skills/{suffix}")] = key
        self.signature = digest("v3"+json.dumps(sorted(self.paths.items()))+json.dumps(self.names, sort_keys=True))

    def unique(self, name):
        keys = self.names.get(name, [])
        return keys[0] if len(keys) == 1 else None

    def signals(self, p, pending):
        kind = p.get("type")
        if kind == "message" and p.get("role") == "user":
            for part in p.get("content", []):
                if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                    continue
                text = part["text"].strip()
                if text.startswith("<skill>"):
                    for name, path in TAG.findall(text):
                        key = self.paths.get(norm(path))
                        if key in self.names.get(name, []):
                            yield key, "SKILL_TAG"
                elif not text.startswith(("<", "# AGENTS.md")):
                    for name in set(EXPLICIT.findall(re.sub(r"\x60{3}.*?\x60{3}|\x60[^\x60]*\x60", "", text, flags=re.S))):
                        yield self.unique(name), "EXPLICIT_REQUEST"
        elif kind in ("skill_invocation", "skill_activated"):
            if isinstance(p.get("name"), str):
                yield self.unique(p["name"]), "SKILL_EVENT"
        elif kind in ("function_call", "custom_tool_call") and isinstance(p.get("call_id"), str):
            if kind == "function_call" and p.get("name") in ("exec_command", "shell_command"):
                args = json.loads(p["arguments"])
                cmd = args.get("cmd", args.get("command"))
            elif kind == "custom_tool_call" and p.get("name") == "exec":
                if not re.search(r"\bexec_command\s*\(", p["input"]):
                    return
                cmd = p["input"].replace("\\\\", "\\").replace('\\"', '"')
            else:
                return
            if isinstance(cmd, str):
                keys = {self.paths[norm(path)] for path in READ.findall(cmd) if norm(path) in self.paths}
                if keys:
                    pending[p["call_id"]] = keys
        elif kind in ("function_call_output", "custom_tool_call_output"):
            keys = pending.pop(p.get("call_id"), ())
            if keys and success(p.get("output")):
                for key in keys:
                    yield key, "READ_RECEIPT"


def parse(path, catalog, file_id):
    pending, rows, dropped = {}, set(), 0
    session = file_id
    with path.open("rb") as stream:
        while raw := stream.readline(MAX_LINE+1):
            if len(raw) > MAX_LINE:
                while raw and not raw.endswith(b"\n"):
                    raw = stream.readline(MAX_LINE+1)
                dropped += 1
                continue
            try:
                event = json.loads(raw)
                p = event["payload"]
                if event["type"] == "session_meta" and isinstance(p.get("id"), str):
                    session = digest(p["id"])
                elif event["type"] in ("response_item", "event_msg"):
                    if event["type"] == "event_msg" and p.get("type") not in ("skill_invocation", "skill_activated"):
                        continue
                    for key, kind in catalog.signals(p, pending):
                        if key:
                            dt = datetime.fromisoformat(event["timestamp"])
                            if dt.tzinfo is not None:
                                rows.add((key, session, dt.astimezone(timezone.utc).isoformat(), kind))
            except (AttributeError, KeyError, ValueError, TypeError, RecursionError, OverflowError):
                dropped += 1
    return rows, dropped


def logs(roots):
    for name in (("sessions", "archived_sessions") if roots.archived else ("sessions",)):
        root = checked(roots.codex/name)
        if not root.is_dir():
            continue
        folders = [root]
        while folders:
            for entry in folders.pop().iterdir():
                if unsafe(entry):
                    continue
                if entry.is_dir():
                    folders.append(entry)
                elif entry.suffix == ".jsonl" and entry.is_file():
                    yield entry


def observe(db, roots, snapshots):
    catalog = Catalog(snapshots, roots)
    scope = roots.scope_id
    cached = {row["file_id"]: row for row in db.execute("SELECT * FROM session_cache WHERE scope_id=?", (scope,))}
    reused = parsed = 0
    for file in logs(roots):
        fid = digest(file.relative_to(roots.codex).as_posix())
        info = file.stat()
        old = cached.pop(fid, None)
        stamp = (info.st_mtime_ns, info.st_size, catalog.signature)
        if old and stamp == (old["mtime_ns"], old["size"], old["catalog"]):
            reused += 1
            continue
        rows, dropped = parse(file, catalog, fid)
        parsed += 1
        db.execute("DELETE FROM session_cache WHERE scope_id=? AND file_id=?", (scope, fid))
        db.execute("INSERT INTO session_cache VALUES (?,?,?,?,?,?)", (scope, fid, *stamp, dropped))
        db.executemany("""INSERT INTO skill_observations
            (scope_id,file_id,skill_key,session_hash,observed_at,signal_kind) VALUES (?,?,?,?,?,?)""",
                       [(scope, fid, *r) for r in rows])
    db.executemany("DELETE FROM session_cache WHERE scope_id=? AND file_id=?", [(scope, f) for f in cached])
    return {"parsed": parsed, "reused": reused}
