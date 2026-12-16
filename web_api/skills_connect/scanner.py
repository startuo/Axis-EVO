"""Read-only discovery. Partial bundles are never admitted as valid versions."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tomllib

from .auditor import keywords, score, tokens
from .paths import checked, digest, identifier, label, unsafe

MAX_FILES = 4096
MAX_BYTES = 64 << 20
MAX_BUNDLE = 256 << 20
MAX_MARKDOWN = 2 << 20


def frontmatter(text):
    """Bounded YAML scalar subset. Never instantiate YAML tags, aliases or objects."""
    lines = text.splitlines(keepends=True)
    errors, values = [], {}
    end = next((i for i, line in enumerate(lines[1:257], 1) if line.rstrip() == "---"), None)
    if not lines or lines[0].rstrip() != "---" or end is None:
        return "", "", text, ["FRONTMATTER"]
    i = 1
    while i < end:
        line = lines[i].rstrip()
        i += 1
        if not line or line.lstrip().startswith("#"):
            continue
        field = re.fullmatch(r"([\w-]+):(?:[ \t]+(.*))?", line)
        if not field:
            errors.append("YAML_SYNTAX")
            continue
        key, raw = field.groups()
        value = (raw or "").strip()
        block = []
        while i < end and (lines[i].startswith(" ") or not lines[i].strip()):
            block.append(lines[i].strip())
            i += 1
        if key not in ("name", "description"):
            continue
        if key in values:
            errors.append("DUPLICATE_FIELD")
        if re.fullmatch(r"[>|][+-]?(?:\s+#.*)?", value):
            value = " ".join(block)
        else:
            value = " ".join([value, *block]).strip()
            if value.startswith(("'", '"')):
                match = re.fullmatch(r"""('(?:[^']|'')*'|"(?:[^"\\]|\\.)*")(?:\s+#.*)?""", value)
                if not match:
                    errors.append("YAML_QUOTE")
                elif value[0] == "'":
                    value = match[1][1:-1].replace("''", "'")
                else:
                    try:
                        value = json.loads(match[1])
                        value.encode("utf8")
                    except ValueError:
                        errors.append("YAML_QUOTE")
            else:
                value = re.split(r"\s+#", value)[0]
                if value.startswith(("[", "{", "&", "*", "!", "#", "- ")) or ": " in value:
                    errors.append("YAML_SCALAR")
                if value.lower() in {"null", "~"}:
                    value = ""
        values[key] = value.strip()
    name, description = values.get("name", ""), values.get("description", "")
    if not identifier(name):
        errors.append("INVALID_NAME" if name else "MISSING_NAME")
    if not description:
        errors.append("EMPTY_DESCRIPTION" if "description" in values else "MISSING_DESCRIPTION")
    return name, description, "".join(lines[end+1:]), sorted(set(errors))


def candidates(root):
    """A directory with SKILL.md owns all its descendants, including examples."""
    pending = [(root, 0)]
    visited = 0
    while pending:
        folder, depth = pending.pop()
        if depth > 24 or visited > 10000:
            raise ValueError("discovery limit")
        visited += 1
        if depth and unsafe(folder):
            yield folder, "LINK_BLOCKED"
            continue
        if depth and (os.path.lexists(folder/"SKILL.md") or ".bak" in folder.name.lower()):
            yield folder, None
            continue
        children = sorted((p for p in folder.iterdir() if unsafe(p) or p.is_dir()), reverse=True)
        if depth and not children:
            yield folder, None
        else:
            pending.extend((child, depth+1) for child in children)


class IncompleteBundle(Exception):
    """An allowlisted reason code, never an OS exception containing host paths."""


