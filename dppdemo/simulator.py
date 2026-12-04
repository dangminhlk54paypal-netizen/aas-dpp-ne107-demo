"""Simulated level sensor: diagnostic timeline + process values (1 Hz)."""
from __future__ import annotations

import datetime as dt
import json
import math
import random
from dataclasses import dataclass
from pathlib import Path

from .events import aggregate_status, load_catalog, make_event
from .model import DEVICE_ID

ROOT = Path(__file__).resolve().parent.parent
START = dt.datetime(2026, 12, 4, 8, 0, tzinfo=dt.timezone.utc)


@dataclass(frozen=True)
class Deadband:
    """Send process values only if a value changed enough, or max_interval_s has passed.
    Corresponds to minInterval/maxInterval of an AAS BasicEventElement."""
    level_m: float = 0.05
    quality_dB: float = 1.0
    temp_C: float = 0.5
    max_interval_s: int = 60


class Scenario:
    def __init__(self, path: Path | None = None, seed: int = 7):
        path = path or ROOT / "data" / "scenario_buildup.json"
        self.cfg = json.loads(path.read_text(encoding="utf-8"))
        self.duration = int(self.cfg["duration_s"])
        self.diags = sorted(self.cfg["diagnostics"], key=lambda d: d["t"])
        self.catalog = load_catalog()
        self.seed = seed

    # --------------------------------------------------------------- truth
    def true_status(self, t: float) -> str:
        active: set[str] = set()
        for d in self.diags:
            if d["t"] > t:
                break
            (active.add if d["type"] == "diagnostic.raised" else active.discard)(d["code"])
        return aggregate_status([self.catalog[c]["category"] for c in active])

    def process_values(self) -> list[dict]:
        """True process values for every second (deterministic with seed)."""
        rnd = random.Random(self.seed)
        p = self.cfg["process"]
        lv, sq, et = p["level"], p["signal_quality"], p["electronics_temp"]
        out = []
        for t in range(self.duration + 1):
            level = lv["mean_m"] + lv["amplitude_m"] * math.sin(2 * math.pi * t / lv["period_s"])
            level += rnd.gauss(0, lv["noise_m"])
            if t < sq["buildup_start_s"] or t >= sq["cleaned_at_s"]:
                q = sq["start_dB"]
            else:
                frac = (t - sq["buildup_start_s"]) / (sq["cleaned_at_s"] - sq["buildup_start_s"])
                q = sq["start_dB"] - frac * (sq["start_dB"] - sq["min_dB"])
            temp = et["start_C"] + et["drift_C_per_h"] * t / 3600 + rnd.gauss(0, et["noise_C"])
            out.append({"level_m": round(max(level, 0.0), 4), "signalQuality_dB": round(q, 2),
                        "electronicsTemp_C": round(temp, 2)})
        return out

    # -------------------------------------------------------------- events
    def diagnostic_events(self, start: dt.datetime = START) -> list[tuple[float, dict]]:
        return [(d["t"], make_event(DEVICE_ID, start + dt.timedelta(seconds=d["t"]), d["type"], d["code"]))
                for d in self.diags]

    def process_events(self, mode: str = "deadband", period_s: int = 10,
                       deadband: Deadband = Deadband(), start: dt.datetime = START) -> list[tuple[float, dict]]:
        """mode='periodic': every period_s seconds. mode='deadband': only on relevant change."""
        values = self.process_values()
        events, last_sent, last_t = [], None, None
        for t, v in enumerate(values):
            if mode == "periodic":
                send = t % period_s == 0
            elif mode == "deadband":
                send = (last_sent is None
                        or t - last_t >= deadband.max_interval_s
                        or abs(v["level_m"] - last_sent["level_m"]) >= deadband.level_m
                        or abs(v["signalQuality_dB"] - last_sent["signalQuality_dB"]) >= deadband.quality_dB
                        or abs(v["electronicsTemp_C"] - last_sent["electronicsTemp_C"]) >= deadband.temp_C)
            else:
                raise ValueError(mode)
            if send:
                events.append((t, make_event(DEVICE_ID, start + dt.timedelta(seconds=t), "process.values", values=v)))
                last_sent, last_t = v, t
        return events

    def all_events(self, **kw) -> list[tuple[float, dict]]:
        evs = self.diagnostic_events() + self.process_events(**kw)
        return sorted(evs, key=lambda x: x[0])
