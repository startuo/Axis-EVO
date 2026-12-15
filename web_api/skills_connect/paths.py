"""Root capabilities are established by the launcher, never by RPC arguments."""
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
import stat


def digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def unsafe(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return (stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 1024)
            or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1))


def checked(path):
    path = Path(os.path.abspath(path))
    if any(unsafe(part) for part in [*reversed(path.parents), path]):
        raise ValueError("unsafe path")
    return path


def identifier(value):
    return (re.fullmatch(r"[\w.][\w.-]{0,79}", value) and value not in (".", "..")
            and value.casefold() != Path.home().name.casefold()
            and not re.search(r"(?i)(?:sk-|gh[pousr]_|github_pat_|AKIA|xox[baprs]-)[\w-]{8,}|[a-z0-9]{32}", value))


def label(value):
    return value if identifier(value) else "masked-" + digest(value)[:16]


@dataclass(frozen=True)
class Roots:
    codex: Path
    agents: Path
    project: Path | None = None
    archived: bool = False

    @classmethod
    def local(cls, codex=None, agents=None, project=None, archived=False):
        return cls(checked(codex or Path.home()/".codex"), checked(agents or Path.home()/".agents"),
                   checked(project) if project else None, archived)

    def sources(self):
        items = {"codex": self.codex / "skills", "agents": self.agents / "skills"}
        if self.project:
            items.update({"project-agents": self.project/".agents/skills",
                          "project-codex": self.project/".codex/skills"})
        return items

    @property
    def scope_id(self):
        return digest("\0".join([*(os.path.normcase(p) for p in self.sources().values()), str(self.archived)]))

    def database(self, path=None):
        local = Path(os.getenv("LOCALAPPDATA") or Path.home()/".local/share")
        db = checked(path or local/"Axis-Evo/SkillsConnect/ledger.sqlite3")
        resolved = db.resolve()
        protected = (self.codex, self.agents, Path.home()/".codex", Path.home()/".agents")
        if (any(p.rstrip(" .").lower() in (".agents", ".codex") for p in (*db.parts, *resolved.parts))
                or any(resolved.is_relative_to(p.resolve()) for p in protected)
                or ":" in db.name or db.name.endswith((" ", "."))):
            raise ValueError("protected path")
        for suffix in ("-wal", "-shm", "-journal"):
            checked(str(db) + suffix)
        return db
