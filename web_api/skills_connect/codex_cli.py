"""One stateless Codex exec process per prompt. No transcript or path crosses this boundary."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .managed import require
from .paths import checked

LIMIT = 4 << 20


def _local(path):
    # Reject network and device prefixes before stat or glob. Do not resolve
    # symlinks first: checked() must see every component of the original path.
    require(not os.fspath(path).replace("\\", "/").startswith("//"))
    path = Path(path)
    require(".." not in path.parts)
    if os.name == "nt":
        from ctypes import windll
        require(not path.drive or path.is_absolute())
        path = path.absolute()
        require(len(path.drive) == 2 and ":" not in str(path)[2:]
                and windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6))
    return checked(path)


def _executable(path):
    path = _local(path)
    require(path.is_file() and os.access(path, os.X_OK))
    # CreateProcess can run batch scripts through a shell even with shell=False.
    require(os.name != "nt" or path.suffix.lower() == ".exe")
    return path


def discover(explicit=None):
    if explicit is not None:
        return _executable(explicit)
    found = shutil.which("codex")
    if found:
        try:
            return _executable(found)
        except (ValueError, OSError):
            pass  # An unusable PATH shim does not mask the desktop installation.
    local = os.environ.get("LOCALAPPDATA")
    require(local and os.path.isabs(local))
    folder = _local(os.path.join(local, "OpenAI", "Codex", "bin"))
    valid = []
    for version in folder.iterdir():
        try:
            binary = _executable(version / "codex.exe")
            valid.append((binary.stat().st_mtime_ns, binary))
        except (ValueError, OSError):
            continue
    require(valid)
    return max(valid)[1]


def _environment(proxy):
    # Let Codex locate its own login. Never read or clone the login store.
    names = ("CODEX_HOME", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PATH",
             "SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "XDG_CONFIG_HOME")
    env = {key: os.environ[key] for key in names if key in os.environ}
    if proxy:
        env.update(HTTPS_PROXY="http://" + proxy, HTTP_PROXY="http://" + proxy)
    return env


def _unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


def _events(stream):
    require(stream.seek(0, os.SEEK_END) <= LIMIT)
    stream.seek(0)
    usage = None
    for line in stream:
        if not line.strip():
            continue
        event = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
        require(type(event) is dict and type(event.get("type")) is str)
        require(event["type"] not in ("error", "turn.failed"))
        if event["type"] == "turn.completed":
            require(usage is None and type(event.get("usage")) is dict)
            usage = event["usage"]
    require(usage is not None)
    return usage


def execute(binary, prompt, *, model, proxy, timeout):
    with tempfile.TemporaryDirectory(prefix="axis-turn-") as folder:
        work = Path(folder).absolute() / "empty"
        work.mkdir()
        output = work.parent / "last-message"
        args = [str(binary), "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
                "--no-subagents", "-s", "read-only", "-C", str(work), "--skip-git-repo-check",
                "--color", "never", "--json", "-o", str(output)]
        if model:
            args.extend(["-m", model])
        # Spool stdout outside the empty cwd instead of buffering arbitrary
        # subprocess output in RAM. stderr may contain private diagnostics.
        with tempfile.TemporaryFile(dir=folder) as events:
            result = subprocess.run([*args, "-"], shell=False, cwd=work, env=_environment(proxy),
                                    input=prompt.encode("utf-8"), stdout=events,
                                    stderr=subprocess.DEVNULL, timeout=timeout)
            require(result.returncode == 0)
            counts = _events(events)
        require(checked(output).is_file())
        with output.open("rb") as message:
            raw = message.read(LIMIT + 1)
        require(len(raw) <= LIMIT)
        text = raw.decode("utf-8")
        require(text.strip())
        return text, counts
