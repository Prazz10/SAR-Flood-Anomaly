"""
Saved places and flood alerts.

Saved places live in cache/watchlist.json (written by the web app's "Save place" button).
For each one we read the GloFAS ensemble forecast for its river and report the chance of
2-, 10- and 100-year flows in the next 30 days.

    python -m floodtwin.alerts                 # check every saved place, print a summary
    python -m floodtwin.alerts --threshold 0.3 # exit code 2 if any place has ≥30 % chance of a 10-year flood

The exit code makes it easy to run from Windows Task Scheduler / cron and act on alerts.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid

from . import history
from .tiles import CACHE_DIR

WATCHLIST = CACHE_DIR / "watchlist.json"


def load_places() -> list[dict]:
    if WATCHLIST.exists():
        return json.loads(WATCHLIST.read_text(encoding="utf-8"))
    return []


def save_places(places: list[dict]) -> None:
    WATCHLIST.parent.mkdir(parents=True, exist_ok=True)
    WATCHLIST.write_text(json.dumps(places, indent=2), encoding="utf-8")


def add_place(name: str, lon: float, lat: float) -> dict:
    places = load_places()
    for p in places:
        if abs(p["lon"] - lon) < 1e-4 and abs(p["lat"] - lat) < 1e-4:
            return p
    p = {"id": uuid.uuid4().hex[:8], "name": name[:120], "lon": lon, "lat": lat, "added": time.strftime("%Y-%m-%d")}
    places.append(p)
    save_places(places)
    return p


def remove_place(pid: str) -> None:
    save_places([p for p in load_places() if p["id"] != pid])


def status(lon: float, lat: float) -> dict:
    """Forecast flood chances for the river nearest (lon, lat)."""
    rec = history.discharge_record(lon, lat)
    if not rec:
        return {"available": False, "reason": "No river-flow record near this place"}
    st = rec["station"]
    fc = history.ensemble_forecast(st["lon"], st["lat"])
    if not fc:
        return {"available": False, "reason": "Forecast unavailable"}
    peaks = sorted(p["q"] for p in fc["member_peaks"])
    n = len(peaks)
    chance = {T: round(sum(q >= rec["return_levels"][T] for q in peaks) / n, 3) for T in ("2", "10", "100")}
    p2, p10 = chance["2"], chance["10"]
    level = "high" if p10 >= 0.3 else "watch" if p2 >= 0.2 else "low"
    top = max(fc["member_peaks"], key=lambda p: p["q"])
    return {"available": True, "level": level, "chance": chance, "members": n,
            "median_peak_q": peaks[n // 2], "max_peak_q": top["q"], "max_peak_date": top["date"],
            "issued": fc["issued"]}


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m floodtwin.alerts")
    ap.add_argument("--threshold", type=float, default=0.3, help="alert when P(10-year flood) ≥ this (default 0.3)")
    args = ap.parse_args()
    places = load_places()
    if not places:
        print("No saved places. Use the ☆ Save button in the app first.")
        return
    alert = False
    for p in places:
        s = status(p["lon"], p["lat"])
        if not s["available"]:
            print(f"- {p['name']}: {s['reason']}")
            continue
        c = s["chance"]
        flag = "ALERT" if c["10"] >= args.threshold else s["level"].upper()
        alert |= c["10"] >= args.threshold
        print(f"- {p['name']}: {flag}  P(2-yr)={c['2']:.0%}  P(10-yr)={c['10']:.0%}  P(100-yr)={c['100']:.0%}"
              f"  worst member {s['max_peak_q']:.0f} m3/s on {s['max_peak_date']}")
    sys.exit(2 if alert else 0)


if __name__ == "__main__":
    main()
