"""Builds the Asset Administration Shell (AAS) for a fictional radar level sensor.

Submodels:
- Nameplate          (static, simplified after IDTA 02006 "Digital Nameplate")
- CarbonFootprint    (static, simplified after IDTA 02023 "Carbon Footprint")
- DiagnosticState    (dynamic, own proposal: NE107 status + active diagnostics + history)
- OperationalData    (dynamic, process values)

Static submodels = classic DPP content. Dynamic submodels = what the thesis adds.
"""
from __future__ import annotations

import datetime as dt

from basyx.aas import model

DEVICE_ID = "LS80-0001"
AAS_ID = f"urn:demo:aas:levelsensor:{DEVICE_ID}"
ASSET_ID = f"urn:demo:asset:levelsensor:{DEVICE_ID}"

SM_NAMEPLATE = f"urn:demo:sm:{DEVICE_ID}:Nameplate"
SM_CARBON = f"urn:demo:sm:{DEVICE_ID}:CarbonFootprint"
SM_DIAG = f"urn:demo:sm:{DEVICE_ID}:DiagnosticState"
SM_OPDATA = f"urn:demo:sm:{DEVICE_ID}:OperationalData"

# Semantic IDs. Nameplate / CarbonFootprint point to the IDTA templates (simplified content),
# DiagnosticState / OperationalData are own proposals (no IDTA template used here).
SEM_NAMEPLATE = "https://admin-shell.io/zvei/nameplate/2/0/Nameplate"
SEM_CARBON = "https://admin-shell.io/idta/CarbonFootprint/CarbonFootprint/0/9"
SEM_DIAG = "urn:demo:semantic:DiagnosticState:1:0"
SEM_DIAG_ENTRY = "urn:demo:semantic:DiagnosticState:1:0:Diagnostic"
SEM_HIST_ENTRY = "urn:demo:semantic:DiagnosticState:1:0:HistoryEntry"
SEM_OPDATA = "urn:demo:semantic:OperationalData:1:0"

MQTT_TOPIC_STATUS = f"aas/{DEVICE_ID}/DiagnosticState/StatusChanged"

EPOCH = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)


def _sem(iri: str) -> model.ExternalReference:
    return model.ExternalReference((model.Key(model.KeyTypes.GLOBAL_REFERENCE, iri),))


def _mlp(id_short: str, de: str, en: str | None = None) -> model.MultiLanguageProperty:
    texts = {"de": de}
    if en:
        texts["en"] = en
    return model.MultiLanguageProperty(id_short, value=model.MultiLanguageTextType(texts))


def _prop(id_short: str, value_type, value=None, unit: str | None = None) -> model.Property:
    desc = model.MultiLanguageTextType({"de": f"Einheit: {unit}"}) if unit else None
    return model.Property(id_short, value_type=value_type, value=value, description=desc)


def build_nameplate() -> model.Submodel:
    return model.Submodel(
        SM_NAMEPLATE,
        id_short="Nameplate",
        semantic_id=_sem(SEM_NAMEPLATE),
        submodel_element=[
            _mlp("ManufacturerName", "Demo Messtechnik GmbH"),
            _mlp("ManufacturerProductDesignation", "Radar-Füllstandsensor LS80", "Radar level sensor LS80"),
            _prop("SerialNumber", model.datatypes.String, DEVICE_ID),
            _prop("YearOfConstruction", model.datatypes.String, "2026"),
            _prop("URIOfTheProduct", model.datatypes.String, f"https://example.org/products/{DEVICE_ID}"),
        ],
    )


def build_carbon_footprint() -> model.Submodel:
    pcf = model.SubmodelElementCollection(
        "ProductCarbonFootprint",
        value=[
            _prop("PCFCalculationMethod", model.datatypes.String, "GHG Protocol"),
            _prop("PCFCO2eq", model.datatypes.Double, 18.4, unit="kg CO2e"),
            _prop("PCFLifeCyclePhase", model.datatypes.String, "Cradle-to-gate"),
        ],
    )
    return model.Submodel(SM_CARBON, id_short="CarbonFootprint", semantic_id=_sem(SEM_CARBON),
                          submodel_element=[pcf])


def build_diagnostic_state() -> model.Submodel:
    status = _prop("DeviceStatus", model.datatypes.String, "OK")
    status.description = model.MultiLanguageTextType(
        {"de": "Zusammengefasster Gerätestatus nach NE107: OK, F, C, S oder M"})
    sm = model.Submodel(
        SM_DIAG,
        id_short="DiagnosticState",
        semantic_id=_sem(SEM_DIAG),
        submodel_element=[
            status,
            _prop("StatusText", model.datatypes.String, "Gerät in Ordnung"),
            _prop("ActiveDiagnosticCount", model.datatypes.Int, 0),
            model.SubmodelElementList(
                "ActiveDiagnostics", type_value_list_element=model.SubmodelElementCollection,
                semantic_id_list_element=_sem(SEM_DIAG_ENTRY)),
            model.SubmodelElementList(
                "History", type_value_list_element=model.SubmodelElementCollection,
                semantic_id_list_element=_sem(SEM_HIST_ENTRY)),
            _prop("LastUpdate", model.datatypes.DateTime, EPOCH),
        ],
    )
    # Event element: observes DeviceStatus, sends a message when the status changes.
    sm.submodel_element.add(model.BasicEventElement(
        "StatusChanged",
        observed=model.ModelReference.from_referable(status),
        direction=model.Direction.OUTPUT,
        state=model.StateOfEvent.ON,
        message_topic=MQTT_TOPIC_STATUS,
    ))
    return sm


def build_operational_data() -> model.Submodel:
    return model.Submodel(
        SM_OPDATA,
        id_short="OperationalData",
        semantic_id=_sem(SEM_OPDATA),
        submodel_element=[
            _prop("Level", model.datatypes.Double, 0.0, unit="m"),
            _prop("SignalQuality", model.datatypes.Double, 0.0, unit="dB"),
            _prop("ElectronicsTemperature", model.datatypes.Double, 0.0, unit="°C"),
            _prop("LastUpdate", model.datatypes.DateTime, EPOCH),
        ],
    )


def build_store() -> model.DictIdentifiableStore:
    """Returns an object store with the AAS and its four submodels."""
    submodels = [build_nameplate(), build_carbon_footprint(), build_diagnostic_state(), build_operational_data()]
    aas = model.AssetAdministrationShell(
        id_=AAS_ID,
        id_short="LevelSensor_LS80_0001",
        asset_information=model.AssetInformation(
            asset_kind=model.AssetKind.INSTANCE, global_asset_id=ASSET_ID),
        submodel={model.ModelReference.from_referable(sm) for sm in submodels},
    )
    store = model.DictIdentifiableStore()
    store.add(aas)
    for sm in submodels:
        store.add(sm)
    return store
