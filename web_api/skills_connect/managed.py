"""Shared local CLI commit point. No paths from a receipt are followed."""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import tempfile
import uuid

from .paths import checked
from .scanner import locations, manifest


def new_id():
    return uuid.uuid4().hex


def asset(db, roots, kind, identity):
    if not re.fullmatch("[0-9a-f]{32}", identity):
        raise ValueError("invalid asset")
    ledger = Path(db.execute("PRAGMA database_list").fetchone()[2])
    root = ledger.with_name(ledger.name + ".assets")
    path = roots.database(root / kind / identity)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def locate(roots, keys):
    found = {key: checked(folder) for _, folder, blocked, key in locations(roots)
             if not blocked and key in keys}
    if found.keys() != set(keys):
        raise ValueError("unavailable target")
    return found


def bundle(folder):
    return manifest(checked(folder))[0]


def checksum(data):
    return sha256(data or b"").hexdigest()


def replace(path, data, verify):
    checked(path)
    if data is None:
        verify()
        path.unlink()
        return
    handle, name = tempfile.mkstemp(dir=path.parent.parent if path.name == "SKILL.md" else path.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if path.exists():
            os.chmod(name, path.stat().st_mode & 0o777)
        verify()
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def require(condition):
    if not condition:
        raise ValueError("changed state or missing approval")


@contextmanager
def transaction(db):
    """Serialize receipts. If commit fails, compensate only our own unchanged bytes."""
    changes = []

    def commit_file(path, before, after, verify):
        def guard():
            current = checked(path).read_bytes() if path.exists() else None
            require(current == before)
            verify()
        replace(path, after, guard)
        changes.append((path, before, after))

    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield commit_file
    except BaseException:
        for path, before, after in reversed(changes):
            def guard():
                require((checked(path).read_bytes() if path.exists() else None) == after)
            replace(path, before, guard)
        raise
