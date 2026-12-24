"""One-use decisions for external dispatch turns and interactive host commands."""
import json
import threading
import time

from .schemas import ApiError


class DispatchApprovals:
    def __init__(self, lock):
        self.condition = threading.Condition(lock)
        self.pending = {}

    def current(self, tid):
        with self.condition:
            item = self.pending.get(tid)
            return item["summary"] if item and not item.get("decision") else None

    def wake(self):
        with self.condition:
            self.condition.notify_all()

    def wait(self, service, turn, tool, paths, fingerprint, *, overwrite):
        tid, wid = turn["id"], turn["workspaceId"]
        with self.condition:
            event = service.store.append("dispatch_request", {
                "tool": tool, "paths": paths, "fingerprint": fingerprint,
                "risk": "high" if overwrite or tool in ("delete_file", "move_file") else "write",
            }, wid, tid)
            item = {"summary": {"id": event["id"], **event["payload"]}, "workspaceId": wid}
            self.pending[tid] = item
            try:
                while not item.get("decision"):
                    left = service._deadlines[tid] - time.monotonic()
                    if left <= 0 or service._cancelled(turn):
                        raise ApiError("APPROVAL_EXPIRED", "任务已停止。", 409)
                    self.condition.wait(min(left, 1))
                if item["decision"] != "approve":
                    raise ApiError("APPROVAL_REJECTED", "用户已拒绝本次操作。", 403)
            finally:
                del self.pending[tid]

    def decide(self, service, wid, tid, body):
        if (body.keys() != {"approvalId", "decision"}
                or body["decision"] not in ("approve", "reject")):
            raise ApiError("INVALID_DECISION", "审批参数无效。")
        with self.condition:
            request = self.current(tid)
            if (not request or self.pending[tid]["workspaceId"] != wid
                    or request["id"] != body["approvalId"] or service._cancelled(service._active[tid])
                    or time.monotonic() >= service._deadlines[tid]):
                raise ApiError("STALE_APPROVAL", "审批已失效，请刷新任务。", 409)
            service.store.append("dispatch_decision", {**body, "fingerprint": request["fingerprint"]}, wid, tid)
            self.pending[tid]["decision"] = body["decision"]
            self.condition.notify_all()
            return {"decision": body["decision"]}


class CommandApprovals:
    """In-turn approval gate for non-allowlisted host commands (isolated from dispatch lock)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.condition = threading.Condition(self._lock)
        self.pending = {}
        self._session_grants = set()

    def is_session_approved(self, wid, cid, policy_id, argv):
        with self.condition:
            return (wid, cid, policy_id, tuple(argv)) in self._session_grants

    def current(self, tid):
        with self.condition:
            item = self.pending.get(tid)
            return item["summary"] if item and not item.get("decision") else None

    def wake(self):
        with self.condition:
            self.condition.notify_all()

    def wait(self, service, turn, call_id, argv, *, cwd_label, risk, reason, fingerprint, policy_id):
        tid, wid, cid = turn["id"], turn["workspaceId"], turn["parentId"]
        command_preview = " ".join(argv)
        summary = f"本机执行：{command_preview}"[:260]
        detail = (
            f"工作区：{cwd_label}\n"
            f"命令参数：{json.dumps(list(argv), ensure_ascii=False)}\n"
            f"审批原因：{reason}\n"
            f"摘要：{fingerprint[:16]}"
        )
        with self.condition:
            event = service.store.append("command_approval_request", {
                "callId": call_id,
                "tool": "run_command",
                "kind": "command",
                "argv": list(argv),
                "cwd": cwd_label,
                "risk": risk,
                "reason": reason,
                "fingerprint": fingerprint,
                "summary": summary,
                "detail": detail,
            }, wid, tid)
            approval_id = event["id"]
            item = {
                "summary": {"id": approval_id, **event["payload"]},
                "workspaceId": wid,
                "conversationId": cid,
                "policyId": policy_id,
                "argv": tuple(argv),
                "fingerprint": fingerprint,
            }
            self.pending[tid] = item
            try:
                while not item.get("decision"):
                    deadline = service._deadlines.get(tid, 0)
                    left = deadline - time.monotonic()
                    if left <= 0 or service._cancelled(turn):
                        service.store.append("command_approval_decision", {
                            "approvalId": approval_id,
                            "decision": "expired",
                            "status": "expired",
                            "scope": "once",
                            "fingerprint": fingerprint,
                        }, wid, tid)
                        raise ApiError("APPROVAL_EXPIRED", "本机命令审批已超时或任务已取消。", 409)
                    self.condition.wait(min(left, 0.5))
                if item["decision"] != "approve":
                    raise ApiError("COMMAND_APPROVAL_REJECTED", "用户拒绝执行该本机命令。", 403)
                return {"approvalId": approval_id, "scope": item.get("scope", "once")}
            finally:
                if self.pending.get(tid) is item:
                    del self.pending[tid]

    def decide(self, service, wid, tid, body):
        if (type(body) is not dict
                or not {"approvalId", "decision"} <= body.keys() <= {"approvalId", "decision", "scope"}
                or body["decision"] not in ("approve", "reject")):
            raise ApiError("INVALID_DECISION", "命令审批参数无效。")
        scope = body.get("scope", "once")
        if scope not in ("once", "session"):
            raise ApiError("INVALID_DECISION", "审批范围仅支持 once 或 session。")
        with self.condition:
            item = self.pending.get(tid)
            turn = service._active.get(tid)
            if (not item or item.get("decision") or item["workspaceId"] != wid
                    or item["summary"]["id"] != body["approvalId"]
                    or turn is None or service._cancelled(turn)
                    or time.monotonic() >= service._deadlines.get(tid, 0)):
                raise ApiError("STALE_APPROVAL", "命令审批已失效或任务已结束。", 409)
            status = "approved" if body["decision"] == "approve" else "denied"
            service.store.append("command_approval_decision", {
                "approvalId": body["approvalId"],
                "decision": body["decision"],
                "status": status,
                "scope": scope,
                "fingerprint": item["fingerprint"],
            }, wid, tid)
            if body["decision"] == "approve" and scope == "session":
                self._session_grants.add((wid, item["conversationId"], item["policyId"], item["argv"]))
            item["decision"] = body["decision"]
            item["scope"] = scope
            self.condition.notify_all()
            return {"approvalId": body["approvalId"], "decision": body["decision"], "status": status, "scope": scope}
