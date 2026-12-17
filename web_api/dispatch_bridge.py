"""A capability for external work only. Never serialize raw turns, events or profiles."""
from datetime import datetime, timezone
import hmac
import os
from pathlib import Path
import re
import secrets
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .dispatch_protocol import DISCOVERY, SUBMIT, TASK, discovery_bytes, validate
from .schemas import ApiError, no_redirected_parents, public_text


def _clean(service, value, limit=1200):
    if not value:
        return ""
    try:
        service.runtime.providers.check_text(value)
    except ApiError:
        return "[redacted]"
    value = re.sub(r"(?i)(?:[a-z]:[\\/]|\\\\|/(?:home|Users|root)/)\S+|"
                   r"""\b(?:token|secret|password|api[_ -]?key|authorization)["']?\s*[:=]\s*(?:bearer\s+)?\S+|"""
                   r"\b(?:gh[pousr]_|github_pat_|xox[baprs]-|AKIA)[\w-]{6,}", "[redacted]", value)
    return public_text(value, limit)


def _progress(service, row, *, facts=None, result=False):
    tid = row["id"]
    info = row["payload"].get("dispatch", {})
    pending = service.approvals.current(tid)
    if facts is None:
        terminal = service.store.records("terminal", parent_id=tid, limit=1)
        last = terminal[0]["payload"] if terminal else {}
    else:
        last = facts.get("terminal", {})
    state = last.get("status")
    if state:
        pending = None
    status = {"UNKNOWN":"HALTED_UNKNOWN", "BLOCKED":"FAILED", "LIMIT_REACHED":"FAILED"}.get(state, state)
    if not status:
        status = "AWAITING_APPROVAL" if pending else "RUNNING"
    if result and not state:
        raise ApiError("TASK_NOT_FINISHED", "任务尚未结束。", 409)
    values = {"taskId":tid, "workspaceId":row["workspaceId"], "conversationId":row["parentId"],
              "status":status, "origin":info.get("origin", "workbench"),
              "clientLabel":_clean(service, info.get("clientLabel"), 40) or None, "createdAt":row["createdAt"],
              "requiresApproval":bool(pending), "approval":None}
    if pending:
        values["approval"] = pending if facts is not None else {
            "tool":pending["tool"], "risk":pending["risk"],
            "paths":[_clean(service, p, 512) for p in pending["paths"]]}
    if facts is not None:
        values["title"] = info.get("title") or row["payload"]["prompt"][:80]
        values["receipt"] = {"code":last.get("code")}
        artifacts = facts["artifacts"]
    else:
        recent = service.store.records(parent_id=tid, limit=1)
        values["phase"] = ("human_review" if pending else
                           "terminal" if state else recent[0]["kind"] if recent else "queued")
        if not result:
            return values
        artifacts = service.store.records("artifact", parent_id=tid)
        receipts = service.store.records("tool_result", parent_id=tid)
        values["receipt"] = {"code":last.get("code"), "basis":last.get("completionBasis"),
                             "calls":len(receipts), "successful":sum(
                                 r["payload"]["status"] == "SUCCESS" for r in receipts)}
    values["summary"] = _clean(service, last.get("answer"))
    values["artifacts"] = [{"path":_clean(service, a["payload"]["path"], 512),
                            "sizeBytes":a["payload"]["sizeBytes"], "sha256":a["payload"]["sha256"]}
                           for a in artifacts]
    return values


def companion_tasks(service, wid):
    """Lightweight first-party projection. Do not load material bytes on every poll."""
    workspace = service.workspaces.get(wid)
    if workspace.get("internalEvaluation"):
        raise ApiError("WORKSPACE_UNAVAILABLE", "工作区不可用。", 404)
    rows = service.store.records("turn", workspace_id=wid, limit=24)
    # A single indexed read for this page, including the terminal and its artifacts.
    page = {row["id"]:{"artifacts":[]} for row in rows}
    if page:
        placeholders = ",".join("?" for _ in page)
        with service.store.connect() as db:
            for raw in db.execute(f"""SELECT * FROM agent_records WHERE kind IN ('terminal','artifact')
                    AND workspace_id=? AND parent_id IN ({placeholders}) ORDER BY seq""", (wid, *page)):
                event = service.store._decode(raw)
                facts = page[event["parentId"]]
                if event["kind"] == "terminal":
                    facts["terminal"] = event["payload"]
                else:
                    facts["artifacts"].append(event)
    sources = workspace["sources"]
    return {"sources":[{"name":s["name"],"kind":s["kind"]} for s in sources if s["enabled"]],
            "tasks":[_progress(service, row, facts=page[row['id']]) for row in reversed(rows)
                     if not row["payload"].get("evaluation") and not row["payload"].get("sideChat")]}


