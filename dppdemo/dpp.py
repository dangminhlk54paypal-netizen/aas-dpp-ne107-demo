"""Digital Product Passport views on top of the AAS.

Not every viewer should see everything. Three roles (demo assumption):
- public   : static DPP data (nameplate, carbon footprint)
- operator : + current NE107 status, active diagnostics with message and remedy, process values
- service  : + cause, diagnostic source and full history (manufacturer service)
"""
from __future__ import annotations

import datetime as dt

from basyx.aas import model

from . import model as m

ROLES = ("public", "operator", "service")


def value_only(el: model.SubmodelElement | model.Submodel):
    """Simplified value-only serialization (idea of the AAS API $value format)."""
    if isinstance(el, model.Submodel):
        return {e.id_short: value_only(e) for e in el.submodel_element
                if not isinstance(e, model.BasicEventElement)}
    if isinstance(el, model.Property):
        v = el.value
        if isinstance(v, (dt.datetime, dt.date)):
            return v.isoformat().replace("+00:00", "Z")
        return v
    if isinstance(el, model.MultiLanguageProperty):
        return dict(el.value) if el.value else {}
    if isinstance(el, model.SubmodelElementCollection):
        return {e.id_short: value_only(e) for e in el.value}
    if isinstance(el, model.SubmodelElementList):
        return [value_only(e) for e in el.value]
    if isinstance(el, model.BasicEventElement):
        return {"messageTopic": el.message_topic,
                "lastUpdate": el.last_update.isoformat().replace("+00:00", "Z") if el.last_update else None}
    raise TypeError(type(el))


def build_view(store: model.DictIdentifiableStore, role: str) -> dict:
    if role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    aas: model.AssetAdministrationShell = store.get_item(m.AAS_ID)
    view: dict = {
        "aasId": aas.id,
        "assetId": aas.asset_information.global_asset_id,
        "role": role,
        "nameplate": value_only(store.get_item(m.SM_NAMEPLATE)),
        "carbonFootprint": value_only(store.get_item(m.SM_CARBON)),
    }
    if role == "public":
        return view

    diag = value_only(store.get_item(m.SM_DIAG))
    hidden_for_operator = {"Cause", "Source"}
    active = diag["ActiveDiagnostics"]
    if role == "operator":
        active = [{k: v for k, v in d.items() if k not in hidden_for_operator} for d in active]
    view["status"] = {
        "ne107": diag["DeviceStatus"],
        "text": diag["StatusText"],
        "lastUpdate": diag["LastUpdate"],
        "activeDiagnostics": active,
    }
    view["operationalData"] = value_only(store.get_item(m.SM_OPDATA))
    if role == "service":
        view["status"]["history"] = diag["History"]
    return view
