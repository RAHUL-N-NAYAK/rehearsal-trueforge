"""Remediation outcome memory: a JSON file of predicted vs actual results.

In the TrueForge build, back this with TrueForge Memory instead of a local file.
"""
from __future__ import annotations

import json
from pathlib import Path


class OutcomeMemory:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.records: list[dict] = json.loads(self.path.read_text()) if self.path.exists() else []

    def record(self, entry: dict) -> None:
        self.records.append(entry)
        self.path.write_text(json.dumps(self.records, indent=2))

    def lookup(self, incident_type: str, strategy: str, conditions: dict) -> list[dict]:
        """Past outcomes for this incident + strategy whose conditions match the current ones."""
        hits = []
        for r in self.records:
            if r["incident_type"] != incident_type or r["strategy"] != strategy:
                continue
            if all(conditions.get(k) == v for k, v in r.get("conditions", {}).items()):
                hits.append(r)
        return hits
