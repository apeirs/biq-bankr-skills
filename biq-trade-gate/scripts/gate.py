#!/usr/bin/env python3
"""Pre-trade event gate from Blockchain IQ event risk ($0.05 per call over x402).

Answers one question before an agent swaps, places a limit order or starts a DCA/TWAP: is a
market-moving release (CPI, jobs, FOMC, ECB, BoJ, Treasury auctions, dated crypto and regulatory
milestones) about to land, or did one just land? It prints GO or WAIT with the reason.

Exit code: 0 = GO, 10 = WAIT, 2 = error (nothing paid), 1 = error after a payment settled.
Automations can gate on it:  python gate.py --hours 6 && bankr agent "buy $20 of ETH"

  python gate.py                         # window: 4 h ahead, 1 h behind, importance 3 only
  python gate.py --hours 12 --after 2    # wider window
  python gate.py --min-importance 2      # also block on medium-importance events
  python gate.py --json                  # machine-readable verdict
  python gate.py --quote                 # price only; nothing is signed or paid
"""
import argparse
import datetime as dt
import json
import math
from zoneinfo import ZoneInfo

import biq_x402

ET = ZoneInfo("America/New_York")


def event_window(e):
    """(start, end) in UTC for an event. A timed event is a point; an untimed one spans its whole ET day."""
    day = dt.date.fromisoformat(e["date"])
    if e.get("time"):
        h, m = (int(x) for x in e["time"].split(":"))
        t = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=ET).astimezone(dt.timezone.utc)
        return t, t
    start = dt.datetime(day.year, day.month, day.day, tzinfo=ET)
    return start.astimezone(dt.timezone.utc), (start + dt.timedelta(days=1)).astimezone(dt.timezone.utc)


def human(delta):
    s = int(abs(delta.total_seconds()))
    txt = f"{s // 3600}h {s % 3600 // 60:02d}m"
    return f"in {txt}" if delta.total_seconds() >= 0 else f"{txt} ago"


def decide(events, now, ahead_h, behind_h, min_importance):
    """Pure verdict logic. Returns {verdict, blocking:[...], next:{...}|None}."""
    lo, hi = now - dt.timedelta(hours=behind_h), now + dt.timedelta(hours=ahead_h)
    blocking, upcoming = [], []
    for e in events:
        if int(e.get("importance") or 0) < min_importance or not e.get("date"):
            continue
        start, end = event_window(e)
        item = {"title": e.get("title"), "category": e.get("category"), "importance": e.get("importance"),
                "date": e.get("date"), "timeET": e.get("time"), "startUtc": start.isoformat(),
                "when": human(start - now) if e.get("time") else f"all day {e['date']} ET",
                "source": e.get("sourceUrl") or e.get("source")}
        if start <= hi and end >= lo:
            blocking.append(item)
        elif start > hi:
            upcoming.append((start, item))
    upcoming.sort(key=lambda x: x[0])
    return {"verdict": "WAIT" if blocking else "GO", "blocking": blocking,
            "next": upcoming[0][1] if upcoming else None}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=4, help="look this many hours ahead (default 4)")
    ap.add_argument("--after", type=float, default=1, help="treat this many hours after a release as risky (default 1)")
    ap.add_argument("--min-importance", type=int, choices=(1, 2, 3), default=3, help="lowest importance that blocks (default 3)")
    ap.add_argument("--json", action="store_true", help="print the verdict as JSON")
    ap.add_argument("--quote", action="store_true", help="show the price only; do not pay")
    a = ap.parse_args()
    if not 0 < a.hours <= 24 * 89 or not 0 <= a.after <= 48:
        raise biq_x402.BIQError("--hours must be in (0, 2136] and --after in [0, 48]")
    # The window starts `after` hours back, so fetch from yesterday when it crosses midnight ET.
    days = min(90, math.ceil(a.hours / 24) + 1)
    body, receipt = biq_x402.get("/event-risk", {"days": days, "minImportance": a.min_importance}, quote_only=a.quote)
    if a.quote:
        print(f"/event-risk costs {receipt['usd']} USDC on Base per call")
        return 0
    now = dt.datetime.now(dt.timezone.utc)
    events = (body.get("data") or {}).get("events") or []
    v = decide(events, now, a.hours, a.after, a.min_importance)
    v.update({"checkedAt": now.isoformat(timespec="seconds"), "windowHoursAhead": a.hours, "windowHoursBehind": a.after,
              "minImportance": a.min_importance, "receipt": receipt})
    if a.json:
        print(json.dumps(v, indent=1))
    else:
        print(f"{v['verdict']}: ", end="")
        if v["blocking"]:
            print(f"{len(v['blocking'])} importance>={a.min_importance} event(s) in the window "
                  f"({a.after:g} h back to {a.hours:g} h ahead):")
            for b in v["blocking"]:
                print(f"  - {b['title']} [{b['category']}] {b['date']} {b['timeET'] or 'all day'} ET ({b['when']})")
        else:
            print(f"no importance>={a.min_importance} event from {a.after:g} h ago to {a.hours:g} h ahead.")
        if v["next"]:
            n = v["next"]
            print(f"Next: {n['title']} {n['date']} {n['timeET'] or 'all day'} ET ({n['when']})")
        print("Market data and analysis, not investment advice.")
    return 10 if v["blocking"] else 0


if __name__ == "__main__":
    biq_x402.run(main)
