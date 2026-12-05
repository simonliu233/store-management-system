"""Regenerate the shared contract from the runtime event schemas."""
import json
from copy import deepcopy
from pathlib import Path

from central.app.schemas import CHANGES, EVENT_MODELS, Batch, Event


def build():
    definitions = {}
    variants = []
    for kind, model in EVENT_MODELS.items():
        payload = model.model_json_schema()
        definitions.update(payload.pop("$defs", {}))
        if kind == "ops.change_requested":
            change = definitions["Change"]
            definitions["Change"] = {"oneOf": [
                {**change, "properties": {**change["properties"], "kind": {"const": name},
                                          "payload": cls.model_json_schema()}}
                for name, cls in CHANGES.items()
            ]}
        event = Event.model_json_schema()
        event["properties"].update(type={"const": kind}, payload=payload)
        variants.append(event)
    contract = deepcopy(Batch.model_json_schema())
    contract["properties"]["events"]["items"] = {"oneOf": variants}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema",
            **contract, "$defs": definitions}


def main():
    path = Path("contracts/events-v1.schema.json")
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
