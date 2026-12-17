"""One-use decisions for external turns. No transport, filesystem writes or replay."""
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
