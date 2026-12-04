import datetime as dt
import io
import json

import pytest
from basyx.aas import model
from basyx.aas.adapter import aasx
from basyx.aas.adapter.json import read_aas_json_file, write_aas_json_file

from dppdemo import model as m
from dppdemo.api import AasApi, ApiError, b64
from dppdemo.compare import compare_status
from dppdemo.dpp import build_view
from dppdemo.events import aggregate_status, make_event, validate, InvalidEvent
from dppdemo.simulator import Scenario
from dppdemo.transport import InMemoryBus, topic_matches
from dppdemo.updater import HISTORY_LIMIT, TwinUpdater

T0 = dt.datetime(2026, 12, 4, 8, tzinfo=dt.timezone.utc)


def ts(s):
    return T0 + dt.timedelta(seconds=s)


@pytest.fixture
def twin():
    return TwinUpdater(m.build_store())


# ---------------------------------------------------------------- NE107 logic
@pytest.mark.parametrize("cats,expected", [
    ([], "OK"), (["M"], "M"), (["M", "S"], "S"), (["S", "C", "M"], "C"), (["M", "F", "C"], "F")])
def test_ne107_priority(cats, expected):
    assert aggregate_status(cats) == expected


# ------------------------------------------------------------------ schema
def test_schema_rejects_bad_events():
    good = make_event(m.DEVICE_ID, T0, "diagnostic.raised", "D510")
    validate(good)
    for bad in [
        {**good, "code": "X1"},                                   # pattern
        {k: v for k, v in good.items() if k != "code"},            # diagnostic without code
        {**good, "type": "process.values", "values": {"level_m": 1}},  # process with code
        make_event(m.DEVICE_ID, T0, "process.values", values={}),  # empty values
        {**good, "timestamp": "yesterday"},                        # format
        {**good, "extra": 1},                                      # additionalProperties
    ]:
        with pytest.raises(InvalidEvent):
            validate(bad)


# ----------------------------------------------------------------- updater
def test_status_follows_events_and_publishes_only_on_change(twin):
    out = []
    twin.publish = lambda topic, msg: out.append((topic, msg))
    twin.apply(make_event(m.DEVICE_ID, ts(1), "diagnostic.raised", "D510"))   # OK -> M
    twin.apply(make_event(m.DEVICE_ID, ts(2), "diagnostic.raised", "D520"))   # M stays M
    twin.apply(make_event(m.DEVICE_ID, ts(3), "diagnostic.raised", "D210"))   # M -> F
    assert twin.status == "F"
    assert [msg["payload"]["current"] for _, msg in out] == ["M", "F"]
    assert out[0][0] == m.MQTT_TOPIC_STATUS
    active = twin.diag_sm.get_referable("ActiveDiagnostics").value
    assert [e.get_referable("Code").value for e in active] == ["D210", "D510", "D520"]  # F first
    assert twin.diag_sm.get_referable("StatusChanged").last_update == ts(3)


def test_duplicate_out_of_order_and_unknown(twin):
    ev = make_event(m.DEVICE_ID, ts(10), "diagnostic.raised", "D510")
    assert twin.apply(ev).applied
    assert twin.apply(ev).reason == "duplicate"
    assert twin.apply(make_event(m.DEVICE_ID, ts(20), "diagnostic.cleared", "D510")).applied
    late = twin.apply(make_event(m.DEVICE_ID, ts(15), "diagnostic.raised", "D510"))
    assert late.reason == "out of order" and twin.status == "OK"
    assert "unknown diagnostic code" in twin.apply(make_event(m.DEVICE_ID, ts(30), "diagnostic.raised", "D999")).reason
    assert twin.apply(make_event("OTHER", ts(30), "diagnostic.raised", "D510")).reason == "unknown device"
    assert twin.apply({"foo": 1}).reason.startswith("invalid")


def test_history_is_bounded(twin):
    for i in range(HISTORY_LIMIT + 10):
        typ = "diagnostic.raised" if i % 2 == 0 else "diagnostic.cleared"
        assert twin.apply(make_event(m.DEVICE_ID, ts(i), typ, "D510")).applied
    hist = twin.diag_sm.get_referable("History").value
    assert len(hist) == HISTORY_LIMIT
    assert hist[-1].get_referable("Timestamp").value == ts(HISTORY_LIMIT + 9)


def test_process_values(twin):
    twin.apply(make_event(m.DEVICE_ID, ts(5), "process.values", values={"level_m": 2.5, "electronicsTemp_C": 40}))
    assert twin.op_sm.get_referable("Level").value == 2.5
    assert twin.op_sm.get_referable("ElectronicsTemperature").value == 40.0
    assert twin.op_sm.get_referable("LastUpdate").value == ts(5)


