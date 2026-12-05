import json
from pathlib import Path
from uuid import uuid4

from jsonschema import Draft202012Validator

from scripts.event_contract import build

from conftest import batch, event


def test_contract_matches_runtime_schemas():
    schema = json.loads(Path("contracts/events-v1.schema.json").read_text(encoding="utf-8"))
    assert schema == build()
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    for example in Path("contracts/examples").glob("*.json"):
        validator.validate(json.loads(example.read_text(encoding="utf-8")))


def test_invalid_event_does_not_block_valid_neighbors(lab):
    identifier = str(uuid4())
    malformed = {"event_id": identifier, "type": "footfall.crossed"}
    valid = event("footfall.crossed", direction="out", counter_revision=1)
    results = batch(lab, "st-01", malformed, valid)
    assert results[0] == {"event_id": identifier, "status": "rejected", "reason_code": "invalid_event"}
    assert results[1]["status"] == "accepted"
