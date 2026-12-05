"""Exercise both demo stores over HTTP using synthetic members and receipts."""
import argparse
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .local_http import client


def verify(root, port):
    data = json.loads((root / "accounts.json").read_text(encoding="utf-8"))
    devices = {code: json.loads((root / f"{code}-01.json").read_text(encoding="utf-8")) for code in ("mk", "st")}

    def login(name):
        profile = client(port, "/auth/login", {"username": name, "password": data["staff"][name]})
        return {"Authorization": "Bearer " + profile["access_token"]}

    def session(code):
        device = code + "-01"
        return {**login(code + "-employee"), "X-Device-ID": devices[code]["device_id"],
                "X-Device-Key": data["devices"][device]}

    mk, st = session("mk"), session("st")
    marker = uuid4().hex[:12]
    member = client(port, "/members", {"display_name": "合成會員", "member_no": "DEMO-" + marker,
                    "phone_last4": "0123"}, mk)
    rng = secrets.SystemRandom()
    sample = {"model_version": "dlib-128-v1", "embedding": [rng.uniform(-0.3, 0.3) for _ in range(128)]}
    path = f"/members/{member['member_id']}/face-template"
    enroll = {**sample, "member_code": member["member_code"], "consent_version": "1", "consent_given": True}
    assert client(port, path, enroll, mk, method="PUT")["consent_revision"] == 1
    match = client(port, "/member-recognition/matches", sample, st)
    assert match["status"] == "candidate"
    checks = []
    for code, headers, amount in (("mk", mk, 12_000), ("st", st, 8_000)):
        data_check = {"check_request_id": str(uuid4()), "member_code": member["member_code"]}
        if code == "st":
            data_check["candidate_token"] = match["candidate_token"]
        check = client(port, "/member-checks", data_check, headers)
        assert check["member_id"] == member["member_id"]
        checks.append((headers, check["member_check_id"]))
        grant = client(port, "/devices/work-grant", {}, headers)
        request_id, event_id = str(uuid4()), str(uuid4())
        when = datetime.now(timezone.utc).isoformat()
        proposal = {"event_id": event_id, "type": "ops.change_requested", "occurred_at": when,
                    "payload": {"grant_id": grant["grant_id"], "change": {"request_id": request_id,
                                "kind": "pos.order_paid", "effective_at": when, "reason": "兩店示範",
                                "payload": {"pos_order_no": code.upper() + "-" + marker, "amount_minor": amount,
                                            "currency": "HKD", "member_check_id": check["member_check_id"]}}}}
        batch = {"schema_version": 1, "events": [proposal]}
        assert client(port, "/events/batch", batch, headers)["results"][0]["status"] == "accepted"
        assert client(port, "/events/batch", batch, headers)["results"][0]["status"] == "duplicate"
        store = devices[code]["store_id"]
        result = client(port, f"/stores/{store}/changes/{request_id}/decision", {"decision": "approve"},
                        login(code + "-manager"))
        assert result["status"] == "approved"
    for headers, check_id in checks:
        data_summary = client(port, f"/member-checks/{check_id}/summary", headers=headers)
        assert data_summary["purchase_count"] == 2
        assert data_summary["net_spend"] == [{"currency": "HKD", "amount_minor": 20000}]
    print("Two-store demo passed: both stores show 2 purchases and HKD 200 after approval.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, default=Path(".local/demo"))
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    verify(args.config_dir, args.port)


if __name__ == "__main__":
    main()
