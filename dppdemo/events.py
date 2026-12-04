"""Device events (device -> twin): JSON Schema validation and helpers."""
from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path

import jsonschema

# Note: format "date-time" is only checked if rfc3339-validator is installed (see requirements.txt).

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schemas" / "device_event.schema.json").read_text(encoding="utf-8"))
_VALIDATOR = jsonschema.Draft202012Validator(SCHEMA, format_checker=jsonschema.FormatChecker())

# NE107 categories, highest priority first.
NE107_PRIORITY = ["F", "C", "S", "M"]
NE107_TEXT = {
    "OK": "Gerät in Ordnung",
    "F": "Ausfall (Failure)",
    "C": "Funktionskontrolle (Function check)",
    "S": "Außerhalb der Spezifikation (Out of specification)",
    "M": "Wartungsbedarf (Maintenance required)",
}


class InvalidEvent(ValueError):
    pass


def validate(event: dict) -> None:
    errors = sorted(_VALIDATOR.iter_errors(event), key=lambda e: list(e.path))
    if errors:
        raise InvalidEvent("; ".join(f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message}" for e in errors))


def aggregate_status(categories: list[str]) -> str:
    """NE107: the highest-priority active category wins; no active diagnostic -> OK."""
    for cat in NE107_PRIORITY:
        if cat in categories:
            return cat
    return "OK"


def load_catalog(path: Path | None = None) -> dict[str, dict]:
    path = path or ROOT / "data" / "diagnostic_catalog.json"
    return json.loads(path.read_text(encoding="utf-8"))["diagnostics"]


def make_event(device_id: str, ts: dt.datetime, type_: str, code: str | None = None,
               values: dict | None = None) -> dict:
    ev = {"eventId": str(uuid.uuid4()), "deviceId": device_id,
          "timestamp": ts.isoformat().replace("+00:00", "Z"), "type": type_}
    if code is not None:
        ev["code"] = code
    if values is not None:
        ev["values"] = values
    return ev


def parse_ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