def manifest(folder, *, replacement=None):
    records, size, markdown = [], 0, b""
    pending = [folder]
    visited = 0
    while pending:
        for path in pending.pop().iterdir():
            visited += 1
            if visited > MAX_FILES or len(path.relative_to(folder).parts) > 32:
                raise IncompleteBundle("ENTRY_LIMIT")
            if unsafe(path):
                raise IncompleteBundle("LINK_BLOCKED")
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
                continue
            rel = path.relative_to(folder).as_posix()
            if not stat.S_ISREG(info.st_mode):
                raise IncompleteBundle("NON_REGULAR")
            size += info.st_size
            limit = MAX_MARKDOWN if rel == "SKILL.md" else MAX_BYTES
            if info.st_size > limit or size > MAX_BUNDLE:
                raise IncompleteBundle("BYTE_LIMIT")
            with path.open("rb") as src:
                data = src.read(info.st_size+1)
            if len(data) != info.st_size or path.stat().st_mtime_ns != info.st_mtime_ns:
                raise IncompleteBundle("FILE_CHANGED")
            if rel == "SKILL.md":
                if replacement is not None:
                    data = replacement
                markdown = data
            records.append([rel, len(data), hashlib.sha256(data).hexdigest()])
    records.sort()
    bundle = digest(json.dumps(records, ensure_ascii=False, separators=(",", ":")))
    files = [{"path": "/".join(map(label, path.split("/"))), "bytes": n, "sha256": sha}
             for path, n, sha in records]
    return bundle, files, size, markdown


@dataclass
class Snapshot:
    folder: Path  # Ephemeral. Only the explicit column list below crosses the privacy boundary.
    fields: dict
    enabled: bool | None = None


def entry_key(value):
    return os.path.normcase(os.path.normpath(os.path.expanduser(value)))


def config_entries(data):
    # No generic config object crosses this boundary.
    skills = tomllib.loads(data.decode("utf-8-sig")).get("skills", {})
    rows = skills.get("config", []) if isinstance(skills, dict) else []
    if not isinstance(rows, list):
        raise ValueError("invalid skills config")
    return [(entry_key(row["path"]), row.get("enabled") if type(row.get("enabled")) is bool else None)
            if isinstance(row, dict) and isinstance(row.get("path"), str) else (None, None) for row in rows]


def read_config(roots):
    path = checked(roots.codex / "config.toml")
    return path.read_bytes() if path.exists() else None


def locations(roots):
    for alias, source in roots.sources().items():
        checked(source)
        if source.exists():
            for folder, blocked in candidates(source):
                yield alias, folder, blocked, alias + "-" + digest(folder.relative_to(source).as_posix())[:24]


def discover(roots):
    settings = dict(config_entries(read_config(roots) or b""))
    for alias, folder, blocked, key in locations(roots):
        yield snapshot(alias, roots.sources()[alias], folder, blocked, key, settings)


def snapshot(alias, source, folder, blocked, key, settings):
    rel = folder.relative_to(source)
    category = ("backup" if any(".bak" in p.casefold() for p in rel.parts) else
                "system" if ".system" in rel.parts else
                "curated" if ".curated" in rel.parts else "custom")
    errors = [blocked] if blocked else []
    bundle, files, size, markdown = None, [], 0, b""
    if not blocked:
        try:
            bundle, files, size, markdown = manifest(folder)
        except OSError:
            errors.append("UNREADABLE")
        except IncompleteBundle as error:
            errors.append(str(error))
    name, description, body = "", "", ""
    if not errors:
        if not any(f["path"] == "SKILL.md" for f in files):
            errors.append("MISSING_SKILL_MD")
        else:
            try:
                name, description, body, errors = frontmatter(markdown.decode("utf-8-sig"))
            except UnicodeError:
                errors.append("ENCODING")
    if name and name != folder.name:
        errors.append("NAME_MISMATCH")
    if category == "backup":
        errors.append("BACKUP")
    health, rules, ratio = score(body)
    return Snapshot(folder, {
        "skill_key": key, "name": label(name or folder.name), "source_alias": alias,
        "scope": "project" if alias.startswith("project-") else "user", "category": category,
        "bundle_sha256": bundle, "skill_md_sha256": next(
            (f["sha256"] for f in files if f["path"] == "SKILL.md"), None),
        "body_sha256": digest(body), "metadata_tokens": tokens(name+" "+description),
        "body_tokens": tokens(body), "health_status": health, "hard_rule_count": rules,
        "scaffolding_ratio": ratio, "file_manifest_json": json.dumps(files),
        "issues_json": json.dumps(errors), "keywords_json": json.dumps(keywords(description)),
        "file_count": len(files), "total_bytes": size,
    }, settings.get(entry_key(str(folder / "SKILL.md"))))
