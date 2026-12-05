"""Stage manual POS entries and their approval requests in one local transaction."""
import json
import re
from datetime import datetime
from uuid import UUID, uuid5

from .outbox import enqueue, pack, timestamp, utc_now

REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,63}\Z")
KINDS = {"payment": "pos.order_paid", "refund": "pos.refund_issued", "return": "pos.return_recorded"}


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def stage(outbox, actor, grant, check, details, *, current_check_request=None, reviewed=None):
    kind = KINDS.get(details.get("kind"))
    order = details.get("order")
    refund = details.get("refund")
    amount = details.get("amount_minor")
    reason = details.get("reason")
    attach = details.get("include_member", False)
    if (not kind or not isinstance(order, str) or not REFERENCE.fullmatch(order)
            or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500 or type(attach) is not bool):
        raise ValueError("請核對小票編號和原因。")
    requested_check = details.get("member_request_id")
    if attach:
        try:
            requested_check = str(UUID(str(requested_check)))
        except ValueError:
            raise ValueError("請重新確認這個分頁顯示的會員。") from None
    elif requested_check is not None:
        raise ValueError("請重新選擇會員連結。")
    payload = {"pos_order_no": order}
    reference = order
    if kind == "pos.return_recorded":
        reference = details.get("return_no")
        quantity = details.get("quantity")
        if (not isinstance(reference, str) or not REFERENCE.fullmatch(reference)
                or type(quantity) is not int or not 1 <= quantity <= 100_000 or attach):
            raise ValueError("請核對退貨單號和退貨件數。")
        payload.update(pos_return_no=reference, quantity=quantity)
    else:
        if type(amount) is not int or not 1 <= amount <= 1_000_000_000:
            raise ValueError("請核對付款或退款金額。")
        payload.update(amount_minor=amount, currency=outbox.settings.currency)
    if kind == "pos.refund_issued":
        if not isinstance(refund, str) or not REFERENCE.fullmatch(refund) or attach:
            raise ValueError("請填寫有效的退款小票號。")
        payload["pos_refund_no"] = refund
        reference = refund
    event = uuid5(outbox.settings.id, f"manual-pos:{kind}:{reference}")
    at = utc_now()
    effective_at = timestamp(at)
    comparison = {"payload": payload, "member_requested": attach, "reason": reason.strip()}
    if attach:
        comparison["member_request_id"] = requested_check
    comparable = pack(comparison)
    with outbox.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("""SELECT submitted_by, content, event_id FROM pos_drafts WHERE kind = ? AND reference = ?""",
                           (kind, reference)).fetchone()
        replaces = details.get("replaces")
        if prior:
            if prior["submitted_by"] != actor:
                raise ValueError("這個小票編號已有本機申請。")
            previous = prior["event_id"]
            status = reviewed.get("status") if reviewed and reviewed["id"] == previous else None
            if replaces and previous != replaces:
                replay = uuid5(outbox.settings.id, "correct-pos:" + replaces)
                if str(replay) == previous and prior["content"] == comparable:
                    return {"request_id": previous, "status": status or "already_queued"}
                raise ValueError("這次更正已有其他版本，請重新載入。")
            if not replaces and prior["content"] == comparable:
                return {"request_id": previous, "status": status or "already_queued"}
            if status != "rejected":
                raise ValueError("這個小票編號已有申請；中央確認駁回後才可更正。")
            if attach:
                raise ValueError("更正沿用原單的會員連結，請取消勾選新會員。")
            stored = db.execute("SELECT payload_json FROM outbox_events WHERE event_id=?", (previous,)).fetchone()
            original = json.loads(stored["payload_json"])["change"]
            effective_at = original["effective_at"]
            member_check = original["payload"].get("member_check_id")
            if member_check:
                payload["member_check_id"] = member_check
            event = uuid5(outbox.settings.id, "correct-pos:" + previous)
        elif replaces:
            raise ValueError("請沿用本機被駁回單據的原票號。")
        if not grant or not parse_time(grant["issued_at"]) <= at <= parse_time(grant["expires_at"]):
            raise ValueError("離線送審時限已過，請重新連線。")
        if attach:
            if requested_check != current_check_request:
                raise ValueError("會員確認已變更。請在結帳的分頁重新核對。")
            if not check or not parse_time(check["verified_at"]) <= at <= parse_time(check["expires_at"]):
                raise ValueError("會員確認已過期，請重新核對。")
            payload["member_check_id"] = check["member_check_id"]
        change = {"request_id": str(event), "kind": kind, "effective_at": effective_at,
                  "payload": payload, "reason": reason.strip()}
        enqueue(db, event, "ops.change_requested", at, {"grant_id": grant["grant_id"], "change": change})
        db.execute("""INSERT INTO pos_drafts (kind, reference, submitted_by, event_id, content)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT(kind, reference) DO UPDATE SET
            event_id=excluded.event_id, content=excluded.content""", (kind, reference, actor, str(event), comparable))
    return {"request_id": str(event), "status": "queued"}
