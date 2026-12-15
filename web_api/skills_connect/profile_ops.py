"""Path-free plan projection, byte-exact edits and append-only CLI receipts."""
import codecs
import ctypes
import json
import os
import re
import tomllib

from . import ledger
from .managed import asset, checksum, locate, new_id, replace, require, transaction
from .paths import checked, digest
from .scanner import config_entries, entry_key, read_config


def _dpapi(data, encrypt):
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    buf = ctypes.create_string_buffer(data)
    src, dest = Blob(len(data), ctypes.addressof(buf)), Blob()
    api = ctypes.windll.crypt32
    call = api.CryptProtectData if encrypt else api.CryptUnprotectData
    if not call(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dest)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(dest.data, dest.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dest.data))


def _protect(db, roots, identity, data, encrypt):
    if os.name == "nt":
        return _dpapi(data, encrypt)
    # POSIX: two private 0600 shares. Neither file alone contains configuration.
    key = asset(db, roots, "shares", identity)
    if encrypt:
        pad = os.urandom(len(data))
        replace(key, pad, lambda: require(not key.exists()))
    else:
        pad = key.read_bytes()
    return bytes(a ^ b for a, b in zip(data, pad, strict=True))


def _boundaries(text):
    """Only operate on standalone array tables. Ignore apparent keys in multiline strings."""
    for match in re.finditer(r"(?m)^[ \t]*(?:\[|enabled[ \t]*=).*", text):
        try:
            tomllib.loads(text[:match.start()])
        except tomllib.TOMLDecodeError:
            continue
        yield match


def _render(raw, entries, changes):
    text = raw.decode("utf-8-sig")
    bom = codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b""
    newline = "\r\n" if "\r\n" in text else "\n"
    blocks, current = [], None
    for match in _boundaries(text):
        line = match[0].strip()
        if line.startswith("["):
            current = None
            if re.fullmatch(r"\[\[\s*skills\s*\.\s*config\s*\]\]\s*(?:#.*)?", line):
                current = [match.end(), None]
                blocks.append(current)
        elif current is not None:
            bit = re.match(r"\s*enabled\s*=\s*(true|false)\b", match[0])
            require(bit is not None)
            current[1] = (match.start()+bit.start(1), match.start()+bit.end(1))
    require(len(blocks) == len(entries))
    edits, extra = [], []
    expected = list(entries)
    for path, enable in changes:
        key, value = entry_key(path), str(enable).lower()
        indices = [i for i, entry in enumerate(entries) if entry[0] == key]
        require(len(indices) <= 1)
        if indices:
            index = indices[0]
            header, span = blocks[index]
            if span:
                edits.append((*span, value))
            else:
                # regex consumed the carriage return but not the line feed
                end = header - int(text[header-1:header] == "\r")
                edits.append((end, end, newline+"enabled = "+value))
            expected[index] = (key, enable)
        else:
            extra.extend(["[[skills.config]]", "path = "+json.dumps(path, ensure_ascii=False), "enabled = "+value])
            expected.append((key, enable))
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start]+replacement+text[end:]
    if extra:
        text += (newline if text and not text.endswith("\n") else "") + newline.join(extra) + newline
    result = bom + text.encode()
    require(config_entries(result) == expected)
    return result


def _prepare(db, roots, name):
    scope = roots.scope_id
    profile = ledger.profiles(db, scope, name)["profiles"][0]
    targets = {k: action == "enable" for action in ("enable", "disable") for k in profile[action]}
    valid = {r[0] for r in db.execute("""SELECT i.skill_key FROM inventory i JOIN skill_snapshots s
        ON s.id=i.snapshot_id WHERE i.scope_id=? AND s.issues_json='[]'""", (scope,))}
    require(targets.keys() <= valid)
    folders = locate(roots, targets)
    raw = read_config(roots)
    entries = config_entries(raw or b"")
    changes, diff = [], []
    for key, enable in sorted(targets.items()):
        path = str(checked(folders[key]/"SKILL.md"))
        require(os.path.isfile(path))
        old = [v for k, v in entries if k == entry_key(path)]
        require(len(old) <= 1)
        before = old[0] if old else None
        if before != enable:
            changes.append((path, enable))
            diff.append({"skillKey": key, "from": before, "to": enable, "action": "enable" if enable else "disable"})
    updated = _render(raw or b"", entries, changes)
    plan = {"profile": name, "configExists": raw is not None, "baseConfigSha256": checksum(raw),
            "afterConfigSha256": checksum(updated), "affected": len(diff), "diff": diff}
    plan["planSha256"] = digest(json.dumps([scope, profile, plan], sort_keys=True, separators=(",", ":")))
    return plan, raw, updated


def plan(db, roots, name):
    return _prepare(db, roots, name)[0]


def apply(db, roots, name, approval):
    with transaction(db) as commit:
        preview, before, after = _prepare(db, roots, name)
        require(preview["affected"] and approval == preview["planSha256"])
        identity = new_id()
        backup = asset(db, roots, "profiles", identity)
        replace(backup, _protect(db, roots, identity, before or b"", True), lambda: require(not backup.exists()))
        require(_protect(db, roots, identity, backup.read_bytes(), False) == (before or b""))
        db.execute("""INSERT INTO profile_applies VALUES(?,?,?,?,?,?,?,?, 'APPLIED',?,NULL)""",
                   (identity, roots.scope_id, name, approval, checksum(before), checksum(after), before is not None,
                    "profiles/"+identity, ledger.now().isoformat()))
        roots.codex.mkdir(exist_ok=True)
        commit(roots.codex/"config.toml", before, after, lambda: require(read_config(roots) == before))
        require(read_config(roots) == after)
    return {"applyId": identity, "status": "APPLIED", "planSha256": approval}


def rollback(db, roots, apply_id):
    with transaction(db) as commit:
        r = db.execute("SELECT * FROM profile_applies WHERE scope_id=? AND apply_id=? AND status='APPLIED'",
                       (roots.scope_id, apply_id)).fetchone()
        current = read_config(roots)
        require(r and current is not None and checksum(current) == r["after_sha256"])
        backup = asset(db, roots, "profiles", apply_id).read_bytes()
        raw = _protect(db, roots, apply_id, backup, False)
        require(checksum(raw) == r["before_sha256"])
        restored = raw if r["existed"] else None
        db.execute("""INSERT INTO profile_applies VALUES(?,?,?,?,?,?,?,?, 'ROLLED_BACK',?,?)""",
                   (new_id(), roots.scope_id, r["profile"], r["plan_sha256"], r["before_sha256"], r["after_sha256"],
                    r["existed"], r["backup_rel_path"], ledger.now().isoformat(), apply_id))
        commit(roots.codex/"config.toml", current, restored, lambda: require(read_config(roots) == current))
        require(read_config(roots) == restored)
    return {"applyId": apply_id, "status": "ROLLED_BACK"}
