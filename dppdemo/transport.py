"""Message transport: in-memory bus (tests, no broker) or MQTT (paho client + optional embedded amqtt broker)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Callable

Handler = Callable[[str, dict], None]

DEVICE_EVENT_TOPIC = "devices/{device_id}/events"


def topic_matches(flt: str, topic: str) -> bool:
    f, t = flt.split("/"), topic.split("/")
    for i, part in enumerate(f):
        if part == "#":
            return True
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(f) == len(t)


class InMemoryBus:
    def __init__(self):
        self._subs: list[tuple[str, Handler]] = []

    def subscribe(self, flt: str, handler: Handler) -> None:
        self._subs.append((flt, handler))

    def publish(self, topic: str, payload: dict) -> None:
        for flt, h in list(self._subs):
            if topic_matches(flt, topic):
                h(topic, json.loads(json.dumps(payload)))  # copy, like a real transport

    def close(self) -> None:
        pass


class MqttBus:
    def __init__(self, host: str = "127.0.0.1", port: int = 1883, client_id: str = "dppdemo"):
        import paho.mqtt.client as mqtt

        self._handlers: list[tuple[str, Handler]] = []
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        self._client.on_message = self._on_message
        self._client.connect(host, port)
        self._client.loop_start()

    def _on_message(self, _client, _userdata, msg) -> None:
        payload = json.loads(msg.payload)
        for flt, h in list(self._handlers):
            if topic_matches(flt, msg.topic):
                h(msg.topic, payload)

    def subscribe(self, flt: str, handler: Handler) -> None:
        self._handlers.append((flt, handler))
        self._client.subscribe(flt, qos=1)

    def publish(self, topic: str, payload: dict) -> None:
        self._client.publish(topic, json.dumps(payload), qos=1)

    def close(self) -> None:
        self._client.loop_stop()
        self._client.disconnect()


def start_embedded_broker(port: int = 1883, timeout_s: float = 10.0) -> None:
    """Starts an amqtt broker in a daemon thread (demo only, no auth)."""
    from amqtt.broker import Broker

    cfg = {"listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{port}"}},
           "plugins": {"amqtt.plugins.authentication.AnonymousAuthPlugin": {"allow_anonymous": True}}}

    def run() -> None:
        async def main() -> None:
            broker = Broker(cfg)
            await broker.start()
            await asyncio.Event().wait()
        asyncio.run(main())

    threading.Thread(target=run, daemon=True, name="mqtt-broker").start()
    import paho.mqtt.client as mqtt

    # Probe with a real MQTT connect (a bare TCP probe makes the broker log a warning).
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        probe = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="probe")
        try:
            probe.connect("127.0.0.1", port)
            probe.disconnect()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"MQTT broker did not start on port {port}")
