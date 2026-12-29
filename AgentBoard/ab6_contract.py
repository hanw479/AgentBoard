"""AB6-R1 local workspace contract. No database, service or feature imports."""
import re


READS = frozenset({
    "pledges.options", "pledges.list", "pledges.prefill",
    "campaign_album.candidates", "campaign_album.preview", "campaign_album.list",
    "relationship_story.pair", "relationship_story.timeline",
    "member_home.directory", "member_home.get", "chemistry.catalog", "chemistry.poll",
})
CREATES = frozenset({"pledges.create", "chemistry.start"})
CHANGES = frozenset({
    "pledges.cancel", "campaign_album.confirm", "campaign_album.forget",
    "chemistry.lock", "chemistry.retry", "chemistry.cancel", "chemistry.next",
})
WRITES = CREATES | CHANGES
MESSAGES = {
    "invalid": "请求内容无效，请核对后再试。",
    "forbidden": "当前视角无权执行此操作。",
    "stale": "来源已失效，请刷新后重试。",
    "conflict": "版本或请求内容已变化，请重新核对。",
    "duplicate": "这项操作已完成。",
    "busy": "正在处理中，请稍后再试。",
    "limit": "已达到本次操作的限制。",
    "unavailable": "此功能暂时不可用，请稍后重试。",
    "cancelled": "操作已取消。",
    "timeout": "请求超时，请稍后重试。",
    "storage": "未能保存，请核对后重试。",
    "selection_changed": "阵容已变化，请另开普通局。",
    "not_ready": "尚未满足操作条件。",
}


class Fault(ValueError):
    """A safe error code. Never use an adapter's exception text as the message."""

    def __init__(self, code="invalid"):
        self.code = code if isinstance(code, str) and code in MESSAGES else "unavailable"
        super().__init__(MESSAGES[self.code])


def ok(data):
    return {"ok": True, "data": data}


def fail(code):
    reason = Fault(code)
    return {"ok": False, "error": {"code": reason.code, "message": str(reason)}}


def positive(n):
    return type(n) is int and 1 <= n <= 2**53 - 1


def reference(value):
    return (isinstance(value, dict) and value.keys() == {"memory_id", "rev"}
            and all(positive(n) for n in value.values()))


def validated(request):
    """Validate only the envelope. The five domains validate their own payloads."""
    if not isinstance(request, dict) or not isinstance(request.get("action"), str):
        raise Fault()
    action = request["action"]
    fields = {"action", "payload"}
    if action in WRITES:
        key = request.get("request_id")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._-]{8,96}", key):
            raise Fault()
        fields.add("request_id")
        if action in CHANGES:
            if not positive(request.get("expected_rev")):
                raise Fault()
            fields.add("expected_rev")
    elif action not in READS:
        raise Fault()
    payload = request.get("payload", {})
    if not isinstance(payload, dict) or not request.keys() <= fields:
        raise Fault()
    return dict(request, payload=payload.copy())
