"""axis-dispatch: five fixed operations over a loopback-only desktop capability."""
import argparse
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import sys

from .dispatch_protocol import FRAME, SUBMIT, TASK, discover, validate
from .schemas import strict_json

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
BY_ID = {"taskId": (37, TASK)}
TOOLS = {
    "axis_workspaces_list": ("GET", "workspaces", {}, (), "List authorized Axis workspaces and authority."),
    "axis_task_submit": ("POST", "tasks", SUBMIT, ("workspaceId","prompt"),
                         "Delegate one office task. Only a human in Axis can approve changes."),
    "axis_task_status": ("GET", "tasks/{taskId}", BY_ID, ("taskId",), "Poll status and pending human review."),
    "axis_task_result": ("GET", "tasks/{taskId}/result", BY_ID, ("taskId",), "Get final summary and receipts."),
    "axis_task_cancel": ("POST", "tasks/{taskId}/cancel", BY_ID, ("taskId",), "Request cooperative cancellation."),
}


def catalog():
    for name, (method, _, fields, required, description) in TOOLS.items():
        properties = {k:{"type":"string", "minLength":1, "maxLength":n,
                         **({"pattern":"^"+p+"$"} if p else {})} for k,(n,p) in fields.items()}
        yield {"name":name, "description":description, "inputSchema":{"type":"object",
               "properties":properties, "required":list(required), "additionalProperties":False},
               "annotations":{"readOnlyHint":method == "GET"}}


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",",":"), allow_nan=False)


def call(directory, name, args):
    method, route, fields, required, _ = TOOLS[name]
    validate(fields, required, args)
    body = (encode(args if fields is SUBMIT else {}).encode() if method == "POST" else None)
    if body and len(body) > FRAME:
        raise ValueError
    try:
        port, token = discover(directory)
        # Numeric host, no redirects, no environment proxies, no cookie jar.
        client = HTTPConnection("127.0.0.1", port, timeout=12)
        try:
            client.request(method, "/api/dispatch/" + route.format(**args), body,
                           {"Authorization":"Bearer "+token, "Content-Type":"application/json"})
            response = client.getresponse()
            data = strict_json(response.read(1048577), 1048576)
            if response.status == 401:
                raise ValueError
            if response.status >= 400:
                code = data["error"]["code"]
                return {"code":code if re.fullmatch("[A-Z_0-9]{1,80}",code) else "DISPATCH_FAILED"}, True
            return data, False
        finally:
            client.close()
    except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError):
        return {"code":"AXIS_DESKTOP_OFFLINE", "message":"请启动 Axis-Evo 桌面端并核对连接。"}, True


def error(code, message, identity=None):
    return {"jsonrpc":"2.0", "id":identity, "error":{"code":code, "message":message}}


def dispatch(directory, req, ready):
    if (type(req) is not dict or req.get("jsonrpc") != "2.0" or type(req.get("method")) is not str
            or "id" in req and (type(req["id"]) not in (str, int) or len(str(req["id"])) > 128)):
        return error(-32600, "Invalid request")
    if "id" not in req:
        return None
    identity, method, params = req["id"], req["method"], req.get("params", {})
    if (type(params) is not dict or req.keys() - {"jsonrpc","method","params","id"}
            or "_meta" in params and type(params["_meta"]) is not dict):
        return error(-32602, "Invalid params", identity)
    if method == "initialize" and not ready:
        version = params.get("protocolVersion")
        result = {"protocolVersion":version if version in VERSIONS else VERSIONS[0],
                  "serverInfo":{"name":"axis-dispatch","version":"1.0.0"},
                  "capabilities":{"tools":{"listChanged":False}}}
    elif method == "ping":
        result = {}
    elif not ready:
        return error(-32002, "Initialize first", identity)
    elif method == "tools/list" and not params.keys()-{"_meta"}:
        result = {"tools":list(catalog())}
    elif method == "tools/call" and not params.keys()-{"name","arguments","_meta"}:
        try:
            data, failed = call(directory, params.get("name"), params.get("arguments", {}))
        except (KeyError, TypeError, ValueError):
            return error(-32602, "Invalid tool or arguments", identity)
        result = {"content":[{"type":"text","text":encode(data)}], "structuredContent":data, "isError":failed}
    else:
        return error(-32601, "Unsupported method or parameters", identity)
    return {"jsonrpc":"2.0", "id":identity, "result":result}


def serve(directory, source, output):
    ready = False
    while raw := source.readline(FRAME+1):
        if len(raw) > FRAME:
            while raw and not raw.endswith(b"\n"):
                raw = source.readline(FRAME+1)
            reply = error(-32700, "Frame exceeds 64 KiB")
        else:
            try:
                req = strict_json(raw)
                reply = dispatch(directory, req, ready)
                if reply is None:
                    continue
                if "result" in reply and req["method"] == "initialize":
                    ready = True
            except (ValueError, RecursionError):
                reply = error(-32700, "Invalid JSON")
        payload = (encode(reply)+"\n").encode("utf8","backslashreplace")
        if len(payload) > FRAME:
            payload = (encode(error(-32001,"Result exceeds frame limit",reply["id"]))+"\n").encode("utf8","backslashreplace")
        output.write(payload)
        output.flush()


def config(directory):
    command = sys.executable
    args = ["-B","-P","-m","web_api.dispatch_mcp","--state-dir",str(directory),"mcp"]
    env = {"PYTHONPATH":str(Path(__file__).resolve().parents[1])}
    print("[mcp_servers.axis_dispatch]")
    print("command =", encode(command))
    print("args =", encode(args))
    print("env = { PYTHONPATH = " + encode(env["PYTHONPATH"]) + " }")
    print("\n" + json.dumps({"mcpServers":{"axis-dispatch":{"command":command,"args":args,"env":env}}},
                            ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(prog="axis-dispatch")
    parser.add_argument("--state-dir", type=Path, default=os.getenv("AXIS_STATE_DIR")
                        or Path(os.getenv("LOCALAPPDATA", Path.home()))/"Axis-Evo"/"Preview")
    parser.add_argument("command", choices=("mcp","config"))
    args = parser.parse_args()
    if args.command == "config":
        sys.stdout.reconfigure(encoding="utf8")
        config(args.state_dir.absolute())
    else:
        serve(args.state_dir, sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    main()
