"""Compare two restored PostgreSQL snapshots without changing the databases."""
import argparse
from collections import Counter
from hmac import compare_digest
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from sqlalchemy import create_engine

from central.app.face_crypto import TemplateKeys


QUERIES = {
    "stores": ("SELECT chain_id, code, id, region_id, timezone, currency FROM stores", 2),
    "members": ("SELECT chain_id, member_no, id, active FROM members", 2),
    "payments": ("SELECT store_id, pos_order_no, business_date, chain_id, member_id, content_hash FROM orders", 2),
    "refunds": ("SELECT store_id, pos_refund_no, pos_order_no, business_date, content_hash FROM refunds", 2),
    "returns": ("SELECT store_id, pos_return_no, pos_order_no, business_date, content_hash FROM merchandise_returns", 2),
    "events": ("SELECT store_id, device_id, event_id, content_hash FROM ingested_events", 3),
    "member_store_references": ("""SELECT store_id, chain_id, member_id FROM member_visits
        UNION SELECT store_id, chain_id, member_id FROM face_consents
        UNION SELECT store_id, chain_id, member_id FROM orders WHERE member_id IS NOT NULL""", 3),
    "closing_reports": ("""SELECT store_id, cadence, period_start, phase, id, period_end, cutoff_at, facts
        FROM operating_reports""", 4),
}
SCOPES = {
    "store_uuid": ("stores", (2,), (0, 1)),
    "member_uuid": ("members", (2,), (0, 1)),
    "device_event_uuid": ("events", (1, 2), (0,)),
}
TEMPLATE_SQL = """SELECT t.*, c.store_id FROM face_templates t
    JOIN face_consents c ON c.member_id = t.member_id AND c.revision = t.consent_revision"""


def snapshot(url, key_spec):
    keys = TemplateKeys(key_spec["active"], key_spec["keys"]) if key_spec else None
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.begin() as db:
            db.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            revision = db.exec_driver_sql("SELECT version_num FROM alembic_version ORDER BY version_num").scalars().all()
            tables = {category: [tuple(row) for row in db.exec_driver_sql(sql)] for category, (sql, _) in QUERIES.items()}
            templates = {}
            for template in db.exec_driver_sql(TEMPLATE_SQL).mappings():
                identity = (template["chain_id"], template["member_id"])
                status = "keys_not_supplied"
                if keys:
                    try:
                        keys.decrypt(template)
                    except (KeyError, InvalidTag):
                        status = "missing_or_invalid_key"
                    else:
                        status = "verified"
                templates[identity] = (template["key_version"], template["model_version"],
                                       template["consent_revision"], status, template["store_id"])
            return revision, tables, templates
    finally:
        engine.dispose()


def compare(left, right, left_keys=None, right_keys=None):
    left_revision, left_tables, left_templates = left
    right_revision, right_tables, right_templates = right
    report = {"left_revisions": left_revision, "right_revisions": right_revision, "overlaps": {}, "conflicts": {}}
    for category, (_, key_size) in QUERIES.items():
        a, b = ({row[:key_size]: row[key_size:] for row in tables[category]} for tables in (left_tables, right_tables))
        shared = a.keys() & b.keys()
        report["overlaps"][category] = {"left": len(a), "right": len(b), "shared": len(shared)}
        report["conflicts"][category] = [key for key in sorted(shared) if a[key] != b[key]]
    for label, (category, key_columns, scope_columns) in SCOPES.items():
        def by_id(tables):
            return {tuple(row[i] for i in key_columns): tuple(row[i] for i in scope_columns)
                    for row in tables[category]}
        a, b = by_id(left_tables), by_id(right_tables)
        report["conflicts"][label] = [key for key in sorted(a.keys() & b.keys()) if a[key] != b[key]]
    report["stores"] = {
        side: [{"id": id_value, "chain": chain, "code": code} for chain, code, id_value, *_ in table["stores"]]
        for side, table in (("left", left_tables), ("right", right_tables))
    }
    versions = [{row[0] for row in templates.values()} for templates in (left_templates, right_templates)]
    report["shared_key_versions"] = sorted(versions[0] & versions[1])
    report["key_versions_with_different_material"] = []
    if left_keys and right_keys:
        a, b = left_keys["keys"], right_keys["keys"]
        report["key_versions_with_different_material"] = [
            version for version in report["shared_key_versions"] if version in a and version in b
            and not compare_digest(a[version], b[version])
        ]
    report["template_binding"] = {
        side: {"status": dict(Counter(row[3] for row in templates.values())),
               "review": [dict(chain=identity[0], member=identity[1], key=row[0], store=row[4])
                          for identity, row in templates.items() if row[3] != "verified"]}
        for side, templates in (("left", left_templates), ("right", right_templates))
    }
    report["conflicts"]["template_metadata"] = [
        identity for identity in sorted(left_templates.keys() & right_templates.keys())
        if left_templates[identity][:3] != right_templates[identity][:3]
    ]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--left-keys", type=Path)
    parser.add_argument("--right-keys", type=Path)
    args = parser.parse_args()
    specs = [json.loads(p.read_text(encoding="utf-8-sig")) if p else None for p in (args.left_keys, args.right_keys)]
    left = snapshot(os.environ["FT_CUTOVER_LEFT_URL"], specs[0])
    right = snapshot(os.environ["FT_CUTOVER_RIGHT_URL"], specs[1])
    print(json.dumps(compare(left, right, *specs), default=str, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