class DispatchBridge:
    def __init__(self, directory, origin, service, reviewer):
        if not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", origin):
            raise ValueError("Loopback required")
        self.path = Path(directory) / DISCOVERY
        no_redirected_parents(self.path)
        if any((parent / ".git").exists() for parent in self.path.absolute().parents):
            raise ValueError("Choose a desktop state directory outside version control")
        self.service = service
        self._reviewer = reviewer
        self._token = secrets.token_hex(32)
        self._record = discovery_bytes({"version":1, "origin":origin, "pid":os.getpid(),
                                        "startedAt":datetime.now(timezone.utc).isoformat(), "token":self._token})
        temp = NamedTemporaryFile(dir=directory, delete=False)
        try:
            with temp:
                temp.write(self._record)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name, self.path)
        finally:
            Path(temp.name).unlink(missing_ok=True)

    def close(self):
        self._token = self._reviewer = None
        try:
            if self.path.read_bytes() == self._record:
                self.path.unlink()
        except FileNotFoundError:
            pass

    def authenticate(self, peer, headers):
        values = headers.get_all("Authorization", [])
        if (not self._token or peer != "127.0.0.1" or "Origin" in headers or "Cookie" in headers
                or len(values) != 1 or not values[0].isascii()
                or not hmac.compare_digest(values[0], "Bearer " + self._token)):
            raise ApiError("DISPATCH_UNAUTHORIZED", "派单认证失败。", 401)

    def require_reviewer(self, headers):
        proof = headers.get_all("X-Axis-Reviewer", [])
        if (not self._reviewer or "Authorization" in headers or len(proof) != 1
                or not proof[0].isascii() or not hmac.compare_digest(proof[0], self._reviewer)):
            raise ApiError("SIDEBAR_REQUIRED", "请在桌面侧边栏中确认。", 403)

    def _workspaces(self):
        return {w["id"]:w for w in self.service.workspaces.list() if w.get("shareWithProvider") is True}

    def _submit(self, body):
        try:
            validate(SUBMIT, ("workspaceId","prompt"), body)
        except ValueError:
            raise ApiError("INVALID_DISPATCH", "派单参数无效。") from None
        wid = body["workspaceId"]
        if wid not in self._workspaces():
            raise ApiError("WORKSPACE_NOT_GRANTED", "工作区未授权。", 403)
        providers = self.service.runtime.providers
        for key in ("title", "clientLabel"):
            if key in body:
                providers.check_text(body[key])
        active = providers.list()["activeProfileId"]
        if not active:
            raise ApiError("PROFILE_REQUIRED", "请先在工作台选择模型。", 409)
        profile = providers.get(active)
        info = {"origin":"external_dispatch", "clientLabel":body.get("clientLabel","MCP")}
        if "title" in body:
            info["title"] = body["title"]
        turn = self.service.submit({"workspaceId":wid, "requestId":uuid4().hex, "prompt":body["prompt"],
            "profileId":active, "profileRevision":profile["revision"]}, dispatch=info)
        return {"taskId":turn["id"], "conversationId":turn["parentId"], "workspaceId":wid, "status":"RUNNING"}

    def route(self, method, path, body):
        if method == "GET" and path == "/api/dispatch/workspaces":
            return {"workspaces":[{"id":w["id"], "name":_clean(self.service, w["name"], 80),
                    "authority":w["policy"]["writeMode"], "revisionProfileBound":w["revisionProfileBound"],
                    "evolutionMode":w["policy"]["evolutionMode"]} for w in self._workspaces().values()]}
        if method == "POST" and path == "/api/dispatch/tasks":
            return self._submit(body)
        match = re.fullmatch(rf"/api/dispatch/tasks/({TASK})(/result|/cancel)?", path)
        if not match or (method, match[2]) not in (("GET",None),("GET","/result"),("POST","/cancel")):
            raise ApiError("ROUTE_NOT_FOUND", "没有该派单操作。", 404)
        tid, action = match.groups()
        row = self.service.store.get(tid, "turn")
        if (row["payload"].get("dispatch", {}).get("origin") != "external_dispatch"
                or row["workspaceId"] not in self._workspaces()):
            raise ApiError("DISPATCH_NOT_FOUND", "委派任务不存在。", 404)
        if action == "/cancel":
            if body != {}:
                raise ApiError("INVALID_DISPATCH", "取消不接受其他参数。")
            self.service.cancel(tid, {})
        return _progress(self.service, row, result=action == "/result")
