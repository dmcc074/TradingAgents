"""Regenerate the JSON Schema exports from specs/schemas.py.

Usage: uv run python -m specs.export_json_schema
"""

from __future__ import annotations

import json
from pathlib import Path

from specs.schemas import ReflexDecision, SnapshotEnvelope

HERE = Path(__file__).resolve().parent


def main() -> None:
    targets = {
        "reflex_decision.schema.json": ReflexDecision,
        "snapshot.schema.json": SnapshotEnvelope,
    }
    for filename, model in targets.items():
        schema = model.model_json_schema(mode="serialization")
        (HERE / filename).write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote specs/{filename}")


if __name__ == "__main__":
    main()