# --------------------------------------------- full scenario + serialization
def _run_scenario():
    store = m.build_store()
    bus = InMemoryBus()
    twin = TwinUpdater(store, publish=bus.publish)
    changes = []
    bus.subscribe("devices/+/events", lambda _t, ev: twin.apply(ev))
    bus.subscribe("aas/#", lambda _t, msg: changes.append(msg["payload"]["current"]))
    for _, ev in Scenario().all_events(mode="deadband"):
        bus.publish(f"devices/{m.DEVICE_ID}/events", ev)
    return store, twin, changes


def test_full_scenario_status_sequence():
    _, twin, changes = _run_scenario()
    assert changes == ["M", "S", "C", "S", "F", "S", "M", "OK", "C", "OK"]
    assert twin.status == "OK"


def test_json_and_aasx_roundtrip(tmp_path):
    store, _, _ = _run_scenario()
    buf = io.StringIO()
    write_aas_json_file(buf, store)
    buf.seek(0)
    again = read_aas_json_file(buf, failsafe=False)
    assert again.get_item(m.SM_DIAG).get_referable("DeviceStatus").value == "OK"
    assert len(again.get_item(m.SM_DIAG).get_referable("History").value) == 10

    path = tmp_path / "t.aasx"
    with aasx.AASXWriter(str(path)) as w:
        w.write_aas(aas_ids=[m.AAS_ID], object_store=store,
                    file_store=aasx.DictSupplementaryFileContainer(), write_json=True)
    objs, files = model.DictIdentifiableStore(), aasx.DictSupplementaryFileContainer()
    with aasx.AASXReader(str(path)) as r:
        r.read_into(objs, files)
    assert {o.id for o in objs} == {m.AAS_ID, m.SM_NAMEPLATE, m.SM_CARBON, m.SM_DIAG, m.SM_OPDATA}


# --------------------------------------------------------------- DPP + API
def test_dpp_roles_hide_data():
    store, twin, _ = _run_scenario()
    twin.apply(make_event(m.DEVICE_ID, ts(99999), "diagnostic.raised", "D420"))
    pub, op, svc = (build_view(store, r) for r in ("public", "operator", "service"))
    assert "status" not in pub and "operationalData" not in pub
    assert op["status"]["ne107"] == "S"
    assert "Cause" not in op["status"]["activeDiagnostics"][0] and "history" not in op["status"]
    assert "Cause" in svc["status"]["activeDiagnostics"][0] and len(svc["status"]["history"]) == 11


def test_api_routes():
    store, _, _ = _run_scenario()
    api = AasApi(store)
    assert len(api.handle("/shells", {})["result"]) == 1
    assert len(api.handle("/submodels", {})["result"]) == 4
    sm = b64(m.SM_DIAG)
    assert api.handle(f"/submodels/{sm}/submodel-elements/DeviceStatus/$value", {}) == "OK"
    assert api.handle(f"/submodels/{sm}/submodel-elements/History.0.Code/$value", {}) == "D510"
    assert api.handle(f"/submodels/{sm}/$value", {})["ActiveDiagnosticCount"] == 0
    json.loads(api.to_json(api.handle(f"/submodels/{sm}", {})))  # full AAS JSON serializable
    assert api.handle(f"/dpp/{b64(m.AAS_ID)}", {"role": ["public"]})["role"] == "public"
    for path, code in [(f"/submodels/{sm}/submodel-elements/Nope", 404), ("/dpp/%%%", 400),
                       (f"/dpp/{b64(m.AAS_ID)}?", 400), (f"/shells/{b64(m.SM_DIAG)}", 404)]:
        with pytest.raises(ApiError) as e:
            api.handle(path, {"role": ["admin"]} if path.startswith("/dpp/" + b64(m.AAS_ID)) else {})
        assert e.value.status == code


def test_topic_matching():
    assert topic_matches("devices/+/events", "devices/LS80/events")
    assert not topic_matches("devices/+/events", "devices/LS80/x/events")
    assert topic_matches("aas/#", "aas/a/b/c")


# --------------------------------------------------------------- evaluation
def test_event_beats_slow_polling():
    sc = Scenario()
    ev, p1, p10, p60 = compare_status(sc, 0.2, [1, 10, 60])
    assert ev.missed == 0 and ev.messages == len(sc.diags)
    assert p60.missed > 0 and p60.stale_pct > ev.stale_pct
    assert p1.messages > 100 * ev.messages
