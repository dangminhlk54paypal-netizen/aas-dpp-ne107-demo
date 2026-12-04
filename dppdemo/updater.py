"""Applies device events to the AAS (event-based update of the twin).

Rules:
- Every event is validated against the JSON Schema.
- Duplicates (same eventId, e.g. MQTT QoS 1 redelivery) are ignored.
- Out-of-order events: an event older than the last applied event for the same
  diagnostic code is ignored, so a late "raised" cannot overwrite a newer "cleared".
- After every diagnostic change the NE107 status is recomputed. If it changed, an
  outgoing message is created for the BasicEventElement "StatusChanged".
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Callable

from basyx.aas import model

from . import model as m
from .events import NE107_TEXT, InvalidEvent, aggregate_status, load_catalog, parse_ts, validate

HISTORY_LIMIT = 50

Publish = Callable[[str, dict], None]


@dataclass
class ApplyResult:
    applied: bool
    reason: str = ""
    outgoing: list[dict] = field(default_factory=list)


class TwinUpdater:
    def __init__(self, store: model.DictIdentifiableStore, catalog: dict | None = None,
                 publish: Publish | None = None, device_id: str = m.DEVICE_ID):
        self.store = store
        self.catalog = catalog or load_catalog()
        self.publish = publish
        self.device_id = device_id
        self.active: dict[str, dt.datetime] = {}  # code -> since
        self._seen: set[str] = set()
        self._last_ts_per_code: dict[str, dt.datetime] = {}
        self.diag_sm: model.Submodel = store.get_item(m.SM_DIAG)
        self.op_sm: model.Submodel = store.get_item(m.SM_OPDATA)

    # ------------------------------------------------------------------ public
    @property
    def status(self) -> str:
        return self.diag_sm.get_referable("DeviceStatus").value

    def apply(self, event: dict) -> ApplyResult:
        try:
            validate(event)
        except InvalidEvent as exc:
            return ApplyResult(False, f"invalid: {exc}")
        if event["deviceId"] != self.device_id:
            return ApplyResult(False, "unknown device")
        if event["eventId"] in self._seen:
            return ApplyResult(False, "duplicate")
        self._seen.add(event["eventId"])
        ts = parse_ts(event["timestamp"])

        if event["type"] == "process.values":
            self._apply_process_values(event["values"], ts)
            return ApplyResult(True)

        code = event["code"]
        if code not in self.catalog:
            return ApplyResult(False, f"unknown diagnostic code {code}")
        last = self._last_ts_per_code.get(code)
        if last is not None and ts < last:
            return ApplyResult(False, "out of order")
        self._last_ts_per_code[code] = ts

        raised = event["type"] == "diagnostic.raised"
        if raised and code in self.active:
            return ApplyResult(False, "already active")
        if not raised and code not in self.active:
            return ApplyResult(False, "not active")
        if raised:
            self.active[code] = ts
        else:
            del self.active[code]
        return ApplyResult(True, outgoing=self._after_diagnostic_change(code, raised, ts))

    # ----------------------------------------------------------------- private
    def _apply_process_values(self, values: dict, ts: dt.datetime) -> None:
        mapping = {"level_m": "Level", "signalQuality_dB": "SignalQuality",
                   "electronicsTemp_C": "ElectronicsTemperature"}
        for key, id_short in mapping.items():
            if key in values:
                self.op_sm.get_referable(id_short).value = float(values[key])
        self.op_sm.get_referable("LastUpdate").value = ts

    def _after_diagnostic_change(self, code: str, raised: bool, ts: dt.datetime) -> list[dict]:
        previous = self.status
        current = aggregate_status([self.catalog[c]["category"] for c in self.active])

        self._set("DeviceStatus", current)
        self._set("StatusText", NE107_TEXT[current])
        self._set("ActiveDiagnosticCount", len(self.active))
        self._set("LastUpdate", ts)
        self._rebuild_active_list()
        self._append_history(ts, code, "raised" if raised else "cleared", current)

        if current == previous:
            return []
        event_el: model.BasicEventElement = self.diag_sm.get_referable("StatusChanged")
        event_el.last_update = ts
        msg = {
            # Structure follows the AAS event message idea (source, observable, topic, payload);
            # field names are simplified for this demo.
            "source": m.SM_DIAG + "#StatusChanged",
            "observableReference": m.SM_DIAG + "#DeviceStatus",
            "topic": event_el.message_topic,
            "timeStamp": ts.isoformat().replace("+00:00", "Z"),
            "payload": {
                "previous": previous,
                "current": current,
                "statusText": NE107_TEXT[current],
                "trigger": {"code": code, "action": "raised" if raised else "cleared"},
                "activeCodes": sorted(self.active),
            },
        }
        if self.publish:
            self.publish(event_el.message_topic, msg)
        return [msg]

    def _set(self, id_short: str, value) -> None:
        self.diag_sm.get_referable(id_short).value = value

    def _rebuild_active_list(self) -> None:
        lst: model.SubmodelElementList = self.diag_sm.get_referable("ActiveDiagnostics")
        lst.value.clear()
        # Sort: highest NE107 priority first, then oldest first.
        order = {"F": 0, "C": 1, "S": 2, "M": 3}
        for code, since in sorted(self.active.items(),
                                  key=lambda kv: (order[self.catalog[kv[0]]["category"]], kv[1])):
            d = self.catalog[code]
            lst.value.append(model.SubmodelElementCollection(
                None,
                semantic_id=lst.semantic_id_list_element,
                value=[
                    model.Property("Code", model.datatypes.String, code),
                    model.Property("Category", model.datatypes.String, d["category"]),
                    model.Property("Message", model.datatypes.String, d["message"]),
                    model.Property("Cause", model.datatypes.String, d["cause"]),
                    model.Property("Remedy", model.datatypes.String, d["remedy"]),
                    model.Property("Source", model.datatypes.String, d["source"]),
                    model.Property("Since", model.datatypes.DateTime, since),
                ],
            ))

    def _append_history(self, ts: dt.datetime, code: str, action: str, status_after: str) -> None:
        lst: model.SubmodelElementList = self.diag_sm.get_referable("History")
        if len(lst.value) >= HISTORY_LIMIT:
            del lst.value[0]
        lst.value.append(model.SubmodelElementCollection(
            None,
            semantic_id=lst.semantic_id_list_element,
            value=[
                model.Property("Timestamp", model.datatypes.DateTime, ts),
                model.Property("Code", model.datatypes.String, code),
                model.Property("Action", model.datatypes.String, action),
                model.Property("StatusAfter", model.datatypes.String, status_after),
            ],
        ))
