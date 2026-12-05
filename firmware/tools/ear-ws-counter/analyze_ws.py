"""Validate a standalone WS counter capture and report its frequency."""

import argparse
import csv
import json
import math
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path


@dataclass(frozen=True)
class Snapshot:
    seq: int
    before: int
    after: int
    edges: int
    wraps: int
    status: str

    @property
    def midpoint(self):
        return (self.before + self.after) / 2


def analyze(lines, first=60, last=None, timer_hz=None, timebase_ppm=None):
    if (timer_hz is None) != (timebase_ppm is None):
        raise ValueError("supply both calibrated timer frequency and timebase uncertainty")
    if timer_hz is not None and (
        not math.isfinite(timer_hz) or not 990_000 <= timer_hz <= 1_010_000
        or not math.isfinite(timebase_ppm) or not 0 <= timebase_ppm <= 10_000
    ):
        raise ValueError("invalid timer qualification")

    meta = None
    samples = []
    ended = False
    for row in csv.reader(line for line in lines if line.startswith("WS")):
        if row[0] == "WS_META":
            if meta is not None:
                raise ValueError("multiple metadata records, possible instrument reset")
            if len(row) != 11 or row[1] != "1" or row[4] != "v5.4.4" or row[7] != "XTAL":
                raise ValueError("unsupported instrument identity")
            # Refuse logs from the unarmed build.
            if not 0 <= int(row[6]) <= 48 or tuple(map(int, row[8:])) != (1_000_000, 32767, 1024):
                raise ValueError("unexpected instrument configuration")
            meta = row
        elif row[0] == "WS":
            if meta is None or ended or len(row) != 7:
                raise ValueError("unexpected measurement record")
            samples.append(Snapshot(*map(int, row[1:6]), row[6]))
        elif row == ["WS_END"] and meta is not None and not ended:
            ended = True
        else:
            raise ValueError(f"unexpected instrument record: {row[0]}")

    if not ended or len(samples) != 3661 or any(s.seq != i for i, s in enumerate(samples)):
        raise ValueError("missing, duplicate, reset, or incomplete capture records")
    last = samples[-1].seq if last is None else last
    if not 0 <= first < last <= samples[-1].seq:
        raise ValueError("invalid measurement interval")
    selected = samples[first:last + 1]
    limit, guard = map(int, meta[9:])
    nominal_hz = int(meta[8])
    scale = timer_hz if timer_hz is not None else nominal_hz
    rates = []
    for sample in selected:
        quotient, remainder = divmod(sample.edges, limit)
        if (sample.status != "ok" or sample.edges < 0 or quotient != sample.wraps
                or not guard <= remainder < limit - guard
                or not 0 <= sample.before <= sample.after <= sample.before + 1000):
            raise ValueError(f"invalid or ambiguous wrap snapshot at {sample.seq}")
    for a, b in pairwise(selected):
        ticks = b.midpoint - a.midpoint
        if b.before <= a.after or not 750_000 <= ticks <= 1_250_000:
            raise ValueError(f"non-monotonic timestamps or invalid interval at {b.seq}")
        edges = b.edges - a.edges
        rate = edges * scale / ticks
        if not 0 <= b.wraps - a.wraps <= 1 or not 10_000 <= rate <= 20_000:
            raise ValueError(f"implausible count progression or missed wrap at {b.seq}")
        rates.append(rate)

    a, b = selected[0], selected[-1]
    ticks = b.midpoint - a.midpoint
    edges = b.edges - a.edges
    rate = edges * scale / ticks
    # Two timer-bracket endpoints plus one nominal timer tick per endpoint.
    tick_error = ((a.after - a.before) + (b.after - b.before)) / 2 + 2
    # Conservative allowance of one edge at each endpoint.
    lo = (edges - 2) * scale / (ticks + tick_error)
    hi = (edges + 2) * scale / (ticks - tick_error)
    endpoint_ppm = max(1 - lo / rate, hi / rate - 1) * 1_000_000
    abs_bounds = None
    if timebase_ppm is not None:
        fraction = timebase_ppm / 1_000_000
        abs_bounds = [lo * (1 - fraction), hi * (1 + fraction)]
    return {
        "instrument": dict(zip(
            ("boot", "version", "idf", "elf_sha256", "gpio", "clock", "nominal_timer_hz"),
            meta[2:9],
        )),
        "first": first, "last": last, "elapsed_s": ticks / scale, "edges": edges,
        "ws_hz": rate, "shortfall_pct_vs_16000": 100 * (1 - rate / 16_000),
        "interval_hz_min": min(rates), "interval_hz_max": max(rates),
        "timer_hz_used": scale, "endpoint_uncertainty_ppm": endpoint_ppm,
        "timebase_uncertainty_ppm": timebase_ppm,
        "absolute_hz_bounds_if_qualified": abs_bounds,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--first", type=int, default=60)
    parser.add_argument("--last", type=int)
    parser.add_argument("--timer-hz", type=float)
    parser.add_argument("--timebase-ppm", type=float)
    args = parser.parse_args()
    try:
        with args.capture.open(errors="replace") as capture:
            result = analyze(capture, args.first, args.last, args.timer_hz, args.timebase_ppm)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"invalid measurement: {exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
