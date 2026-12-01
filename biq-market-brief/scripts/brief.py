#!/usr/bin/env python3
"""Market brief from Blockchain IQ ($0.01 per call over x402): BTC, ETH, SOL and XRP on BIQ's own
on-chain price, their 24h/7d/30d moves, scheduled events in the next 48 hours and risk flags.

  python brief.py            # pay $0.01 and print a compact brief
  python brief.py --json     # same call, raw JSON on stdout (for an agent to parse)
  python brief.py --quote    # show the current price only; nothing is signed or paid
"""
import argparse
import json

import biq_x402


def pct(v):
    return "   n/a" if v is None else f"{v:+6.2f}%"


def render(body):
    d = body.get("data") or {}
    out = [f"Blockchain IQ market brief, as of {d.get('asOf', '?')}", ""]
    out.append(f"{'coin':<5} {'price (USD)':>14} {'24h':>7} {'7d':>7} {'30d':>7} {'rank':>5}")
    for c in d.get("coins") or []:
        price = c.get("price")
        p = "n/a" if price is None else (f"{price:,.2f}" if price >= 1 else f"{price:.4f}")
        out.append(f"{str(c.get('symbol', '?')).upper():<5} {p:>14} {pct(c.get('change24h'))} {pct(c.get('change7d'))} "
                   f"{pct(c.get('change30d'))} {c.get('marketCapRank') or '-':>5}")
    ev = d.get("events") or []
    out += ["", f"Scheduled in the next 48h ({len(ev)}):"]
    for e in sorted(ev, key=lambda e: (e.get("date") or "", e.get("time") or "")):
        stars = "!" * int(e.get("importance") or 0)
        out.append(f"  {e.get('date')} {e.get('time') or '--:--'} ET  {stars:<3} {e.get('title')} [{e.get('category')}]")
    if not ev:
        out.append("  none")
    flags = d.get("flags") or []
    out += ["", "Risk flags:"] + [f"  - {f}" for f in flags] + (["  none"] if not flags else [])
    out += ["", body.get("disclaimer", "Market data and analysis, not investment advice.")]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true", help="print the raw JSON response")
    ap.add_argument("--quote", action="store_true", help="show the price only; do not pay")
    a = ap.parse_args()
    body, receipt = biq_x402.get("/brief", quote_only=a.quote)
    if a.quote:
        print(f"/brief costs {receipt['usd']} USDC on Base per call")
        return 0
    if a.json:
        print(json.dumps({"brief": body, "receipt": receipt}, indent=1))
    else:
        print(render(body))
    return 0


if __name__ == "__main__":
    biq_x402.run(main)
