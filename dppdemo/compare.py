"""Compare event-based vs. polling updates of the twin (simulated time, deterministic).

Part A - NE107 status: How quickly and how completely does the twin follow the device?
Part B - process values: messages vs. accuracy (periodic vs. deadband).

Run:  .venv/bin/python -m dppdemo.compare
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from .simulator import Deadband, Scenario

ROOT = Path(__file__).resolve().parent.parent
DT = 0.1  # evaluation grid in seconds
N_PHASES = 10  # polling start offsets averaged


@dataclass
class StatusResult:
    name: str
    messages: int
    stale_pct: float
    mean_delay_s: float
    max_delay_s: float
    missed: float  # averaged over polling phases
    episodes: int


def _episodes(sc: Scenario) -> list[tuple[float, float, str]]:
    """Intervals of constant true status (start, end, status)."""
    change_times = sorted({0.0} | {float(d["t"]) for d in sc.diags})
    eps: list[tuple[float, float, str]] = []
    for i, t in enumerate(change_times):
        end = change_times[i + 1] if i + 1 < len(change_times) else float(sc.duration)
        st = sc.true_status(t)
        if eps and eps[-1][2] == st:
            eps[-1] = (eps[-1][0], end, st)
        else:
            eps.append((t, end, st))
    return eps


def evaluate_status(sc: Scenario, observe_times: list[float], name: str, messages: int) -> StatusResult:
    """observe_times: moments when the twin learns the current device status."""
    obs = sorted(observe_times)
    eps = _episodes(sc)
    delays, missed = [], 0
    for start, end, _st in eps[1:]:  # first episode is the initial state
        hit = next((t for t in obs if start <= t < end), None)
        if hit is None:
            missed += 1
        else:
            delays.append(hit - start)

    # Staleness on a fine grid: twin holds the status of the last observation.
    stale, n, j, twin = 0, int(sc.duration / DT), 0, sc.true_status(0)
    for k in range(n):
        t = k * DT
        while j < len(obs) and obs[j] <= t:
            twin = sc.true_status(obs[j])
            j += 1
        stale += twin != sc.true_status(t)
    return StatusResult(name, messages, 100 * stale / n,
                        sum(delays) / len(delays) if delays else float("nan"),
                        max(delays) if delays else float("nan"), missed, len(eps) - 1)


def compare_status(sc: Scenario, latency_s: float, poll_periods: list[int]) -> list[StatusResult]:
    res = [evaluate_status(sc, [d["t"] + latency_s for d in sc.diags],
                           f"Event (Latenz {latency_s:g} s)", messages=len(sc.diags))]
    for T in poll_periods:
        # The polling phase matters (a poll exactly at a change is lucky), so average over N_PHASES offsets.
        runs = []
        for i in range(N_PHASES):
            phase = T * i / N_PHASES
            times = [phase + k * T + latency_s for k in range(int((sc.duration - phase) // T) + 1)]
            runs.append(evaluate_status(sc, times, "", messages=2 * len(times)))
        res.append(StatusResult(
            f"Polling alle {T} s", round(sum(r.messages for r in runs) / N_PHASES),
            sum(r.stale_pct for r in runs) / N_PHASES,
            sum(r.mean_delay_s for r in runs) / N_PHASES,
            max(r.max_delay_s for r in runs),
            sum(r.missed for r in runs) / N_PHASES, runs[0].episodes))
    return res


def compare_process(sc: Scenario) -> list[tuple[str, int, float, float]]:
    truth = sc.process_values()
    configs = [("Periodisch 1 s", dict(mode="periodic", period_s=1)),
               ("Periodisch 10 s", dict(mode="periodic", period_s=10)),
               ("Periodisch 60 s", dict(mode="periodic", period_s=60)),
               ("Deadband 5 cm / 1 dB / 0,5 °C, max. 60 s", dict(mode="deadband", deadband=Deadband()))]
    rows = []
    for name, kw in configs:
        sent = {int(t): ev["values"] for t, ev in sc.process_events(**kw)}
        held, errs = None, []
        for t, v in enumerate(truth):
            held = sent.get(t, held)
            errs.append(abs(held["level_m"] - v["level_m"]))
        rows.append((name, len(sent), max(errs) * 100, sum(errs) / len(errs) * 100))
    return rows


def render(status: list[StatusResult], process: list[tuple[str, int, float, float]], latency: float) -> str:
    lines = ["### A. NE107-Status: Event vs. Polling", "",
             f"Szenario: 1 h, {status[0].episodes} Statuswechsel, davon kurze Zustände "
             f"(Verifikation 40 s, Echoverlust 25 s, Simulation 4 s). Transportlatenz {latency:g} s angenommen.", "",
             "| Variante | Nachrichten | Zeit mit falschem Status | Ø Verzögerung | max. Verzögerung | verpasste Zustände |",
             "|---|---:|---:|---:|---:|---:|"]
    for r in status:
        lines.append(f"| {r.name} | {r.messages} | {r.stale_pct:.2f} % | {r.mean_delay_s:.1f} s | "
                     f"{r.max_delay_s:.1f} s | {r.missed:g} / {r.episodes} |")
    lines += ["", "Polling: Anfrage + Antwort = 2 Nachrichten pro Abfrage. Polling-Werte gemittelt über 10 Startzeitpunkte (Phasen); max. Verzögerung = schlechteste Phase.", "",
              "### B. Prozesswerte (Füllstand): Nachrichten vs. Genauigkeit", "",
              "| Variante | Nachrichten / h | max. Fehler Füllstand | Ø Fehler |", "|---|---:|---:|---:|"]
    for name, n, mx, mean in process:
        lines.append(f"| {name} | {n} | {mx:.1f} cm | {mean:.2f} cm |")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--latency", type=float, default=0.2)
    args = ap.parse_args()
    sc = Scenario()
    text = render(compare_status(sc, args.latency, [1, 10, 60]), compare_process(sc), args.latency)
    print(text)
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    (out / "compare.md").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
