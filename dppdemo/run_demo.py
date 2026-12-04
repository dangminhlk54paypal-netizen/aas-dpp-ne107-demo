"""End-to-end demo: simulated device -> MQTT -> twin updater -> AAS -> HTTP API / DPP.

    .venv/bin/python -m dppdemo.run_demo                 # in-memory bus, scenario at 600x speed
    .venv/bin/python -m dppdemo.run_demo --mqtt          # embedded MQTT broker (amqtt) + paho clients
    .venv/bin/python -m dppdemo.run_demo --mqtt --serve  # keep the API running after the scenario

API while running: http://127.0.0.1:8081/dpp/<b64(aasId)>?role=operator  (URLs are printed at start)
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path

from basyx.aas.adapter import aasx
from basyx.aas.adapter.json import write_aas_json_file

from . import model as m
from .api import AasApi, b64, make_server
from .dpp import build_view
from .simulator import Scenario
from .transport import DEVICE_EVENT_TOPIC, InMemoryBus, MqttBus, start_embedded_broker
from .updater import TwinUpdater

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "out"


def export(store, out: Path) -> None:
    out.mkdir(exist_ok=True)
    with open(out / "aas_final.json", "w", encoding="utf-8") as f:
        write_aas_json_file(f, store)
    with aasx.AASXWriter(str(out / "LevelSensor_LS80_0001.aasx")) as writer:
        writer.write_aas(aas_ids=[m.AAS_ID], object_store=store,
                         file_store=aasx.DictSupplementaryFileContainer(), write_json=True)
    for role in ("public", "operator", "service"):
        (out / f"dpp_{role}.json").write_text(
            json.dumps(build_view(store, role), ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mqtt", action="store_true", help="use an embedded MQTT broker instead of the in-memory bus")
    ap.add_argument("--mqtt-port", type=int, default=1883)
    ap.add_argument("--port", type=int, default=8081, help="HTTP API port")
    ap.add_argument("--speed", type=float, default=600.0, help="simulated seconds per real second")
    ap.add_argument("--serve", action="store_true", help="keep the API running after the scenario (Ctrl+C)")
    args = ap.parse_args()

    store = m.build_store()
    lock = threading.Lock()

    if args.mqtt:
        start_embedded_broker(args.mqtt_port)
        twin_bus = MqttBus(port=args.mqtt_port, client_id="twin")
        device_bus = MqttBus(port=args.mqtt_port, client_id="device")
        consumer_bus = MqttBus(port=args.mqtt_port, client_id="consumer")
    else:
        twin_bus = device_bus = consumer_bus = InMemoryBus()

    updater = TwinUpdater(store, publish=twin_bus.publish)
    stats = {"applied": 0, "rejected": {}}

    def on_device_event(_topic: str, event: dict) -> None:
        with lock:
            res = updater.apply(event)
        if res.applied:
            stats["applied"] += 1
        else:
            stats["rejected"][res.reason] = stats["rejected"].get(res.reason, 0) + 1

    def on_status(topic: str, msg: dict) -> None:
        p = msg["payload"]
        print(f"  [{msg['timeStamp']}] {topic}: {p['previous']} -> {p['current']} "
              f"({p['trigger']['action']} {p['trigger']['code']}), aktiv: {p['activeCodes'] or '-'}")

    twin_bus.subscribe(DEVICE_EVENT_TOPIC.format(device_id="+"), on_device_event)
    consumer_bus.subscribe(f"aas/{m.DEVICE_ID}/#", on_status)
    time.sleep(0.3 if args.mqtt else 0)  # let subscriptions settle

    server = make_server(AasApi(store, lock), args.port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{args.port}"
    print(f"Transport: {'MQTT (amqtt, Port ' + str(args.mqtt_port) + ')' if args.mqtt else 'In-Memory'}")
    print(f"API:  {base}/shells")
    print(f"      {base}/submodels/{b64(m.SM_DIAG)}/$value")
    print(f"DPP:  {base}/dpp/{b64(m.AAS_ID)}?role=public|operator|service\n")

    sc = Scenario()
    events = sc.all_events(mode="deadband")
    topic = DEVICE_EVENT_TOPIC.format(device_id=m.DEVICE_ID)
    print(f"Szenario: {sc.duration} s simuliert, {len(events)} Ereignisse, Faktor {args.speed:g}x\n")
    t0, prev = time.time(), 0.0
    for t_sim, ev in events:
        delay = (t_sim - prev) / args.speed
        if delay > 0:
            time.sleep(delay)
        prev = t_sim
        device_bus.publish(topic, ev)

    time.sleep(1.0 if args.mqtt else 0)  # let the last messages arrive
    print(f"\nFertig in {time.time() - t0:.1f} s. Angewendet: {stats['applied']}, "
          f"verworfen: {stats['rejected'] or 0}. Status jetzt: {updater.status}")
    with lock:
        export(store, OUT)
    print(f"Export: {OUT}/aas_final.json, LevelSensor_LS80_0001.aasx, dpp_public|operator|service.json")

    if args.serve:
        print(f"\nAPI läuft weiter auf {base} (Ctrl+C beendet).")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    server.shutdown()
    for bus in {id(b): b for b in (twin_bus, device_bus, consumer_bus)}.values():
        bus.close()


if __name__ == "__main__":
    main()
