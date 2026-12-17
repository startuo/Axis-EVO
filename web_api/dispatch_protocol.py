"""Shared wire limits and per-user discovery. No runtime or provider imports."""
import base64
import ctypes
import json
import os
from pathlib import Path
import re
import stat

from .schemas import no_redirected_parents, strict_json

FRAME = 65536
DISCOVERY = "dispatch-bridge.json"
WORKSPACE = r"workspace_[0-9a-f]{32}"
TASK = r"turn_[0-9a-f]{32}"
LABEL = r"[\w .+/-]{1,40}"
SUBMIT = {
    "workspaceId": (42, WORKSPACE),
    "prompt": (12000, None),
    "title": (80, None),
    "clientLabel": (40, LABEL),
}


def validate(fields, required, params):
    if type(params) is not dict or not set(required) <= params.keys() <= fields.keys():
        raise ValueError
    for key, value in params.items():
        limit, pattern = fields[key]
        if (type(value) is not str or not value.strip() or len(value) > limit
                or (pattern and not re.fullmatch(pattern, value))
                or any(ord(c) < 32 and not (key == "prompt" and c in "\r\n\t") for c in value)):
            raise ValueError
        value.encode("utf8")


def dpapi(data, encrypt):
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    buf = ctypes.create_string_buffer(data)
    src, out = Blob(len(data), ctypes.addressof(buf)), Blob()
    api = ctypes.windll.crypt32
    call = api.CryptProtectData if encrypt else api.CryptUnprotectData
    if not call(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError("DPAPI unavailable")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(out.data))


def discovery_bytes(record):
    if os.name == "nt":
        # Bind address and pid as well, so editing plaintext cannot redirect the bearer.
        blob = dpapi(json.dumps(record).encode(), True)
        record = {**record, "token": "dpapi:" + base64.b64encode(blob).decode()}
    return json.dumps(record, separators=(",", ":")).encode()


def alive(pid):
    if os.name == "nt":
        # os.kill(pid, 0) on Windows can terminate the target.
        api = ctypes.WinDLL("kernel32")
        api.OpenProcess.restype = ctypes.c_void_p
        handle = api.OpenProcess(0x100000, False, pid)
        if not handle:
            return False
        try:
            return api.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 258
        finally:
            api.CloseHandle(ctypes.c_void_p(handle))
    os.kill(pid, 0)
    return True


def discover(directory: Path):
    path = directory / DISCOVERY
    no_redirected_parents(path)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size > 8192
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
        raise ValueError
    record = strict_json(path.read_bytes(), 8192)
    if (type(record) is not dict or record.keys() != {"version","origin","pid","startedAt","token"}
            or type(record["token"]) is not str or type(record["version"]) is not int or record["version"] != 1):
        raise ValueError
    if os.name == "nt":
        if not record["token"].startswith("dpapi:"):
            raise ValueError
        plain = strict_json(dpapi(base64.b64decode(record["token"][6:], validate=True), False))
        if type(plain) is not dict or {**plain, "token":record["token"]} != record:
            raise ValueError
        record = plain
    pid = record["pid"]
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9]\d{0,4})", record["origin"], re.ASCII)
    if (not match or int(match[1]) > 65535 or type(pid) is not int or not 0 < pid < 2**31
            or not re.fullmatch("[0-9a-f]{64}", record["token"]) or not alive(pid)):
        raise ValueError
    return int(match[1]), record["token"]
